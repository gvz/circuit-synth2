"""Phase 2: Synthetic degradation sanity suite to validate metric rank correlation."""

from __future__ import annotations

import copy
import json
import random
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import sexpdata

from .calibration import load_default_bands, resolve_corpus_paths
from .metrics import ReadabilityBands, evaluate_parsed_schematic, evaluate_schematic
from .models import SchematicEvalReport
from .parser import _parse_lib_symbols, parse_schematic_root

LEVELS: Tuple[str, ...] = ("clean", "mild", "medium", "severe")
MODES: Tuple[str, ...] = (
    "position_jitter",
    "label_soup",
    "power_and_passive_scramble",
    "annotation_chaos",
    "combined",
)

_LEVEL_SEVERITY: Dict[str, Dict[str, float]] = {
    "mild": {"frac": 0.25, "jitter_min": 2.54, "jitter_max": 5.08},
    "medium": {"frac": 0.60, "jitter_min": 6.35, "jitter_max": 12.70},
    "severe": {"frac": 0.90, "jitter_min": 12.70, "jitter_max": 25.40},
}


def _sym_name(node: Any) -> Optional[str]:
    if isinstance(node, sexpdata.Symbol):
        return node.value()
    if isinstance(node, str):
        return node
    return None


def _is_tagged(node: Any, tag: str) -> bool:
    return isinstance(node, list) and len(node) > 0 and _sym_name(node[0]) == tag


def _find_child(node: List[Any], tag: str) -> Optional[List[Any]]:
    for item in node[1:]:
        if _is_tagged(item, tag):
            return item
    return None


def _find_children(node: List[Any], tag: str) -> List[List[Any]]:
    return [item for item in node[1:] if _is_tagged(item, tag)]


def _str_val(node: Any) -> str:
    return node.value() if isinstance(node, sexpdata.Symbol) else str(node)


def _float_val(node: Any, default: float = 0.0) -> float:
    try:
        return float(node)
    except (TypeError, ValueError):
        return default


def _get_symbol_ref(sym_node: List[Any]) -> str:
    for p in _find_children(sym_node, "property"):
        if len(p) >= 3 and _str_val(p[1]) == "Reference":
            return _str_val(p[2])
    return ""


def _is_power_symbol(sym_node: List[Any]) -> bool:
    lib_node = _find_child(sym_node, "lib_id")
    lib_id = _str_val(lib_node[1]) if (lib_node and len(lib_node) > 1) else ""
    ref = _get_symbol_ref(sym_node)
    return lib_id.lower().startswith("power:") or ref.startswith("#PWR") or ref.startswith("#FLG")


def _is_two_pin_passive_ref(ref: str) -> bool:
    ru = ref.upper()
    for pref in ("R", "C", "L", "D"):
        if ru.startswith(pref) and len(ru) > len(pref) and ru[len(pref)].isdigit():
            return True
    return False


def _snap_grid(v: float, grid: float = 1.27) -> float:
    return round(round(v / grid) * grid, 4)


def _apply_position_jitter(root: List[Any], level: str, rng: random.Random) -> None:
    cfg = _LEVEL_SEVERITY[level]
    syms = [c for c in root[1:] if _is_tagged(c, "symbol") and not _is_power_symbol(c)]
    if not syms:
        return
    k = max(1, int(round(len(syms) * cfg["frac"])))
    chosen = rng.sample(syms, min(k, len(syms)))
    for sym in chosen:
        at = _find_child(sym, "at")
        if at is None or len(at) < 3:
            continue
        mag_x = rng.uniform(cfg["jitter_min"], cfg["jitter_max"]) * rng.choice([-1.0, 1.0])
        mag_y = rng.uniform(cfg["jitter_min"], cfg["jitter_max"]) * rng.choice([-1.0, 1.0])
        dx = _snap_grid(mag_x)
        dy = _snap_grid(mag_y)
        at[1] = round(_float_val(at[1]) + dx, 4)
        at[2] = round(_float_val(at[2]) + dy, 4)
        for prop in _find_children(sym, "property"):
            pat = _find_child(prop, "at")
            if pat is not None and len(pat) >= 3:
                pat[1] = round(_float_val(pat[1]) + dx, 4)
                pat[2] = round(_float_val(pat[2]) + dy, 4)


def _apply_label_soup(root: List[Any], level: str, rng: random.Random) -> None:
    cfg = _LEVEL_SEVERITY[level]
    wire_indices = [idx for idx, c in enumerate(root) if idx > 0 and _is_tagged(c, "wire")]
    if not wire_indices:
        return
    k = max(1, int(round(len(wire_indices) * cfg["frac"])))
    chosen_indices = set(rng.sample(wire_indices, min(k, len(wire_indices))))

    new_labels: List[Any] = []
    soup_id = 1
    kept: List[Any] = [root[0]]
    for idx in range(1, len(root)):
        node = root[idx]
        if idx not in chosen_indices:
            kept.append(node)
            continue
        pts_node = _find_child(node, "pts")
        xys = _find_children(pts_node, "xy") if pts_node else []
        if len(xys) >= 2:
            x1, y1 = _float_val(xys[0][1]), _float_val(xys[0][2])
            x2, y2 = _float_val(xys[-1][1]), _float_val(xys[-1][2])
            lname = f"SOUP_{soup_id}"
            soup_id += 1
            for lx, ly, suffix in ((x1, y1, "a"), (x2, y2, "b")):
                lbl_sexpr = [
                    sexpdata.Symbol("label"),
                    lname,
                    [sexpdata.Symbol("at"), lx, ly, 0],
                    [
                        sexpdata.Symbol("effects"),
                        [sexpdata.Symbol("font"), [sexpdata.Symbol("size"), 1.27, 1.27]],
                    ],
                    [
                        sexpdata.Symbol("uuid"),
                        f"00000000-0000-4000-8000-{soup_id:011d}{1 if suffix == 'a' else 2}",
                    ],
                ]
                new_labels.append(lbl_sexpr)
    root[:] = kept + new_labels


def _apply_power_and_passive_scramble(root: List[Any], level: str, rng: random.Random) -> None:
    cfg = _LEVEL_SEVERITY[level]
    power_syms = [c for c in root[1:] if _is_tagged(c, "symbol") and _is_power_symbol(c)]
    passive_syms = [
        c
        for c in root[1:]
        if _is_tagged(c, "symbol")
        and not _is_power_symbol(c)
        and _is_two_pin_passive_ref(_get_symbol_ref(c))
    ]

    if power_syms:
        kp = max(1, int(round(len(power_syms) * cfg["frac"])))
        for sym in rng.sample(power_syms, min(kp, len(power_syms))):
            at = _find_child(sym, "at")
            if at is not None and len(at) >= 3:
                cur_rot = _float_val(at[3]) if len(at) >= 4 else 0.0
                new_rot = (cur_rot + 180.0) % 360.0
                if len(at) >= 4:
                    at[3] = new_rot
                else:
                    at.append(new_rot)

    if passive_syms:
        kr = max(1, int(round(len(passive_syms) * cfg["frac"])))
        for sym in rng.sample(passive_syms, min(kr, len(passive_syms))):
            at = _find_child(sym, "at")
            if at is not None and len(at) >= 3:
                cur_rot = _float_val(at[3]) if len(at) >= 4 else 0.0
                new_rot = (cur_rot + 90.0) % 360.0
                if len(at) >= 4:
                    at[3] = new_rot
                else:
                    at.append(new_rot)


def _apply_annotation_chaos(root: List[Any], level: str, rng: random.Random) -> None:
    cfg = _LEVEL_SEVERITY[level]
    syms = [c for c in root[1:] if _is_tagged(c, "symbol") and not _is_power_symbol(c)]
    if not syms:
        return
    k = max(1, int(round(len(syms) * cfg["frac"])))
    for sym in rng.sample(syms, min(k, len(syms))):
        at = _find_child(sym, "at")
        if at is None or len(at) < 3:
            continue
        cx, cy = _float_val(at[1]), _float_val(at[2])
        for prop in _find_children(sym, "property"):
            if len(prop) < 3:
                continue
            pname = _str_val(prop[1])
            pat = _find_child(prop, "at")
            if pat is None or len(pat) < 3:
                continue
            if pname == "Reference":
                # Smash reference directly onto symbol center
                pat[1] = cx
                pat[2] = cy
            elif pname == "Value":
                # Detach value 22mm away
                pat[1] = round(cx + 22.86 * rng.choice([-1.0, 1.0]), 4)
                pat[2] = round(cy + 20.32 * rng.choice([-1.0, 1.0]), 4)


def _clone_root_sharing_lib_symbols(root: List[Any]) -> List[Any]:
    """Deep-copy placed schematic items while sharing immutable (lib_symbols ...)."""
    cloned: List[Any] = [root[0]]
    for child in root[1:]:
        if _is_tagged(child, "lib_symbols"):
            cloned.append(child)
        else:
            cloned.append(copy.deepcopy(child))
    return cloned


def _apply_perturbation_to_root(
    root: List[Any],
    sheet_name: str,
    mode: str,
    level: str,
    seed: int = 42,
) -> None:
    """Apply a named degradation mode in-place to a parsed S-expr schematic root."""
    if level == "clean":
        return
    rng = random.Random(f"{seed}:{sheet_name}:{mode}:{level}")
    if mode == "position_jitter":
        _apply_position_jitter(root, level, rng)
    elif mode == "label_soup":
        _apply_label_soup(root, level, rng)
    elif mode == "power_and_passive_scramble":
        _apply_power_and_passive_scramble(root, level, rng)
    elif mode == "annotation_chaos":
        _apply_annotation_chaos(root, level, rng)
    elif mode == "combined":
        _apply_position_jitter(root, level, rng)
        _apply_label_soup(root, level, rng)
        _apply_power_and_passive_scramble(root, level, rng)
        _apply_annotation_chaos(root, level, rng)
    else:
        raise ValueError(f"Unknown perturbation mode: {mode}")


def perturb_schematic(
    schematic_path: Path | str,
    output_path: Path | str,
    mode: str,
    level: str,
    seed: int = 42,
) -> Path:
    """Create a synthetically degraded copy of a KiCad .kicad_sch file."""
    src = Path(schematic_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = src.read_text(encoding="utf-8")
    if level == "clean":
        out.write_text(raw, encoding="utf-8")
        return out

    root = sexpdata.loads(raw)
    _apply_perturbation_to_root(root, src.name, mode, level, seed=seed)
    out.write_text(sexpdata.dumps(root), encoding="utf-8")
    return out


def _kendall_tau_descending(keys: Sequence[Any]) -> Tuple[float, int, int, int]:
    """Compute Kendall tau against ideal strictly descending order keys[0] > keys[1] > ..."""
    concordant = 0
    discordant = 0
    ties = 0
    n = len(keys)
    for i in range(n):
        for j in range(i + 1, n):
            if keys[i] > keys[j]:
                concordant += 1
            elif keys[i] < keys[j]:
                discordant += 1
            else:
                ties += 1
    total = concordant + discordant + ties
    tau = (concordant - discordant) / total if total > 0 else 1.0
    return (tau, concordant, discordant, ties)


@dataclass
class PerturbationModeSummary:
    mode: str
    sheets_evaluated: int
    lex_kendall_tau: float
    lex_pairwise_accuracy: float
    lex_clean_beats_degraded_rate: float
    readability_kendall_tau: float
    mean_hard_defects_by_level: Dict[str, float]
    mean_readability_by_level: Dict[str, float]


@dataclass
class PerturbationValidationReport:
    sheets_tested: int
    modes: Dict[str, PerturbationModeSummary]
    overall_lex_kendall_tau: float
    overall_lex_pairwise_accuracy: float
    overall_clean_beats_degraded_rate: float
    per_case: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sheets_tested": self.sheets_tested,
            "overall": {
                "lex_kendall_tau": round(self.overall_lex_kendall_tau, 4),
                "lex_pairwise_accuracy": round(self.overall_lex_pairwise_accuracy, 4),
                "clean_beats_degraded_rate": round(self.overall_clean_beats_degraded_rate, 4),
            },
            "modes": {
                m: {
                    "sheets_evaluated": s.sheets_evaluated,
                    "lex_kendall_tau": round(s.lex_kendall_tau, 4),
                    "lex_pairwise_accuracy": round(s.lex_pairwise_accuracy, 4),
                    "lex_clean_beats_degraded_rate": round(s.lex_clean_beats_degraded_rate, 4),
                    "readability_kendall_tau": round(s.readability_kendall_tau, 4),
                    "mean_hard_defects_by_level": {
                        k: round(v, 2) for k, v in s.mean_hard_defects_by_level.items()
                    },
                    "mean_readability_by_level": {
                        k: round(v, 2) for k, v in s.mean_readability_by_level.items()
                    },
                }
                for m, s in self.modes.items()
            },
            "per_case": self.per_case,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


def run_perturbation_validation(
    source: Path | str | Sequence[Path],
    *,
    bands: Optional[ReadabilityBands] = None,
    modes: Sequence[str] = MODES,
    sample_limit: Optional[int] = None,
    use_svg: bool = False,
    seed: int = 42,
    kicad_cli: Optional[str] = None,
) -> PerturbationValidationReport:
    """Validate that the evaluator ranks clean > mild > medium > severe degradations."""
    if isinstance(source, (Path, str)):
        paths = resolve_corpus_paths(source)
    else:
        paths = [Path(p).resolve() for p in source]

    if sample_limit is not None and len(paths) > sample_limit:
        # Deterministic evenly spaced subsample across the corpus
        step = len(paths) / sample_limit
        paths = [paths[int(i * step)] for i in range(sample_limit)]

    active_bands = bands or load_default_bands()
    mode_summaries: Dict[str, PerturbationModeSummary] = {}
    per_case: List[Dict[str, Any]] = []

    all_concordant = 0
    all_discordant = 0
    all_pairs = 0
    all_clean_wins = 0
    all_clean_total = 0

    with tempfile.TemporaryDirectory(prefix="cs_eval_perturb_") as tmpdir:
        tmp = Path(tmpdir)

        # Parse each clean sheet once and cache its lib_symbols definitions
        raw_roots: Dict[Path, List[Any]] = {}
        lib_defs_cache: Dict[Path, Dict[str, Any]] = {}
        clean_reports: Dict[Path, SchematicEvalReport] = {}
        for p in paths:
            root = sexpdata.loads(p.read_text(encoding="utf-8"))
            raw_roots[p] = root
            lib_defs = _parse_lib_symbols(root)
            lib_defs_cache[p] = lib_defs
            if use_svg:
                clean_reports[p] = evaluate_schematic(
                    p,
                    run_erc_check=False,
                    use_svg=True,
                    bands=active_bands,
                    kicad_cli=kicad_cli,
                )
            else:
                parsed = parse_schematic_root(root, p, lib_defs=lib_defs)
                clean_reports[p] = evaluate_parsed_schematic(
                    parsed,
                    run_erc_check=False,
                    use_svg=False,
                    bands=active_bands,
                    kicad_cli=kicad_cli,
                )

        for mode in modes:
            mode_conc = 0
            mode_disc = 0
            mode_ties = 0
            read_conc = 0
            read_disc = 0
            read_ties = 0
            clean_wins = 0
            clean_total = 0
            hd_by_lvl: Dict[str, List[float]] = {lvl: [] for lvl in LEVELS}
            sc_by_lvl: Dict[str, List[float]] = {lvl: [] for lvl in LEVELS}

            for p in paths:
                reps: Dict[str, SchematicEvalReport] = {"clean": clean_reports[p]}
                for lvl in LEVELS[1:]:
                    mutated_root = _clone_root_sharing_lib_symbols(raw_roots[p])
                    _apply_perturbation_to_root(mutated_root, p.name, mode, lvl, seed=seed)
                    if use_svg:
                        out_p = tmp / f"{p.stem}__{mode}__{lvl}.kicad_sch"
                        out_p.write_text(sexpdata.dumps(mutated_root), encoding="utf-8")
                        reps[lvl] = evaluate_schematic(
                            out_p,
                            run_erc_check=False,
                            use_svg=True,
                            bands=active_bands,
                            kicad_cli=kicad_cli,
                        )
                    else:
                        parsed_mut = parse_schematic_root(
                            mutated_root, p, lib_defs=lib_defs_cache[p]
                        )
                        reps[lvl] = evaluate_parsed_schematic(
                            parsed_mut,
                            run_erc_check=False,
                            use_svg=False,
                            bands=active_bands,
                            kicad_cli=kicad_cli,
                        )

                lex_keys = [reps[lvl].score.compare_key() for lvl in LEVELS]
                read_keys = [reps[lvl].score.readability_score for lvl in LEVELS]

                tau_lex, c_lex, d_lex, t_lex = _kendall_tau_descending(lex_keys)
                _, c_r, d_r, t_r = _kendall_tau_descending(read_keys)

                mode_conc += c_lex
                mode_disc += d_lex
                mode_ties += t_lex
                read_conc += c_r
                read_disc += d_r
                read_ties += t_r

                for lvl in LEVELS:
                    hd_by_lvl[lvl].append(float(reps[lvl].hard_defects.total))
                    sc_by_lvl[lvl].append(float(reps[lvl].score.readability_score))
                for lvl in LEVELS[1:]:
                    clean_total += 1
                    if reps["clean"].score.compare_key() > reps[lvl].score.compare_key():
                        clean_wins += 1

                per_case.append(
                    {
                        "sheet": p.name,
                        "mode": mode,
                        "lex_tau": round(tau_lex, 4),
                        "hard_defects": {lvl: reps[lvl].hard_defects.total for lvl in LEVELS},
                        "readability": {lvl: round(reps[lvl].score.readability_score, 2) for lvl in LEVELS},
                    }
                )

            total_pairs = mode_conc + mode_disc + mode_ties
            total_read_pairs = read_conc + read_disc + read_ties
            lex_tau = (mode_conc - mode_disc) / total_pairs if total_pairs else 1.0
            lex_acc = mode_conc / total_pairs if total_pairs else 1.0
            read_tau = (read_conc - read_disc) / total_read_pairs if total_read_pairs else 1.0

            all_concordant += mode_conc
            all_discordant += mode_disc
            all_pairs += total_pairs
            all_clean_wins += clean_wins
            all_clean_total += clean_total

            mode_summaries[mode] = PerturbationModeSummary(
                mode=mode,
                sheets_evaluated=len(paths),
                lex_kendall_tau=lex_tau,
                lex_pairwise_accuracy=lex_acc,
                lex_clean_beats_degraded_rate=clean_wins / max(1, clean_total),
                readability_kendall_tau=read_tau,
                mean_hard_defects_by_level={
                    lvl: (sum(vals) / len(vals) if vals else 0.0) for lvl, vals in hd_by_lvl.items()
                },
                mean_readability_by_level={
                    lvl: (sum(vals) / len(vals) if vals else 0.0) for lvl, vals in sc_by_lvl.items()
                },
            )

    overall_acc = all_concordant / max(1, all_pairs)
    overall_tau = (all_concordant - all_discordant) / max(1, all_pairs)
    overall_clean = all_clean_wins / max(1, all_clean_total)

    return PerturbationValidationReport(
        sheets_tested=len(paths),
        modes=mode_summaries,
        overall_lex_kendall_tau=overall_tau,
        overall_lex_pairwise_accuracy=overall_acc,
        overall_clean_beats_degraded_rate=overall_clean,
        per_case=per_case,
    )
