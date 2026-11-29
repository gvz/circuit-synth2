"""Unit and integration tests for the schematic readability evaluator (Phases 1 & 2)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from circuit_synth.quality_assurance.schematic_eval import (
    BenchmarkCircuitResult,
    BenchmarkSheetSummary,
    BenchmarkSuiteReport,
    ReadabilityBands,
    Rect,
    Segment,
    TargetBand,
    calibrate_corpus,
    compare_benchmark_suites,
    ensure_kicad_symbol_dir,
    evaluate_schematic,
    load_default_bands,
    parse_schematic,
    render_diagnostic_svg,
    render_pairwise_audit_html,
    run_perturbation_validation,
)
from circuit_synth.quality_assurance.schematic_eval.cli import main as cli_main

HAS_KICAD_CLI = shutil.which("kicad-cli") is not None
HUMAN_CIRCUIT4_DIR = Path(__file__).parents[1] / "test_data" / "kicad9" / "kicad_projects" / "circuit4"

# Minimal valid KiCad lib_symbols block with R, GND, and +3V3
_MINIMAL_LIB_SYMBOLS = """
  (lib_symbols
    (symbol "Device:R" (pin_numbers hide) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "R" (at 2.032 0 90) (effects (font (size 1.27 1.27))))
      (property "Value" "R" (at 0 0 90) (effects (font (size 1.27 1.27))))
      (symbol "R_0_1"
        (rectangle (start -1.016 -2.54) (end 1.016 2.54)
          (stroke (width 0.254) (type default)) (fill (type none))
        )
      )
      (symbol "R_1_1"
        (pin passive line (at 0 3.81 270) (length 1.27) (name "~" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin passive line (at 0 -3.81 90) (length 1.27) (name "~" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "power:GND" (power) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "#PWR" (at 0 -6.35 0) (effects (font (size 1.27 1.27)) hide))
      (property "Value" "GND" (at 0 -3.81 0) (effects (font (size 1.27 1.27))))
      (symbol "GND_0_1"
        (polyline (pts (xy 0 0) (xy 0 -1.27) (xy 1.27 -1.27) (xy 0 -2.54) (xy -1.27 -1.27) (xy 0 -1.27))
          (stroke (width 0) (type default)) (fill (type none))
        )
      )
      (symbol "GND_1_1"
        (pin power_in line (at 0 0 270) (length 0) hide (name "GND" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
      )
    )
    (symbol "power:+3V3" (power) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "#PWR" (at 0 -3.81 0) (effects (font (size 1.27 1.27)) hide))
      (property "Value" "+3V3" (at 0 3.556 0) (effects (font (size 1.27 1.27))))
      (symbol "+3V3_0_1"
        (polyline (pts (xy -0.762 1.27) (xy 0 2.54)) (stroke (width 0) (type default)) (fill (type none)))
        (polyline (pts (xy 0 0) (xy 0 2.54)) (stroke (width 0) (type default)) (fill (type none)))
        (polyline (pts (xy 0 2.54) (xy 0.762 1.27)) (stroke (width 0) (type default)) (fill (type none)))
      )
      (symbol "+3V3_1_1"
        (pin power_in line (at 0 0 90) (length 0) hide (name "+3V3" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
      )
    )
  )
"""


def _make_sch(tmp_path: Path, name: str, body: str) -> Path:
    content = f"""(kicad_sch (version 20231120) (generator "test")
  (uuid "00000000-0000-0000-0000-000000000001")
  (paper "A4")
{_MINIMAL_LIB_SYMBOLS}
{body}
)
"""
    p = tmp_path / f"{name}.kicad_sch"
    p.write_text(content, encoding="utf-8")
    return p


def _resistor_sexpr(
    ref: str,
    val: str,
    x: float,
    y: float,
    rot: float = 0,
    ref_xy: tuple[float, float] | None = None,
    val_xy: tuple[float, float] | None = None,
    uid: str = "11111111-1111-1111-1111-111111111111",
) -> str:
    rx, ry = ref_xy if ref_xy is not None else (x + 3.81, y - 1.27)
    vx, vy = val_xy if val_xy is not None else (x + 3.81, y + 1.27)
    return f"""
  (symbol (lib_id "Device:R") (at {x} {y} {rot}) (unit 1) (in_bom yes) (on_board yes)
    (uuid "{uid}")
    (property "Reference" "{ref}" (at {rx} {ry} 0) (effects (font (size 1.27 1.27))))
    (property "Value" "{val}" (at {vx} {vy} 0) (effects (font (size 1.27 1.27))))
  )
"""


def _power_sexpr(
    lib_id: str,
    ref: str,
    val: str,
    x: float,
    y: float,
    rot: float = 0,
    uid: str = "22222222-2222-2222-2222-222222222222",
) -> str:
    val_y = y + 3.81 if "GND" in val else y - 3.81
    return f"""
  (symbol (lib_id "{lib_id}") (at {x} {y} {rot}) (unit 1) (in_bom yes) (on_board yes)
    (uuid "{uid}")
    (property "Reference" "{ref}" (at {x} {y} 0) (effects (font (size 1.27 1.27)) hide))
    (property "Value" "{val}" (at {x} {val_y} 0) (effects (font (size 1.27 1.27))))
  )
"""


def _wire_sexpr(x1: float, y1: float, x2: float, y2: float, uid: str = "33333333-3333-3333-3333-333333333333") -> str:
    return f"""
  (wire (pts (xy {x1} {y1}) (xy {x2} {y2})) (stroke (width 0) (type default)) (uuid "{uid}"))
"""


def test_geometry_primitives_and_target_band():
    s1 = Segment(0.0, 5.0, 10.0, 5.0)
    s2 = Segment(5.0, 0.0, 5.0, 10.0)
    assert s1.proper_crossing(s2) == pytest.approx((5.0, 5.0))

    # Touching at endpoint is NOT a proper crossing
    s3 = Segment(10.0, 5.0, 10.0, 10.0)
    assert s1.proper_crossing(s3) is None

    r = Rect(2.0, 2.0, 8.0, 8.0)
    assert r.segment_intersects(s1)
    assert not r.segment_intersects(Segment(0.0, 0.0, 10.0, 0.0))

    band = TargetBand(0.5, 1.0, 0.25)
    assert band.score(0.75) == 100.0
    assert band.score(0.5) == 100.0
    assert 0.0 < band.score(0.25) < 100.0
    assert band.score(0.0) < band.score(0.25)


def test_clean_wired_divider_has_zero_hard_defects(tmp_path: Path):
    # Clean vertical resistor divider: +3V3 -> R1 -> MID -> R2 -> GND
    body = (
        _power_sexpr("power:+3V3", "#PWR01", "+3V3", 101.6, 50.8, rot=0, uid="p1")
        + _wire_sexpr(101.6, 50.8, 101.6, 57.15, uid="w1")
        + _resistor_sexpr("R1", "10k", 101.6, 60.96, rot=0, uid="r1")
        + _wire_sexpr(101.6, 64.77, 101.6, 72.39, uid="w2")
        + _resistor_sexpr("R2", "10k", 101.6, 76.20, rot=0, uid="r2")
        + _wire_sexpr(101.6, 80.01, 101.6, 86.36, uid="w3")
        + _power_sexpr("power:GND", "#PWR02", "GND", 101.6, 86.36, rot=0, uid="p2")
    )
    sch = _make_sch(tmp_path, "clean_divider", body)
    report = evaluate_schematic(sch, run_erc_check=False, use_svg=HAS_KICAD_CLI)

    assert report.tier0.passed is True
    assert report.tier0.out_of_frame_count == 0
    assert report.tier0.off_grid_count == 0
    assert report.hard_defects.total == 0
    assert report.features.wire_vs_label_ratio == pytest.approx(1.0)
    assert report.features.pin_collinearity_ratio == pytest.approx(1.0)
    assert report.features.wire_crossings == 0
    assert report.features.passive_orientation_score == pytest.approx(1.0)
    assert report.score.readability_score > 85.0


def test_label_soup_ranks_strictly_below_direct_wiring(tmp_path: Path):
    # Same two resistors, but replace the MID wire with two local labels 20mm apart
    wired_body = (
        _resistor_sexpr("R1", "10k", 101.6, 60.96, rot=90, ref_xy=(101.6, 57.15), val_xy=(101.6, 64.77), uid="r1")
        + _wire_sexpr(105.41, 60.96, 123.19, 60.96, uid="w_mid")
        + _resistor_sexpr("R2", "10k", 127.0, 60.96, rot=90, ref_xy=(127.0, 57.15), val_xy=(127.0, 64.77), uid="r2")
    )
    label_soup_body = (
        _resistor_sexpr("R1", "10k", 101.6, 60.96, rot=90, ref_xy=(101.6, 57.15), val_xy=(101.6, 64.77), uid="r1")
        + _resistor_sexpr("R2", "10k", 127.0, 60.96, rot=90, ref_xy=(127.0, 57.15), val_xy=(127.0, 64.77), uid="r2")
        + '  (label "MID" (at 105.41 60.96 0) (effects (font (size 1.27 1.27))) (uuid "l1"))\n'
        + '  (label "MID" (at 123.19 60.96 180) (effects (font (size 1.27 1.27))) (uuid "l2"))\n'
    )
    sch_wired = _make_sch(tmp_path, "wired", wired_body)
    sch_soup = _make_sch(tmp_path, "label_soup", label_soup_body)

    rep_wired = evaluate_schematic(sch_wired, run_erc_check=False, use_svg=False)
    rep_soup = evaluate_schematic(sch_soup, run_erc_check=False, use_svg=False)

    assert rep_wired.features.wire_vs_label_ratio == pytest.approx(1.0)
    assert rep_soup.features.wire_vs_label_ratio == pytest.approx(0.0)
    assert rep_soup.features.short_labeled_net_pairs == 1
    # Anti-Goodhart: deleting wires must NOT score higher on readability
    assert rep_wired.score.readability_score > rep_soup.score.readability_score + 20.0
    assert rep_wired.score.compare_key() > rep_soup.score.compare_key()


def test_detects_all_hard_defect_types(tmp_path: Path):
    body = (
        # Two overlapping resistors (symbol-symbol overlap)
        _resistor_sexpr("R1", "10k", 60.96, 60.96, rot=0, ref_xy=(60.96, 60.96), val_xy=(60.96, 60.96), uid="r1")
        + _resistor_sexpr("R2", "10k", 61.50, 60.96, rot=0, ref_xy=(120.0, 60.96), val_xy=(65.0, 62.0), uid="r2")
        # Wire passing straight through R3 body
        + _resistor_sexpr("R3", "4.7k", 101.6, 60.96, rot=0, uid="r3")
        + _wire_sexpr(95.25, 60.96, 107.95, 60.96, uid="w_thru")
        # 4-way junction at (152.4, 60.96)
        + _wire_sexpr(139.7, 60.96, 165.1, 60.96, uid="w_h")
        + _wire_sexpr(152.4, 50.8, 152.4, 71.12, uid="w_v")
        + '  (junction (at 152.4 60.96) (diameter 0) (color 0 0 0 0) (uuid "j1"))\n'
        # Pure wire crossing WITHOUT junction at (190.5, 60.96)
        + _wire_sexpr(177.8, 60.96, 203.2, 60.96, uid="w_ch")
        + _wire_sexpr(190.5, 50.8, 190.5, 71.12, uid="w_cv")
        # Upside-down power symbols: GND rotated 180 (pointing up) and +3V3 rotated 180 (pointing down)
        + _power_sexpr("power:GND", "#PWR01", "GND", 101.6, 101.6, rot=180, uid="p_bad_gnd")
        + _power_sexpr("power:+3V3", "#PWR02", "+3V3", 127.0, 101.6, rot=180, uid="p_bad_vcc")
    )
    sch = _make_sch(tmp_path, "defects", body)
    report = evaluate_schematic(sch, run_erc_check=False, use_svg=False)

    hd = report.hard_defects
    assert hd.symbol_symbol_overlaps >= 1
    assert hd.text_text_overlaps >= 1
    assert hd.text_symbol_overlaps >= 1
    assert hd.wire_through_symbol >= 1
    assert hd.four_way_junctions == 1
    assert hd.power_orientation_violations == 2
    assert hd.detached_annotations >= 1  # R2 ref at x=120mm (~58mm away)
    assert report.features.wire_crossings == 1  # Only the non-junction crossing


def test_out_of_frame_fails_tier0(tmp_path: Path):
    body = _resistor_sexpr("R1", "10k", 295.0, 205.0, rot=0, uid="r_oof")
    sch = _make_sch(tmp_path, "oof", body)
    report = evaluate_schematic(sch, run_erc_check=False, use_svg=False)

    assert report.tier0.passed is False
    assert report.tier0.out_of_frame_count >= 1
    assert report.score.compare_key()[0] == 0


@pytest.mark.skipif(not HAS_KICAD_CLI, reason="kicad-cli not installed")
@pytest.mark.parametrize("sheet_name", ["usb.kicad_sch", "regulator.kicad_sch", "led.kicad_sch", "light_sensor.kicad_sch"])
def test_human_reference_schematics_have_zero_false_positive_hard_defects(sheet_name: str):
    sch_path = HUMAN_CIRCUIT4_DIR / sheet_name
    if not sch_path.exists():
        pytest.skip(f"Missing fixture {sch_path}")

    report = evaluate_schematic(sch_path, run_erc_check=False, use_svg=True)
    assert report.features.text_source == "svg"
    assert report.tier0.out_of_frame_count == 0
    assert report.tier0.off_grid_count == 0
    assert report.hard_defects.total == 0
    # Tiny 3-part tutorial sheets have low occupied_envelope_ratio vs full human production sheets
    assert report.score.readability_score >= 80.0


@pytest.mark.skipif(not HAS_KICAD_CLI, reason="kicad-cli not installed")
def test_diagnostic_svg_overlay_and_cli(tmp_path: Path):
    sch_path = HUMAN_CIRCUIT4_DIR / "regulator.kicad_sch"
    if not sch_path.exists():
        pytest.skip(f"Missing fixture {sch_path}")

    json_out = tmp_path / "report.json"
    svg_out = tmp_path / "diag.svg"
    rc = cli_main(["evaluate", str(sch_path), "--no-erc", "--json", str(json_out), "--svg", str(svg_out)])
    assert rc == 0
    assert json_out.exists()
    assert svg_out.exists()

    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["score"]["hard_defect_count"] == 0
    assert "readability_score" in payload["score"]

    svg_text = svg_out.read_text(encoding="utf-8")
    assert 'id="schematic-eval-overlay"' in svg_text
    assert "Schematic Eval (Phase 1)" in svg_text

    # Test compare command
    rc_cmp = cli_main(["compare", "--no-erc", str(sch_path), str(HUMAN_CIRCUIT4_DIR / "usb.kicad_sch")])
    assert rc_cmp == 0


def test_kicad_rotate_then_mirror_transform(tmp_path: Path):
    """KiCad applies symbol rotation first and mirror (x/y) afterwards."""
    content = """(kicad_sch (version 20231120) (generator "test")
  (uuid "00000000-0000-0000-0000-000000000001")
  (paper "A4")
  (lib_symbols
    (symbol "Custom:Asym" (in_bom yes) (on_board yes)
      (property "Reference" "U" (at 0 0 0) (effects (font (size 1.27 1.27))))
      (property "Value" "Asym" (at 0 0 0) (effects (font (size 1.27 1.27))))
      (symbol "Asym_0_1"
        (rectangle (start 0 0) (end 2.54 5.08) (stroke (width 0.254) (type default)) (fill (type none)))
      )
      (symbol "Asym_1_1"
        (pin passive line (at 2.54 5.08 0) (length 0) (name "P1" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
      )
    )
  )
  (symbol (lib_id "Custom:Asym") (at 100 100 90) (mirror x) (unit 1) (in_bom yes) (on_board yes)
    (uuid "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    (property "Reference" "U1" (at 100 90 0) (effects (font (size 1.27 1.27))))
    (property "Value" "Asym" (at 100 110 0) (effects (font (size 1.27 1.27))))
  )
)
"""
    sch = tmp_path / "asym_mirror.kicad_sch"
    sch.write_text(content, encoding="utf-8")
    parsed = parse_schematic(sch)
    assert len(parsed.symbols) == 1
    pin = parsed.symbols[0].pins[0]
    # Local (2.54, 5.08) -> rot +90° CCW in KiCad Y-up: (-5.08, 2.54)
    # -> mirror x (flips Y): (-5.08, -2.54) -> schematic Y-down: (100 - 5.08, 100 + 2.54)
    assert pin.connection_pos[0] == pytest.approx(94.92, abs=1e-3)
    assert pin.connection_pos[1] == pytest.approx(102.54, abs=1e-3)


def test_sideways_power_symbol_is_soft_not_hard(tmp_path: Path):
    body = (
        _power_sexpr("power:+3V3", "#PWR01", "+3V3", 101.6, 50.8, rot=270, uid="p1")
        + _power_sexpr("power:GND", "#PWR02", "GND", 101.6, 86.36, rot=90, uid="p2")
    )
    sch = _make_sch(tmp_path, "sideways_power", body)
    report = evaluate_schematic(sch, run_erc_check=False, use_svg=False)

    assert report.hard_defects.power_orientation_violations == 0
    assert report.features.power_orientation_score == pytest.approx(0.0)
    soft_pwr = [d for d in report.defects if d.category == "power_orientation" and d.severity == "soft"]
    assert len(soft_pwr) == 2


def test_calibrated_bands_round_trip_and_default_loading(tmp_path: Path):
    bands = load_default_bands()
    # Empirical human band from 50-sheet corpus has wider density range than Phase 1 defaults
    assert bands.occupied_envelope_ratio.low > 0.30
    assert bands.occupied_envelope_ratio.high > 0.80
    assert bands.left_to_right_flow.low == pytest.approx(0.70)

    out_json = tmp_path / "bands_copy.json"
    out_json.write_text(json.dumps({"bands": bands.to_dict()}, indent=2), encoding="utf-8")
    reloaded = ReadabilityBands.from_json_file(out_json)
    assert reloaded.to_dict() == bands.to_dict()


def test_calibrate_corpus_on_synthetic_sheets(tmp_path: Path):
    for idx in range(3):
        body = (
            _power_sexpr("power:+3V3", "#PWR01", "+3V3", 101.6, 50.8, rot=0, uid=f"p1_{idx}")
            + _wire_sexpr(101.6, 50.8, 101.6, 57.15, uid=f"w1_{idx}")
            + _resistor_sexpr("R1", "10k", 101.6, 60.96, rot=0, uid=f"r1_{idx}")
            + _wire_sexpr(101.6, 64.77, 101.6, 72.39, uid=f"w2_{idx}")
            + _resistor_sexpr("R2", "10k", 101.6, 76.20, rot=0, uid=f"r2_{idx}")
            + _wire_sexpr(101.6, 80.01, 101.6, 86.36, uid=f"w3_{idx}")
            + _power_sexpr("power:GND", "#PWR02", "GND", 101.6, 86.36, rot=0, uid=f"p2_{idx}")
        )
        _make_sch(tmp_path, f"sheet_{idx}", body)

    out_bands = tmp_path / "out_bands.json"
    cal = calibrate_corpus(tmp_path, use_svg=False)
    cal.save(out_bands)
    assert cal.corpus_size == 3
    assert out_bands.exists()
    # Sparse-sample guard keeps default L->R flow band when <10 qualifying sheets exist
    assert cal.bands.left_to_right_flow.low == pytest.approx(0.70)
    assert cal.bands.left_to_right_flow.high == pytest.approx(1.0)


def test_perturbation_validation_ranks_clean_above_degraded(tmp_path: Path):
    # Two clean vertical resistor dividers side by side so every perturbation mode has targets
    body = (
        _power_sexpr("power:+3V3", "#PWR01", "+3V3", 76.2, 50.8, rot=0, uid="p1")
        + _wire_sexpr(76.2, 50.8, 76.2, 57.15, uid="w1")
        + _resistor_sexpr("R1", "10k", 76.2, 60.96, rot=0, uid="r1")
        + _wire_sexpr(76.2, 64.77, 76.2, 72.39, uid="w2")
        + _resistor_sexpr("R2", "10k", 76.2, 76.20, rot=0, uid="r2")
        + _wire_sexpr(76.2, 80.01, 76.2, 86.36, uid="w3")
        + _power_sexpr("power:GND", "#PWR02", "GND", 76.2, 86.36, rot=0, uid="p2")
        + _power_sexpr("power:+3V3", "#PWR03", "+3V3", 127.0, 50.8, rot=0, uid="p3")
        + _wire_sexpr(127.0, 50.8, 127.0, 57.15, uid="w4")
        + _resistor_sexpr("R3", "4.7k", 127.0, 60.96, rot=0, uid="r3")
        + _wire_sexpr(127.0, 64.77, 127.0, 72.39, uid="w5")
        + _resistor_sexpr("R4", "4.7k", 127.0, 76.20, rot=0, uid="r4")
        + _wire_sexpr(127.0, 80.01, 127.0, 86.36, uid="w6")
        + _power_sexpr("power:GND", "#PWR04", "GND", 127.0, 86.36, rot=0, uid="p4")
    )
    sch = _make_sch(tmp_path, "two_dividers", body)
    report = run_perturbation_validation([sch], use_svg=False, seed=42)

    assert report.sheets_tested == 1
    assert report.overall_clean_beats_degraded_rate >= 0.90
    assert report.overall_lex_kendall_tau >= 0.70
    assert report.modes["combined"].lex_clean_beats_degraded_rate == pytest.approx(1.0)


def test_kicad9_sibling_hide_property_ignored_in_estimated_text(tmp_path: Path):
    """KiCad 9/10 stores `(hide yes)` directly on `(property ...)` outside `(effects ...)`."""
    body = """
  (symbol (lib_id "Device:R") (at 101.6 60.96 0) (unit 1) (in_bom yes) (on_board yes)
    (uuid "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    (property "Reference" "R1" (at 105.41 59.69 0) (effects (font (size 1.27 1.27)) (justify left)))
    (property "Value" "10k" (at 105.41 62.23 0) (effects (font (size 1.27 1.27)) (justify left)))
    (property "Footprint" "Resistor_SMD:R_0402_1005Metric" (at 101.6 60.96 0) (hide yes) (effects (font (size 1.27 1.27))))
    (property "Datasheet" "https://example.com/long-url" (at 101.6 60.96 0) (hide yes) (effects (font (size 1.27 1.27))))
  )
"""
    sch = _make_sch(tmp_path, "kicad9_hide", body)
    parsed = parse_schematic(sch)
    sym = parsed.symbols[0]
    assert sym.properties["Footprint"].hidden is True
    assert sym.properties["Datasheet"].hidden is True
    assert sym.properties["Reference"].hidden is False
    assert sym.properties["Reference"].justify_h == "left"

    report = evaluate_schematic(sch, run_erc_check=False, use_svg=False)
    assert report.hard_defects.text_text_overlaps == 0
    assert report.hard_defects.text_symbol_overlaps == 0


def _fake_circuit_result(
    name: str,
    *,
    hard_defects: int = 2,
    readability: float = 80.0,
    erc_errors: int = 0,
    netlist_ok: bool = True,
    wire_ratio: float = 0.75,
    diag_svg: str | None = None,
    clean_svg: str | None = None,
) -> BenchmarkCircuitResult:
    sheet = BenchmarkSheetSummary(
        sheet_name=f"{name}.kicad_sch",
        schematic_path=f"/tmp/{name}.kicad_sch",
        diagnostic_svg_path=diag_svg,
        clean_svg_path=clean_svg,
        tier0_pass=(erc_errors == 0),
        erc_errors=erc_errors,
        erc_warnings=0,
        out_of_frame=0,
        off_grid=0,
        hard_defects_total=hard_defects,
        hard_defects_breakdown={"text_symbol_overlaps": hard_defects},
        readability_score=readability,
        subscores={"wiring_economy": 80.0},
        key_features={"wire_vs_label_ratio": wire_ratio},
    )
    return BenchmarkCircuitResult(
        name=name,
        description=f"Synthetic {name}",
        draw_wires=True,
        netlist_ok=netlist_ok,
        netlist_error=None if netlist_ok else "mismatch",
        erc_errors=erc_errors,
        out_of_frame=0,
        off_grid=0,
        hard_defects_total=hard_defects,
        hard_defects_breakdown={"text_symbol_overlaps": hard_defects},
        readability_score=readability,
        wire_vs_label_ratio=wire_ratio,
        sheets=[sheet],
    )


def test_benchmark_regression_gate_verdicts():
    base = BenchmarkSuiteReport(
        label="base",
        draw_wires=True,
        circuits=[
            _fake_circuit_result("c1", hard_defects=3, readability=80.0),
            _fake_circuit_result("c2", hard_defects=1, readability=85.0),
        ],
        summary={},
    )
    # Case 1: Hard defect reduction with no regressions -> ACCEPT_IMPROVED
    cand_good = BenchmarkSuiteReport(
        label="cand_good",
        draw_wires=True,
        circuits=[
            _fake_circuit_result("c1", hard_defects=1, readability=82.0),
            _fake_circuit_result("c2", hard_defects=1, readability=85.0),
        ],
        summary={},
    )
    diff_good = compare_benchmark_suites(base, cand_good)
    assert diff_good.passed_regression_gate is True
    assert diff_good.verdict == "ACCEPT_IMPROVED"
    assert diff_good.total_hard_defects_delta == -2

    # Case 2: Net improvement overall, but c2 regresses by +1 hard defect -> REJECT_REGRESSION
    cand_reg = BenchmarkSuiteReport(
        label="cand_reg",
        draw_wires=True,
        circuits=[
            _fake_circuit_result("c1", hard_defects=0, readability=95.0),
            _fake_circuit_result("c2", hard_defects=2, readability=85.0),
        ],
        summary={},
    )
    diff_reg = compare_benchmark_suites(base, cand_reg)
    assert diff_reg.passed_regression_gate is False
    assert diff_reg.verdict == "REJECT_REGRESSION"
    assert diff_reg.items[1].status == "REGRESSED"

    # Case 3: Broken netlist -> REJECT_REGRESSION
    cand_nl = BenchmarkSuiteReport(
        label="cand_nl",
        draw_wires=True,
        circuits=[
            _fake_circuit_result("c1", hard_defects=0, readability=99.0, netlist_ok=False),
            _fake_circuit_result("c2", hard_defects=1, readability=85.0),
        ],
        summary={},
    )
    diff_nl = compare_benchmark_suites(base, cand_nl)
    assert diff_nl.passed_regression_gate is False
    assert "netlist_broken" in diff_nl.items[0].regression_reasons

    # Case 4: ERC error increase -> REJECT_REGRESSION
    cand_erc = BenchmarkSuiteReport(
        label="cand_erc",
        draw_wires=True,
        circuits=[
            _fake_circuit_result("c1", hard_defects=3, readability=80.0, erc_errors=1),
            _fake_circuit_result("c2", hard_defects=1, readability=85.0),
        ],
        summary={},
    )
    diff_erc = compare_benchmark_suites(base, cand_erc)
    assert diff_erc.passed_regression_gate is False


def test_pairwise_audit_html_generation(tmp_path: Path):
    svg_a = tmp_path / "a.svg"
    svg_b = tmp_path / "b.svg"
    svg_a.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>', encoding="utf-8")
    svg_b.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>', encoding="utf-8")

    left = BenchmarkSuiteReport(
        label="label_mode",
        draw_wires=False,
        circuits=[_fake_circuit_result("ldo", hard_defects=4, readability=70.0, diag_svg=str(svg_a), clean_svg=str(svg_a))],
        summary={},
    )
    right = BenchmarkSuiteReport(
        label="wire_mode",
        draw_wires=True,
        circuits=[_fake_circuit_result("ldo", hard_defects=1, readability=88.0, diag_svg=str(svg_b), clean_svg=str(svg_b))],
        summary={},
    )
    out_html = render_pairwise_audit_html(left, right, tmp_path / "audit.html")
    assert out_html.exists()
    content = out_html.read_text(encoding="utf-8")
    assert "Diagnostic Overlay" in content
    assert "Clean KiCad Render" in content
    assert "<rect" in content and "<circle" in content
    assert "HardDef -3" in content


@pytest.mark.skipif(not HAS_KICAD_CLI, reason="kicad-cli not installed")
def test_benchmark_suite_cli_e2e(tmp_path: Path):
    if ensure_kicad_symbol_dir() is None:
        pytest.skip("KiCad symbol library directory not available")

    out_json = tmp_path / "bench.json"
    art_dir = tmp_path / "artifacts"
    audit_html = tmp_path / "audit.html"
    rc = cli_main(
        [
            "benchmark",
            "--circuits",
            "ldo_decoupling",
            "transistor_switch",
            "--out",
            str(out_json),
            "--artifacts-dir",
            str(art_dir),
            "--audit-html",
            str(audit_html),
        ]
    )
    assert rc == 0
    assert out_json.exists()
    assert audit_html.exists()

    loaded = BenchmarkSuiteReport.from_json_file(out_json)
    assert len(loaded.circuits) == 2
    assert all(c.netlist_ok is True for c in loaded.circuits)
    ldo = next(c for c in loaded.circuits if c.name == "ldo_decoupling")
    if (HUMAN_CIRCUIT4_DIR / "regulator.kicad_sch").exists():
        assert ldo.human_ref is not None
        assert ldo.human_ref.hard_defects_total == 0



