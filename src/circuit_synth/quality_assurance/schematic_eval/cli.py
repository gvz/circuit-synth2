"""CLI for evaluating, calibrating, validating, and comparing KiCad schematics."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from .benchmark import (
    BenchmarkDiffReport,
    BenchmarkSuiteReport,
    compare_benchmark_suites,
    render_pairwise_audit_html,
    run_benchmark_suite,
)
from .calibration import (
    DEFAULT_CALIBRATED_BANDS_PATH,
    CalibrationResult,
    calibrate_corpus,
)
from .metrics import ReadabilityBands, evaluate_schematic
from .models import SchematicEvalReport
from .perturbations import MODES, PerturbationValidationReport, run_perturbation_validation
from .visualizer import render_diagnostic_svg


def format_report_text(report: SchematicEvalReport) -> str:
    """Format a single SchematicEvalReport as a readable terminal summary."""
    t0 = report.tier0
    hd = report.hard_defects
    f = report.features
    sc = report.score

    lines = [
        f"Schematic: {report.schematic_path}",
        f"Page: {report.page_size_mm[0]:.1f} x {report.page_size_mm[1]:.1f} mm  |  "
        f"Components: {f.component_count} (+{f.power_symbol_count} power)  |  "
        f"Nets: {f.net_count}  |  Wires: {f.wire_segment_count}  |  Labels: {f.label_count}  |  "
        f"Text source: {f.text_source}",
        "",
        "=== Lexicographic Score ===",
        f"  Tier 0 Gate:        {'PASS' if sc.tier0_pass else 'FAIL'} "
        f"(ERC errors={t0.erc_errors}, warnings={t0.erc_warnings}, out_of_frame={t0.out_of_frame_count}, off_grid={t0.off_grid_count})",
        f"  Hard Defects:       {sc.hard_defect_count}  (target: 0)",
        f"  Readability Score:  {sc.readability_score:.2f} / 100.00",
        "",
        "=== Hard Defects Breakdown ===",
        f"  text_text_overlaps:           {hd.text_text_overlaps}",
        f"  text_wire_overlaps:           {hd.text_wire_overlaps}",
        f"  text_symbol_overlaps:         {hd.text_symbol_overlaps}",
        f"  symbol_symbol_overlaps:       {hd.symbol_symbol_overlaps}",
        f"  wire_through_symbol:          {hd.wire_through_symbol}",
        f"  four_way_junctions:           {hd.four_way_junctions}",
        f"  power_orientation_violations: {hd.power_orientation_violations}",
        f"  detached_annotations:         {hd.detached_annotations}",
        "",
        "=== Readability Subscores (0-100) ===",
    ]
    for k, v in sc.subscores.items():
        lines.append(f"  {k:<22s} {v:6.2f}")

    lines.extend(
        [
            "",
            "=== Key Readability Features ===",
            f"  wire_vs_label_ratio:          {f.wire_vs_label_ratio:.3f}  (short_labeled_pairs={f.short_labeled_net_pairs})",
            f"  wire_crossings:               {f.wire_crossings}  ({f.crossings_per_net:.3f}/net)",
            f"  wire_bends:                   {f.total_wire_bends}  ({f.mean_bends_per_net:.2f}/net)",
            f"  wire_mst_ratio:               {f.wire_mst_ratio:.3f}  (total_len={f.total_wire_length_mm:.1f}mm, non_ortho={f.non_orthogonal_wires})",
            f"  left_to_right_signal_flow:    {f.left_to_right_signal_flow:.3f}  (edges={f.directed_flow_edges})",
            f"  passive_orientation_score:    {f.passive_orientation_score:.3f}",
            f"  power_orientation_score:      {f.power_orientation_score:.3f}",
            f"  net_span_mm (median / p90):   {f.median_net_span_mm:.1f} / {f.p90_net_span_mm:.1f}  (norm={f.normalized_net_span:.3f})",
            f"  pin_collinearity_ratio:       {f.pin_collinearity_ratio:.3f}",
            f"  component_alignment_score:    {f.component_alignment_score:.3f}",
            f"  density (fill / envelope):    {f.bbox_fill_ratio:.3f} / {f.occupied_envelope_ratio:.3f}",
        ]
    )

    hard_list = [d for d in report.defects if d.severity in ("tier0", "hard")]
    if hard_list:
        lines.append("")
        lines.append(f"=== Top Hard/Tier0 Defects ({len(hard_list)} total) ===")
        for d in hard_list[:15]:
            loc = f" @ ({d.location[0]:.1f}, {d.location[1]:.1f})" if d.location else ""
            lines.append(f"  [{d.category}] {d.message}{loc}")
        if len(hard_list) > 15:
            lines.append(f"  ... and {len(hard_list) - 15} more")

    return "\n".join(lines)


def format_comparison_text(base: SchematicEvalReport, cand: SchematicEvalReport) -> str:
    """Format side-by-side comparison of baseline vs candidate schematics."""
    bk = base.score.compare_key()
    ck = cand.score.compare_key()
    if ck > bk:
        verdict = "CANDIDATE IMPROVED"
    elif ck < bk:
        verdict = "CANDIDATE REGRESSED"
    else:
        verdict = "TIE"

    rows = [
        ("Tier 0 Pass", str(base.tier0.passed), str(cand.tier0.passed), ""),
        ("ERC Errors", f"{base.tier0.erc_errors}", f"{cand.tier0.erc_errors}", f"{cand.tier0.erc_errors - base.tier0.erc_errors:+d}"),
        ("Out of Frame", f"{base.tier0.out_of_frame_count}", f"{cand.tier0.out_of_frame_count}", f"{cand.tier0.out_of_frame_count - base.tier0.out_of_frame_count:+d}"),
        ("Hard Defects (total)", f"{base.hard_defects.total}", f"{cand.hard_defects.total}", f"{cand.hard_defects.total - base.hard_defects.total:+d}"),
        ("  text-text overlaps", f"{base.hard_defects.text_text_overlaps}", f"{cand.hard_defects.text_text_overlaps}", f"{cand.hard_defects.text_text_overlaps - base.hard_defects.text_text_overlaps:+d}"),
        ("  text-wire overlaps", f"{base.hard_defects.text_wire_overlaps}", f"{cand.hard_defects.text_wire_overlaps}", f"{cand.hard_defects.text_wire_overlaps - base.hard_defects.text_wire_overlaps:+d}"),
        ("  text-sym overlaps", f"{base.hard_defects.text_symbol_overlaps}", f"{cand.hard_defects.text_symbol_overlaps}", f"{cand.hard_defects.text_symbol_overlaps - base.hard_defects.text_symbol_overlaps:+d}"),
        ("  wire-through-sym", f"{base.hard_defects.wire_through_symbol}", f"{cand.hard_defects.wire_through_symbol}", f"{cand.hard_defects.wire_through_symbol - base.hard_defects.wire_through_symbol:+d}"),
        ("  4-way junctions", f"{base.hard_defects.four_way_junctions}", f"{cand.hard_defects.four_way_junctions}", f"{cand.hard_defects.four_way_junctions - base.hard_defects.four_way_junctions:+d}"),
        ("  power orientation", f"{base.hard_defects.power_orientation_violations}", f"{cand.hard_defects.power_orientation_violations}", f"{cand.hard_defects.power_orientation_violations - base.hard_defects.power_orientation_violations:+d}"),
        ("Readability Score", f"{base.score.readability_score:.2f}", f"{cand.score.readability_score:.2f}", f"{cand.score.readability_score - base.score.readability_score:+.2f}"),
        ("  wire_vs_label_ratio", f"{base.features.wire_vs_label_ratio:.3f}", f"{cand.features.wire_vs_label_ratio:.3f}", f"{cand.features.wire_vs_label_ratio - base.features.wire_vs_label_ratio:+.3f}"),
        ("  wire_crossings", f"{base.features.wire_crossings}", f"{cand.features.wire_crossings}", f"{cand.features.wire_crossings - base.features.wire_crossings:+d}"),
        ("  mean_bends_per_net", f"{base.features.mean_bends_per_net:.2f}", f"{cand.features.mean_bends_per_net:.2f}", f"{cand.features.mean_bends_per_net - base.features.mean_bends_per_net:+.2f}"),
        ("  wire_mst_ratio", f"{base.features.wire_mst_ratio:.3f}", f"{cand.features.wire_mst_ratio:.3f}", f"{cand.features.wire_mst_ratio - base.features.wire_mst_ratio:+.3f}"),
        ("  signal_flow (L->R)", f"{base.features.left_to_right_signal_flow:.3f}", f"{cand.features.left_to_right_signal_flow:.3f}", f"{cand.features.left_to_right_signal_flow - base.features.left_to_right_signal_flow:+.3f}"),
        ("  median_net_span_mm", f"{base.features.median_net_span_mm:.1f}", f"{cand.features.median_net_span_mm:.1f}", f"{cand.features.median_net_span_mm - base.features.median_net_span_mm:+.1f}"),
        ("  pin_collinearity", f"{base.features.pin_collinearity_ratio:.3f}", f"{cand.features.pin_collinearity_ratio:.3f}", f"{cand.features.pin_collinearity_ratio - base.features.pin_collinearity_ratio:+.3f}"),
    ]

    lines = [
        f"Baseline:  {base.schematic_path}",
        f"Candidate: {cand.schematic_path}",
        f"Verdict:   {verdict}  (base={bk} vs cand={ck})",
        "",
        f"{'Metric':<26s} {'Baseline':>10s} {'Candidate':>10s} {'Delta':>10s}",
        "-" * 60,
    ]
    for name, bval, cval, delta in rows:
        lines.append(f"{name:<26s} {bval:>10s} {cval:>10s} {delta:>10s}")
    return "\n".join(lines)


def format_calibration_text(result: CalibrationResult) -> str:
    """Format empirical corpus calibration summary."""
    lines = [
        f"=== Phase 2 Empirical Corpus Calibration (n = {result.corpus_size} human sheets) ===",
        f"Human Calibrated Readability Score: "
        f"min={result.human_score_stats['min']:.1f}, "
        f"P15={result.human_score_stats['p15']:.1f}, "
        f"median={result.human_score_stats['median']:.1f}, "
        f"P85={result.human_score_stats['p85']:.1f}, "
        f"max={result.human_score_stats['max']:.1f}",
        "",
        f"{'Feature':<28s} {'P15':>7s} {'Median':>7s} {'P85':>7s} {'Std':>7s}  -> Band [low, high] (sigma)",
        "-" * 88,
    ]
    bands_dict = result.bands.to_dict()
    band_name_map = {
        "left_to_right_signal_flow": "left_to_right_flow",
        "passive_orientation_score": "passive_orientation",
        "power_orientation_score": "power_orientation",
        "pin_collinearity_ratio": "pin_collinearity",
        "component_alignment_score": "component_alignment",
    }
    for feat, st in result.feature_stats.items():
        bname = band_name_map.get(feat, feat)
        b = bands_dict.get(bname, {})
        bstr = f"[{b['low']:.3f}, {b['high']:.3f}] (σ={b['sigma']:.3f})" if isinstance(b, dict) else ""
        lines.append(
            f"{feat:<28s} {st['p15']:7.3f} {st['median']:7.3f} {st['p85']:7.3f} {st['std']:7.3f}  -> {bstr}"
        )

    lines.extend(["", "=== Hard Defect Audit Across Human Corpus ==="])
    for k, total in result.hard_defect_sums.items():
        nz = result.hard_defect_nonzero_sheets.get(k, 0)
        lines.append(f"  {k:<30s} sum={total:4d}  ({nz}/{result.corpus_size} sheets > 0)")
    return "\n".join(lines)


def format_perturbation_text(report: PerturbationValidationReport) -> str:
    """Format synthetic perturbation rank-correlation report."""
    lines = [
        f"=== Phase 2 Synthetic Degradation Sanity Suite (n = {report.sheets_tested} sheets) ===",
        f"Overall Lexicographic Kendall tau:       {report.overall_lex_kendall_tau:.4f}",
        f"Overall Lexicographic Pairwise Accuracy: {report.overall_lex_pairwise_accuracy * 100:.2f}%",
        f"Overall Clean > Degraded Rate:           {report.overall_clean_beats_degraded_rate * 100:.2f}%",
        "",
        f"{'Mode':<28s} {'Lex τ':>7s} {'PairAcc':>8s} {'Cln>Deg':>8s} {'Read τ':>7s}  HardDef (C/M/M/S)         Readability (C/M/M/S)",
        "-" * 116,
    ]
    for mode, s in report.modes.items():
        hd = s.mean_hard_defects_by_level
        rd = s.mean_readability_by_level
        hd_str = f"{hd['clean']:4.1f}/{hd['mild']:4.1f}/{hd['medium']:4.1f}/{hd['severe']:4.1f}"
        rd_str = f"{rd['clean']:4.1f}/{rd['mild']:4.1f}/{rd['medium']:4.1f}/{rd['severe']:4.1f}"
        lines.append(
            f"{mode:<28s} {s.lex_kendall_tau:7.4f} {s.lex_pairwise_accuracy * 100:7.2f}% "
            f"{s.lex_clean_beats_degraded_rate * 100:7.2f}% {s.readability_kendall_tau:7.4f}  "
            f"{hd_str:<24s}  {rd_str}"
        )
    return "\n".join(lines)


def format_benchmark_text(report: BenchmarkSuiteReport) -> str:
    """Format a Phase 3 benchmark suite report as a terminal table + defect hotspots."""
    s = report.summary
    lines = [
        f"=== Phase 3 Benchmark Suite: {report.label} (draw_wires={report.draw_wires}, n={s['circuits_evaluated']}) ===",
        f"Netlist Pass: {s['netlist_pass_count']}/{s['circuits_evaluated']}  |  "
        f"Zero-Hard-Defect Circuits: {s['zero_hard_defect_circuits']}/{s['circuits_evaluated']}  |  "
        f"Total Hard Defects: {s['total_hard_defects']} (mean={s['mean_hard_defects']:.2f})  |  "
        f"Mean Readability: {s['mean_readability_score']:.2f}  |  "
        f"Mean Wire/Label: {s['mean_wire_vs_label_ratio']:.3f}",
        "",
        f"{'Circuit':<24s} {'NL':>4s} {'ERC':>4s} {'OOF':>4s} {'HardDef':>7s} {'Read':>7s} {'Wire%':>7s}  Paired Human Gap",
        "-" * 92,
    ]
    for c in report.circuits:
        nl_str = "PASS" if c.netlist_ok is True else ("FAIL" if c.netlist_ok is False else "N/A")
        human_str = ""
        if c.human_ref:
            paired = next((sh for sh in c.sheets if sh.sheet_name == c.paired_sheet_name), c.sheets[0])
            hd_gap = paired.hard_defects_total - c.human_ref.hard_defects_total
            rd_gap = paired.readability_score - c.human_ref.readability_score
            human_str = f"vs {c.human_ref.sheet_name}: HD {hd_gap:+d}, Read {rd_gap:+.1f}"
        lines.append(
            f"{c.name:<24s} {nl_str:>4s} {c.erc_errors:4d} {c.out_of_frame:4d} "
            f"{c.hard_defects_total:7d} {c.readability_score:7.2f} {c.wire_vs_label_ratio * 100:6.1f}%  {human_str}"
        )

    lines.extend(["", "=== Top Hard Defect Hotspots Across Suite ==="])
    for cat, count in s.get("hard_defect_hotspots", {}).items():
        if count > 0:
            lines.append(f"  {cat:<30s} {count:4d}")
    if all(v == 0 for v in s.get("hard_defect_hotspots", {}).values()):
        lines.append("  (none - zero hard defects across all benchmark circuits!)")
    return "\n".join(lines)


def format_benchmark_diff_text(diff: BenchmarkDiffReport) -> str:
    """Format baseline vs candidate benchmark diff with regression gate verdict."""
    gate_str = "PASS" if diff.passed_regression_gate else "FAIL"
    lines = [
        f"=== Phase 3 Hill-Climb Diff: {diff.baseline_label} -> {diff.candidate_label} ===",
        f"Verdict: {diff.verdict}  |  Regression Gate: {gate_str}  |  "
        f"HardDef Delta: {diff.total_hard_defects_delta:+d}  |  "
        f"Mean Readability Delta: {diff.mean_readability_delta:+.2f}  |  "
        f"Mean Wire Ratio Delta: {diff.mean_wire_ratio_delta:+.3f}",
        "",
        f"{'Circuit':<24s} {'Status':<15s} {'HardDef (B->C)':>16s} {'Read (B->C)':>18s} {'Wire% (B->C)':>16s}  Notes",
        "-" * 108,
    ]
    for it in diff.items:
        hd_s = f"{it.base_hard_defects}->{it.cand_hard_defects} ({it.cand_hard_defects - it.base_hard_defects:+d})"
        rd_s = f"{it.base_readability:.1f}->{it.cand_readability:.1f} ({it.cand_readability - it.base_readability:+.1f})"
        wr_s = f"{it.base_wire_ratio * 100:.0f}%->{it.cand_wire_ratio * 100:.0f}%"
        notes = ", ".join(it.regression_reasons)
        lines.append(f"{it.name:<24s} {it.status:<15s} {hd_s:>16s} {rd_s:>18s} {wr_s:>16s}  {notes}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="schematic_eval",
        description="Evaluate, calibrate, validate, and benchmark KiCad schematic readability and reviewability.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_eval = sub.add_parser("evaluate", help="Evaluate one KiCad .kicad_sch file")
    p_eval.add_argument("schematic", type=Path, help="Path to .kicad_sch file")
    p_eval.add_argument("--json", dest="json_out", type=Path, default=None, help="Write JSON report to path")
    p_eval.add_argument("--svg", dest="svg_out", type=Path, default=None, help="Write annotated diagnostic SVG to path")
    p_eval.add_argument("--bands", type=Path, default=None, help="Optional calibrated_bands.json override")
    p_eval.add_argument("--no-erc", action="store_true", help="Skip kicad-cli ERC check")
    p_eval.add_argument("--no-svg-text", action="store_true", help="Use estimated text boxes instead of kicad-cli SVG export")

    p_cmp = sub.add_parser("compare", help="Compare baseline vs candidate schematic")
    p_cmp.add_argument("baseline", type=Path, help="Baseline .kicad_sch file")
    p_cmp.add_argument("candidate", type=Path, help="Candidate .kicad_sch file")
    p_cmp.add_argument("--bands", type=Path, default=None, help="Optional calibrated_bands.json override")
    p_cmp.add_argument("--no-erc", action="store_true", help="Skip kicad-cli ERC check")
    p_cmp.add_argument("--no-svg-text", action="store_true", help="Use estimated text boxes instead of kicad-cli SVG export")

    p_cal = sub.add_parser("calibrate", help="Calibrate ReadabilityBands against a human KiCad corpus")
    p_cal.add_argument("corpus", type=Path, help="Corpus directory or manifest.json path")
    p_cal.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_CALIBRATED_BANDS_PATH,
        help=f"Output JSON path (default: {DEFAULT_CALIBRATED_BANDS_PATH})",
    )
    p_cal.add_argument("--no-svg-text", action="store_true", help="Use estimated text boxes instead of kicad-cli SVG export")

    p_val = sub.add_parser("validate-perturbations", help="Run synthetic degradation rank-correlation suite")
    p_val.add_argument("corpus", type=Path, help="Corpus directory or manifest.json path")
    p_val.add_argument("--bands", type=Path, default=None, help="Optional calibrated_bands.json path")
    p_val.add_argument("--sample", type=int, default=None, help="Subsample N sheets from corpus")
    p_val.add_argument("--modes", nargs="+", choices=list(MODES), default=list(MODES), help="Perturbation modes to run")
    p_val.add_argument("--svg-text", action="store_true", help="Use kicad-cli SVG export for each perturbation (slower)")
    p_val.add_argument("--out", type=Path, default=None, help="Optional output JSON report path")

    p_bench = sub.add_parser("benchmark", help="Run Phase 3 circuit-synth benchmark suite")
    p_bench.add_argument("--circuits", nargs="+", default=None, help="Subset of benchmark circuit names to run")
    p_bench.add_argument("--label-mode", action="store_true", help="Generate with draw_wires=False instead of wire mode")
    p_bench.add_argument("--label", type=str, default=None, help="Human-readable run label")
    p_bench.add_argument("--bands", type=Path, default=None, help="Optional calibrated_bands.json override")
    p_bench.add_argument("--out", type=Path, default=None, help="Write benchmark JSON report to path")
    p_bench.add_argument("--artifacts-dir", type=Path, default=None, help="Save generated .kicad_sch and diagnostic SVGs")
    p_bench.add_argument("--audit-html", type=Path, default=None, help="Write Tier 2 visual audit HTML board")
    p_bench.add_argument("--compare-to", type=Path, default=None, help="Baseline benchmark JSON for regression gating")
    p_bench.add_argument("--fail-on-regression", action="store_true", help="Exit with code 2 if regression gate fails")
    p_bench.add_argument("--no-erc", action="store_true", help="Skip kicad-cli ERC check")
    p_bench.add_argument("--no-svg-text", action="store_true", help="Use estimated text boxes instead of kicad-cli SVG export")

    p_diff = sub.add_parser("diff", help="Compare two saved Phase 3 benchmark JSON reports")
    p_diff.add_argument("baseline", type=Path, help="Baseline benchmark JSON")
    p_diff.add_argument("candidate", type=Path, help="Candidate benchmark JSON")
    p_diff.add_argument("--out", type=Path, default=None, help="Optional JSON diff output path")
    p_diff.add_argument("--audit-html", type=Path, default=None, help="Write side-by-side Tier 2 HTML visual audit")
    p_diff.add_argument("--fail-on-regression", action="store_true", help="Exit with code 2 if regression gate fails")

    args = parser.parse_args(argv)

    if args.command == "evaluate":
        bands = ReadabilityBands.from_json_file(args.bands) if args.bands else None
        report = evaluate_schematic(
            args.schematic,
            run_erc_check=not args.no_erc,
            use_svg=not args.no_svg_text,
            bands=bands,
        )
        print(format_report_text(report))
        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(report.to_json(), encoding="utf-8")
            print(f"\nWrote JSON report: {args.json_out}")
        if args.svg_out:
            svg = render_diagnostic_svg(report, args.svg_out)
            if svg is not None:
                print(f"Wrote diagnostic SVG: {args.svg_out}")
            else:
                print("Warning: Could not export diagnostic SVG (kicad-cli unavailable)", file=sys.stderr)
        return 0

    if args.command == "compare":
        bands = ReadabilityBands.from_json_file(args.bands) if args.bands else None
        base = evaluate_schematic(
            args.baseline,
            run_erc_check=not args.no_erc,
            use_svg=not args.no_svg_text,
            bands=bands,
        )
        cand = evaluate_schematic(
            args.candidate,
            run_erc_check=not args.no_erc,
            use_svg=not args.no_svg_text,
            bands=bands,
        )
        print(format_comparison_text(base, cand))
        return 0

    if args.command == "calibrate":
        result = calibrate_corpus(
            args.corpus,
            use_svg=not args.no_svg_text,
            run_erc_check=False,
        )
        print(format_calibration_text(result))
        saved = result.save(args.out)
        print(f"\nSaved calibrated bands & audit to: {saved}")
        return 0

    if args.command == "validate-perturbations":
        bands = ReadabilityBands.from_json_file(args.bands) if args.bands else None
        report = run_perturbation_validation(
            args.corpus,
            bands=bands,
            modes=args.modes,
            sample_limit=args.sample,
            use_svg=args.svg_text,
        )
        print(format_perturbation_text(report))
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(report.to_json(), encoding="utf-8")
            print(f"\nSaved perturbation validation report to: {args.out}")
        return 0

    if args.command == "benchmark":
        bands = ReadabilityBands.from_json_file(args.bands) if args.bands else None
        report = run_benchmark_suite(
            circuit_names=args.circuits,
            draw_wires=not args.label_mode,
            label=args.label,
            artifacts_dir=args.artifacts_dir,
            bands=bands,
            run_erc_check=not args.no_erc,
            use_svg=not args.no_svg_text,
        )
        print(format_benchmark_text(report))
        if args.out:
            saved = report.save(args.out)
            print(f"\nSaved benchmark report to: {saved}")

        rc = 0
        base_report: Optional[BenchmarkSuiteReport] = None
        if args.compare_to:
            base_report = BenchmarkSuiteReport.from_json_file(args.compare_to)
            diff = compare_benchmark_suites(base_report, report)
            print("")
            print(format_benchmark_diff_text(diff))
            if args.fail_on_regression and not diff.passed_regression_gate:
                rc = 2

        if args.audit_html:
            html_out = render_pairwise_audit_html(
                base_report if base_report else report,
                report if base_report else None,
                args.audit_html,
            )
            print(f"Wrote Tier 2 visual audit HTML: {html_out}")
        return rc

    if args.command == "diff":
        base = BenchmarkSuiteReport.from_json_file(args.baseline)
        cand = BenchmarkSuiteReport.from_json_file(args.candidate)
        diff = compare_benchmark_suites(base, cand)
        print(format_benchmark_diff_text(diff))
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(diff.to_json(), encoding="utf-8")
            print(f"\nSaved diff report to: {args.out}")
        if args.audit_html:
            html_out = render_pairwise_audit_html(base, cand, args.audit_html)
            print(f"Wrote Tier 2 visual audit HTML: {html_out}")
        if args.fail_on_regression and not diff.passed_regression_gate:
            return 2
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
