#!/usr/bin/env python3
"""Audit downloaded human KiCad schematics using kicad-cli SVG export and schematic_eval.

Run via:
    uv run python benchmarks/human_kicad_corpus/audit_corpus.py
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List

CORPUS_DIR = Path(__file__).resolve().parent
REPO_ROOT = CORPUS_DIR.parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from circuit_synth.quality_assurance.schematic_eval import evaluate_schematic  # noqa: E402

_VERSION_RE = re.compile(r"\(version\s+(\d+)\)")
_GENERATOR_RE = re.compile(r'\(generator\s+"?([^"\)\s]+)"?\)')
_PAPER_RE = re.compile(r'\(paper\s+"([^"]+)"')


def extract_header_meta(path: Path) -> Dict[str, str]:
    head = path.read_text(encoding="utf-8", errors="ignore")[:2048]
    v = _VERSION_RE.search(head)
    g = _GENERATOR_RE.search(head)
    p = _PAPER_RE.search(head)
    return {
        "kicad_version": v.group(1) if v else "unknown",
        "generator": g.group(1) if g else "unknown",
        "paper": p.group(1) if p else "unknown",
    }


def main() -> None:
    raw_manifest_path = CORPUS_DIR / "manifest.raw.json"
    if not raw_manifest_path.is_file():
        raw_manifest_path = CORPUS_DIR / "manifest.json"
    if not raw_manifest_path.is_file():
        print("Missing manifest.json / manifest.raw.json; run fetch_corpus.py first.", file=sys.stderr)
        sys.exit(1)

    raw = json.loads(raw_manifest_path.read_text(encoding="utf-8"))
    results: List[Dict[str, Any]] = []

    print(
        f"{'ID':34s} {'Ver':>8s} {'SVG':>3s} {'Cmp':>4s} {'Pwr':>4s} {'Wir':>4s} "
        f"{'Lbl':>4s} {'Hard':>4s} {'Score':>6s} {'W/L':>5s} {'Fill':>5s}"
    )
    print("-" * 98)

    for entry in raw["entries"]:
        sch_path = CORPUS_DIR / entry["local_path"]
        if not sch_path.is_file():
            continue
        hdr = extract_header_meta(sch_path)
        try:
            report = evaluate_schematic(sch_path, run_erc_check=False, use_svg=True)
            f = report.features
            hd = report.hard_defects
            sc = report.score
            svg_ok = f.text_source == "svg"
            audit = {
                "ok": True,
                "svg_ok": svg_ok,
                "text_source": f.text_source,
                "kicad_version": hdr["kicad_version"],
                "generator": hdr["generator"],
                "paper": hdr["paper"],
                "page_size_mm": [round(report.page_size_mm[0], 1), round(report.page_size_mm[1], 1)],
                "component_count": f.component_count,
                "power_symbol_count": f.power_symbol_count,
                "net_count": f.net_count,
                "wire_segment_count": f.wire_segment_count,
                "label_count": f.label_count,
                "hard_defects_total": hd.total,
                "hard_defects": {
                    "text_text": hd.text_text_overlaps,
                    "text_wire": hd.text_wire_overlaps,
                    "text_symbol": hd.text_symbol_overlaps,
                    "symbol_symbol": hd.symbol_symbol_overlaps,
                    "wire_through_symbol": hd.wire_through_symbol,
                    "four_way_junctions": hd.four_way_junctions,
                    "power_orientation": hd.power_orientation_violations,
                    "detached_annotations": hd.detached_annotations,
                },
                "readability_score": round(sc.readability_score, 2),
                "features": {
                    "wire_vs_label_ratio": round(f.wire_vs_label_ratio, 4),
                    "crossings_per_net": round(f.crossings_per_net, 4),
                    "mean_bends_per_net": round(f.mean_bends_per_net, 4),
                    "wire_mst_ratio": round(f.wire_mst_ratio, 4),
                    "left_to_right_signal_flow": round(f.left_to_right_signal_flow, 4),
                    "passive_orientation_score": round(f.passive_orientation_score, 4),
                    "normalized_net_span": round(f.normalized_net_span, 4),
                    "pin_collinearity_ratio": round(f.pin_collinearity_ratio, 4),
                    "component_alignment_score": round(f.component_alignment_score, 4),
                    "bbox_fill_ratio": round(f.bbox_fill_ratio, 4),
                    "occupied_envelope_ratio": round(f.occupied_envelope_ratio, 4),
                },
            }
            print(
                f"{entry['id']:34s} {hdr['kicad_version']:>8s} {'YES' if svg_ok else 'NO ':>3s} "
                f"{f.component_count:>4d} {f.power_symbol_count:>4d} {f.wire_segment_count:>4d} "
                f"{f.label_count:>4d} {hd.total:>4d} {sc.readability_score:>6.2f} "
                f"{f.wire_vs_label_ratio:>5.2f} {f.occupied_envelope_ratio:>5.2f}"
            )
        except Exception as exc:
            audit = {"ok": False, "svg_ok": False, "error": str(exc), **hdr}
            print(f"{entry['id']:34s} {hdr['kicad_version']:>8s} ERR  {exc}")

        merged = dict(entry)
        merged["audit"] = audit
        results.append(merged)

    # Compute corpus-wide empirical quantiles across passing sheets
    valid = [r for r in results if r["audit"].get("ok") and r["audit"].get("svg_ok") and r["audit"]["component_count"] >= 5]
    summary_bands: Dict[str, Dict[str, float]] = {}
    if valid:
        feat_keys = list(valid[0]["audit"]["features"].keys())
        for k in feat_keys:
            vals = sorted(r["audit"]["features"][k] for r in valid)
            n = len(vals)
            p15 = vals[max(0, min(n - 1, int(round(0.15 * (n - 1)))))]
            p50 = statistics.median(vals)
            p85 = vals[max(0, min(n - 1, int(round(0.85 * (n - 1)))))]
            std = statistics.stdev(vals) if n >= 2 else 0.0
            summary_bands[k] = {
                "p15": round(p15, 4),
                "median": round(p50, 4),
                "p85": round(p85, 4),
                "mean": round(statistics.mean(vals), 4),
                "stdev": round(std, 4),
            }

    domain_counts: Dict[str, int] = {}
    org_counts: Dict[str, int] = {}
    for r in valid:
        domain_counts[r["domain"]] = domain_counts.get(r["domain"], 0) + 1
        org_counts[r["source_org"]] = org_counts.get(r["source_org"], 0) + 1

    out_path = CORPUS_DIR / "manifest.json"
    out_path.write_text(
        json.dumps(
            {
                "corpus_name": "circuit-synth Human KiCad Schematic Corpus",
                "description": (
                    "Curated corpus of high-quality human-designed open-source KiCad schematics "
                    "for calibrating and validating schematic readability & reviewability metrics."
                ),
                "total_sheets": len(results),
                "verified_svg_sheets": len(valid),
                "domains": dict(sorted(domain_counts.items())),
                "sources": dict(sorted(org_counts.items())),
                "empirical_bands": summary_bands,
                "entries": results,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"\nValid (SVG OK & >=5 components): {len(valid)} / {len(results)}")
    print(f"Wrote {out_path}")
    if summary_bands:
        print("\n=== Empirical Human Corpus Feature Bands [P15 .. Median .. P85] ===")
        for k, b in summary_bands.items():
            print(f"  {k:<28s}  P15={b['p15']:<7.4f}  Med={b['median']:<7.4f}  P85={b['p85']:<7.4f}  (std={b['stdev']:.4f})")


if __name__ == "__main__":
    main()
