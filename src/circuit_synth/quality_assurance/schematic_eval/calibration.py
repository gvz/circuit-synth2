"""Phase 2: Calibrate ReadabilityBands empirically against a curated human KiCad corpus."""

from __future__ import annotations

import json
import logging
import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .metrics import ReadabilityBands, TargetBand, evaluate_schematic
from .models import SchematicEvalReport

logger = logging.getLogger(__name__)

# Bundled calibrated bands JSON path (generated from benchmarks/human_kicad_corpus)
DEFAULT_CALIBRATED_BANDS_PATH = Path(__file__).parent / "calibrated_bands.json"


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile for q in [0, 100]."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (q / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _summarize_values(values: Sequence[float]) -> Dict[str, float]:
    if not values:
        return {
            "n": 0,
            "min": 0.0,
            "p10": 0.0,
            "p15": 0.0,
            "p25": 0.0,
            "median": 0.0,
            "p75": 0.0,
            "p85": 0.0,
            "p90": 0.0,
            "max": 0.0,
            "mean": 0.0,
            "std": 0.0,
        }
    sv = sorted(values)
    std = statistics.stdev(sv) if len(sv) >= 2 else 0.0
    return {
        "n": len(sv),
        "min": round(sv[0], 4),
        "p10": round(_percentile(sv, 10), 4),
        "p15": round(_percentile(sv, 15), 4),
        "p25": round(_percentile(sv, 25), 4),
        "median": round(_percentile(sv, 50), 4),
        "p75": round(_percentile(sv, 75), 4),
        "p85": round(_percentile(sv, 85), 4),
        "p90": round(_percentile(sv, 90), 4),
        "max": round(sv[-1], 4),
        "mean": round(statistics.mean(sv), 4),
        "std": round(std, 4),
    }


def resolve_corpus_paths(source: Path | str) -> List[Path]:
    """Resolve .kicad_sch file paths from a manifest.json, directory, or single file."""
    p = Path(source).resolve()
    if p.is_file() and p.suffix == ".json":
        payload = json.loads(p.read_text(encoding="utf-8"))
        entries = payload.get("entries", [])
        base_dir = p.parent
        paths: List[Path] = []
        for entry in entries:
            rel = entry.get("local_path") or entry.get("path")
            if rel:
                candidate = (base_dir / rel).resolve()
                if candidate.exists():
                    paths.append(candidate)
        return paths
    if p.is_dir():
        manifest = p / "manifest.json"
        if manifest.exists():
            return resolve_corpus_paths(manifest)
        return sorted(p.rglob("*.kicad_sch"))
    if p.is_file() and p.suffix == ".kicad_sch":
        return [p]
    raise FileNotFoundError(f"Could not resolve corpus schematics from: {source}")


@dataclass
class CalibrationResult:
    """Empirical human feature distributions, fitted ReadabilityBands, and defect audit."""

    corpus_size: int
    feature_stats: Dict[str, Dict[str, float]]
    bands: ReadabilityBands
    hard_defect_sums: Dict[str, int]
    hard_defect_nonzero_sheets: Dict[str, int]
    human_score_stats: Dict[str, float]
    per_sheet: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "corpus_size": self.corpus_size,
            "bands": self.bands.to_dict(),
            "feature_stats": self.feature_stats,
            "hard_defect_audit": {
                "sums": self.hard_defect_sums,
                "nonzero_sheets": self.hard_defect_nonzero_sheets,
            },
            "human_score_stats": self.human_score_stats,
            "per_sheet": self.per_sheet,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def save(self, output_path: Path | str) -> Path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(self.to_json(), encoding="utf-8")
        return out


# Feature calibration rules:
#   (feature_attr_name, band_field_name, mode, floor_or_cap, min_sigma, filter_fn_name)
# Modes:
#   "higher_better": [P15, 1.0]
#   "lower_better":  [floor, P85]
#   "two_sided":     [P15, P85]
_CALIBRATION_SPEC: Tuple[Tuple[str, str, str, float, float], ...] = (
    ("wire_vs_label_ratio", "wire_vs_label_ratio", "higher_better", 1.0, 0.15),
    ("crossings_per_net", "crossings_per_net", "lower_better", 0.0, 0.15),
    ("mean_bends_per_net", "mean_bends_per_net", "lower_better", 0.0, 0.45),
    ("wire_mst_ratio", "wire_mst_ratio", "lower_better", 1.0, 0.20),
    ("left_to_right_signal_flow", "left_to_right_flow", "higher_better", 1.0, 0.15),
    ("passive_orientation_score", "passive_orientation", "higher_better", 1.0, 0.15),
    ("power_orientation_score", "power_orientation", "higher_better", 1.0, 0.15),
    ("normalized_net_span", "normalized_net_span", "two_sided", 0.0, 0.10),
    ("pin_collinearity_ratio", "pin_collinearity", "higher_better", 1.0, 0.12),
    ("component_alignment_score", "component_alignment", "higher_better", 1.0, 0.12),
    ("occupied_envelope_ratio", "occupied_envelope_ratio", "two_sided", 0.0, 0.15),
)


def fit_bands_from_reports(reports: Sequence[SchematicEvalReport]) -> Tuple[ReadabilityBands, Dict[str, Dict[str, float]]]:
    """Fit empirical ReadabilityBands from a sequence of evaluated human schematics."""
    feature_values: Dict[str, List[float]] = {spec[0]: [] for spec in _CALIBRATION_SPEC}

    for rep in reports:
        f = rep.features
        for feat_attr, _, _, _, _ in _CALIBRATION_SPEC:
            # Only include left_to_right_signal_flow from sheets with >=3 explicit directed edges
            if feat_attr == "left_to_right_signal_flow" and f.directed_flow_edges < 3:
                continue
            # Only include power_orientation_score from sheets that had power symbols
            if feat_attr == "power_orientation_score" and f.power_symbol_count == 0:
                continue
            feature_values[feat_attr].append(float(getattr(f, feat_attr)))

    feature_stats: Dict[str, Dict[str, float]] = {}
    band_kwargs: Dict[str, Any] = {}
    defaults = ReadabilityBands()

    for feat_attr, band_name, mode, bound, min_sigma in _CALIBRATION_SPEC:
        vals = feature_values[feat_attr]
        stats = _summarize_values(vals)
        feature_stats[feat_attr] = stats

        if not vals or (feat_attr == "left_to_right_signal_flow" and len(vals) < 10):
            band_kwargs[band_name] = getattr(defaults, band_name)
            continue

        sigma = max(stats["std"], min_sigma)
        if mode == "higher_better":
            low = min(stats["p15"], bound)
            high = bound
        elif mode == "lower_better":
            low = bound
            high = max(stats["p85"], bound)
        else:  # two_sided
            low = stats["p15"]
            high = max(stats["p85"], low)
        band_kwargs[band_name] = TargetBand(low=low, high=high, sigma=sigma)

    return (ReadabilityBands(**band_kwargs), feature_stats)


def calibrate_corpus(
    source: Path | str | Iterable[Path],
    *,
    use_svg: bool = True,
    run_erc_check: bool = False,
    kicad_cli: Optional[str] = None,
) -> CalibrationResult:
    """Evaluate a human schematic corpus and calibrate empirical ReadabilityBands."""
    if isinstance(source, (Path, str)):
        paths = resolve_corpus_paths(source)
    else:
        paths = [Path(p).resolve() for p in source]

    if not paths:
        raise ValueError("No .kicad_sch files found in corpus source.")

    # Pass 1: evaluate every sheet once to extract raw features & hard defects
    raw_reports: List[SchematicEvalReport] = []
    for p in paths:
        rep = evaluate_schematic(
            p,
            run_erc_check=run_erc_check,
            use_svg=use_svg,
            kicad_cli=kicad_cli,
        )
        raw_reports.append(rep)

    # Fit empirical bands
    fitted_bands, feature_stats = fit_bands_from_reports(raw_reports)

    # Pass 2: re-score using fitted bands (fast pure-Python re-scoring without re-running kicad-cli)
    from .metrics import _compute_lexicographic_score

    hd_sums: Counter[str] = Counter()
    hd_nonzero: Counter[str] = Counter()
    human_scores: List[float] = []
    per_sheet: List[Dict[str, Any]] = []

    hd_fields = (
        "text_text_overlaps",
        "text_wire_overlaps",
        "text_symbol_overlaps",
        "symbol_symbol_overlaps",
        "wire_through_symbol",
        "four_way_junctions",
        "power_orientation_violations",
        "detached_annotations",
    )

    for rep in raw_reports:
        calibrated_score = _compute_lexicographic_score(
            rep.tier0, rep.hard_defects, rep.features, fitted_bands
        )
        human_scores.append(calibrated_score.readability_score)
        for field_name in hd_fields:
            cnt = int(getattr(rep.hard_defects, field_name))
            hd_sums[field_name] += cnt
            if cnt > 0:
                hd_nonzero[field_name] += 1

        per_sheet.append(
            {
                "name": Path(rep.schematic_path).name,
                "component_count": rep.features.component_count,
                "hard_defects_total": rep.hard_defects.total,
                "hard_defects": {k: int(getattr(rep.hard_defects, k)) for k in hd_fields},
                "readability_score_calibrated": round(calibrated_score.readability_score, 2),
                "subscores": {k: round(v, 2) for k, v in calibrated_score.subscores.items()},
            }
        )

    return CalibrationResult(
        corpus_size=len(raw_reports),
        feature_stats=feature_stats,
        bands=fitted_bands,
        hard_defect_sums={k: hd_sums[k] for k in hd_fields},
        hard_defect_nonzero_sheets={k: hd_nonzero[k] for k in hd_fields},
        human_score_stats=_summarize_values(human_scores),
        per_sheet=per_sheet,
    )


def load_default_bands() -> ReadabilityBands:
    """Load bundled corpus-calibrated ReadabilityBands if present, else fallback defaults."""
    if DEFAULT_CALIBRATED_BANDS_PATH.exists():
        try:
            return ReadabilityBands.from_json_file(DEFAULT_CALIBRATED_BANDS_PATH)
        except Exception as exc:
            logger.warning("Failed to load calibrated bands from %s: %s", DEFAULT_CALIBRATED_BANDS_PATH, exc)
    return ReadabilityBands()
