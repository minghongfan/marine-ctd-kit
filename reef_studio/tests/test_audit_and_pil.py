import sys; sys.dont_write_bytecode = True
"""Tests for visual audit, pixel guard, grid/crop/composite, attestation, WCAG, and reef_pil_fix."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from typing import Any, Callable, List, Tuple

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core import canvas_audit
from core.canvas_audit import (
    HAS_PIL,
    choose_wcag_color,
    extract_padded_square_crop,
    extract_svg_text_nodes,
    feathered_composite,
    generate_reference_grid,
    get_pixel_guard_thresholds,
    normalize_label_text,
    parse_attestation_observations,
    relative_luminance,
    run_audit_only,
    verify_labels_against_plan,
    wcag_contrast_ratio,
)
from core.contract import managed_temp_dir
from tools import reef_labels, reef_pil_fix

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore


def _make_ctd_figure(
    path: Path,
    width: int = 800,
    height: int = 500,
    invert: bool = False,
    clip_edge: str = "",
    draw_ghost: bool = False,
    draw_typo: bool = False,
) -> None:
    if not HAS_PIL:
        raise RuntimeError("Pillow required for raster test fixtures.")
    img = Image.new("RGB", (width, height), (242, 249, 253))
    px = img.load()
    for y in range(height):
        t = float(y) / float(max(1, height - 1))
        r = int(round(240 - 25 * t))
        g = int(round(248 - 15 * t))
        b = int(round(252 - 8 * t))
        if invert:
            r, g, b = 255 - r, 80, 30
        for x in range(width):
            px[x, y] = (r, g, b)
    draw = ImageDraw.Draw(img)
    draw.rectangle([90, 80, width - 90, height - 80], outline=(11, 31, 58) if not invert else (255, 220, 40), width=2)
    draw.line([(120, 120), (350, 220), (650, 360)], fill=(14, 116, 144) if not invert else (240, 40, 180), width=4)
    if draw_ghost:
        draw.text((540, 26), "DRAFT", fill=(180, 30, 30))
    if draw_typo:
        draw.rectangle([120, 200, 290, 240], fill=(214, 238, 248))
        draw.text((140, 212), "Salinty", fill=(11, 31, 58))
    if clip_edge == "top":
        draw.rectangle([150, 0, 650, 2], fill=(10, 10, 10))
    elif clip_edge == "bottom":
        draw.rectangle([150, height - 2, 650, height - 1], fill=(10, 10, 10))
    elif clip_edge == "left":
        draw.rectangle([0, 100, 2, height - 100], fill=(10, 10, 10))
    elif clip_edge == "right":
        draw.rectangle([width - 2, 100, width - 1, height - 100], fill=(10, 10, 10))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), format="PNG")


def _cli(fn: Callable[[List[str]], int], argv: List[str]) -> Tuple[int, Any]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(argv)
    txt = buf.getvalue().strip()
    return (rc, json.loads(txt) if txt else {})


class TestAuditAndPilFix(unittest.TestCase):
    def test_01_normalize_exact_three_foldings_only(self) -> None:
        self.assertEqual(normalize_label_text("420 \u00b5mol kg\u207b\u00b9"), normalize_label_text("420 \u03bcmol kg\u207b\u00b9"))
        self.assertEqual(normalize_label_text("26.4 \u2103"), normalize_label_text("26.4 \u00b0C"))
        self.assertEqual(normalize_label_text("\u22122.5 dbar"), normalize_label_text("-2.5 dbar"))
        self.assertEqual(normalize_label_text("Line 1\n  Line   2"), "Line 1 Line 2")

    def test_02_normalize_forbids_subscript_and_superscript_degradation(self) -> None:
        self.assertNotEqual(normalize_label_text("CO\u2082"), normalize_label_text("CO2"))
        self.assertNotEqual(normalize_label_text("CaCO\u2083"), normalize_label_text("CaCO3"))
        self.assertNotEqual(normalize_label_text("HCO\u2083\u207b"), normalize_label_text("HCO3-"))
        self.assertNotEqual(normalize_label_text("kg\u207b\u00b9"), normalize_label_text("kg-1"))

    def test_03_parse_attestation_both_dict_and_list_shapes(self) -> None:
        d1 = parse_attestation_observations({"labels": {"L1": "Aragonite", "D1": {"erased": True}}})
        self.assertEqual(d1["L1"]["observed"], "Aragonite")
        self.assertTrue(d1["D1"]["erased"])

        d2 = parse_attestation_observations({"L1": "Salinity", "D1": ""})
        self.assertEqual(d2["L1"]["observed"], "Salinity")
        self.assertEqual(d2["D1"]["observed"], "")

        l1 = parse_attestation_observations(
            [{"tag": "L1", "observed": "pCO\u2082"}, {"id": "D1", "erased": True}]
        )
        self.assertEqual(l1["L1"]["observed"], "pCO\u2082")
        self.assertTrue(l1["D1"]["erased"])

    def test_04_deletion_accepts_erased_true_or_empty_and_rejects_ghost(self) -> None:
        plan = {
            "scenario": "long_title_and_delete",
            "target_language": "en",
            "labels": [{"tag": "D1", "action": "delete", "before": "DRAFT", "expected_text": ""}],
        }
        v_true = verify_labels_against_plan(plan, [{"tag": "D1", "erased": True}])
        self.assertTrue(v_true["all_verified"])
        v_empty = verify_labels_against_plan(plan, {"D1": ""})
        self.assertTrue(v_empty["all_verified"])
        v_ghost = verify_labels_against_plan(plan, {"D1": "DR..T"})
        self.assertFalse(v_ghost["all_verified"])
        self.assertEqual(v_ghost["labels"][0]["reason"], "DELETION_GHOST_DETECTED")

    def test_05_diagnoses_subscript_degradation_specifically(self) -> None:
        plan = {
            "scenario": "formula_fix",
            "target_language": "en",
            "labels": [{"tag": "F1", "action": "formula", "before": "CO2", "expected_text": "CO\u2082"}],
        }
        res = verify_labels_against_plan(plan, {"F1": "CO2"})
        self.assertFalse(res["all_verified"])
        self.assertEqual(res["labels"][0]["reason"], "SUBSCRIPT_OR_SUPERSCRIPT_DEGRADATION")

    def test_06_diagnoses_qualifier_drop_in_long_title_and_delete(self) -> None:
        plan = {
            "scenario": "long_title_and_delete",
            "target_language": "en",
            "labels": [
                {
                    "tag": "T1",
                    "action": "title_wrap",
                    "before": "Old",
                    "expected_text": "Pacific Reef Aragonite Transect 0-4000 m (CTD 2025)",
                }
            ],
        }
        res = verify_labels_against_plan(plan, {"T1": "Pacific Reef Aragonite Transect"})
        self.assertFalse(res["all_verified"])
        self.assertTrue(res["labels"][0]["reason"].startswith("QUALIFIER_DROPPED"))

    def test_07_glossary_translate_no_en_to_zh_qualifier_false_fail(self) -> None:
        plan = {
            "scenario": "glossary_translate",
            "target_language": "zh",
            "labels": [
                {
                    "tag": "G1",
                    "action": "translate",
                    "before": "Dissolved CO\u2082 (surface layer)",
                    "expected_text": "\u6eb6\u89e3CO\u2082\uff08\u8868\u5c42\uff09",
                }
            ],
        }
        res = verify_labels_against_plan(plan, {"G1": "\u6eb6\u89e3CO\u2082\uff08\u8868\u5c42\uff09"})
        self.assertTrue(res["all_verified"])
        self.assertEqual(res["labels"][0]["reason"], "EXACT_FOLDED_MATCH")

    def test_08_svg_text_node_extraction(self) -> None:
        with managed_temp_dir("reef_a08_") as root:
            svg = root / "ctd.svg"
            svg.write_text(
                '<svg xmlns="urn:marine:svg" width="600" height="300">'
                '<text x="10" y="30">Aragonite <tspan>\u03a9_arag</tspan></text>'
                '<text x="10" y="70">pCO\u2082 = 415 \u03bcatm</text>'
                "</svg>\n",
                encoding="utf-8",
            )
            nodes = extract_svg_text_nodes(svg)
            self.assertEqual(nodes, ["Aragonite \u03a9_arag", "pCO\u2082 = 415 \u03bcatm"])

    def test_09_wcag_luminance_and_contrast_auto_adjust(self) -> None:
        self.assertAlmostEqual(relative_luminance((0, 0, 0)), 0.0, places=5)
        self.assertAlmostEqual(relative_luminance((255, 255, 255)), 1.0, places=5)
        self.assertAlmostEqual(wcag_contrast_ratio((0, 0, 0), (255, 255, 255)), 21.0, places=3)
        self.assertAlmostEqual(wcag_contrast_ratio((120, 120, 120), (120, 120, 120)), 1.0, places=3)

        pass_res = choose_wcag_color("#0B1F3A", (245, 250, 253), min_contrast=3.0)
        self.assertFalse(pass_res["auto_adjusted"])
        self.assertGreaterEqual(pass_res["contrast_ratio"], 3.0)

        fix_res = choose_wcag_color("#DDEEFF", (235, 245, 252), min_contrast=3.0)
        self.assertTrue(fix_res["auto_adjusted"])
        self.assertGreaterEqual(fix_res["contrast_ratio"], 3.0)

    def test_10_grid_renders_in_work_and_marks_never_send_to_model(self) -> None:
        with managed_temp_dir("reef_a10_") as root:
            src = root / "fig.png"
            work = root / "work"
            _make_ctd_figure(src, 800, 500)
            info = generate_reference_grid(src, work)
            self.assertFalse(info["send_to_model"])
            self.assertTrue(Path(info["grid_path"]).exists())

    def test_11_padded_square_crop_and_feathered_composite(self) -> None:
        with managed_temp_dir("reef_a11_") as root:
            src = root / "wide.png"
            work = root / "work"
            _make_ctd_figure(src, 1200, 500)
            meta = extract_padded_square_crop(src, (200, 150, 400, 220), work, normalized=False, pad_ratio=0.15, tag="f1")
            cw, ch = meta["crop_size"]
            self.assertEqual(cw, ch)
            out_comp = work / "composited.png"
            res = feathered_composite(src, Path(meta["crop_path"]), Path(meta["meta_path"]), out_comp, work)
            self.assertEqual(res["output_size"], [1200, 500])
            aud = run_audit_only(src, out_comp, work / "aud")
            self.assertTrue(aud["pixel_guard_pass"])

    def test_12_audit_only_clean_edit_and_zero_output_writes(self) -> None:
        with managed_temp_dir("reef_a12_") as root:
            orig = root / "orig.png"
            cand = root / "cand.png"
            work = root / "work"
            out_dir = root / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            _make_ctd_figure(orig, 800, 500)
            _make_ctd_figure(cand, 800, 500)
            rc, rep = _cli(reef_labels.main, ["audit-only", "--original", str(orig), "--edited", str(cand), "--work-dir", str(work)])
            self.assertEqual(rc, 0)
            self.assertTrue(rep["pixel_guard_pass"])
            self.assertGreaterEqual(rep["grid_corr"], 0.88)
            self.assertGreaterEqual(rep["color_cos"], 0.95)
            self.assertTrue(Path(rep["artifacts"]["diff_heatmap"]).exists())
            self.assertTrue(Path(rep["artifacts"]["strip_3x_compare"]).exists())
            self.assertTrue(Path(rep["artifacts"]["tiles_2x2_sheet"]).exists())
            self.assertEqual(len(rep["artifacts"]["tiles_2x2"]), 4)
            self.assertEqual(list(out_dir.iterdir()), [])

    def test_13_audit_only_rejects_color_shift_and_inversion(self) -> None:
        with managed_temp_dir("reef_a13_") as root:
            orig = root / "orig.png"
            bad = root / "bad.png"
            _make_ctd_figure(orig, 800, 500, invert=False)
            _make_ctd_figure(bad, 800, 500, invert=True)
            rep = run_audit_only(orig, bad, root / "work")
            self.assertFalse(rep["pixel_guard_pass"])
            self.assertFalse(rep["color_cos_ok"])
            self.assertFalse(rep["grid_corr_ok"])

    def test_14_audit_only_aspect_tolerance_pass_vs_fail_and_non_destructive(self) -> None:
        with managed_temp_dir("reef_a14_") as root:
            orig = root / "orig.png"
            slight = root / "slight.png"
            warped = root / "warped.png"
            _make_ctd_figure(orig, 800, 500)
            _make_ctd_figure(slight, 824, 500)  # +3.0% <= 5%
            _make_ctd_figure(warped, 920, 500)  # +15.0% > 5%

            before_bytes = slight.read_bytes()
            rep_ok = run_audit_only(orig, slight, root / "work_ok")
            self.assertTrue(rep_ok["aspect_ok"])
            # Comparison-only bilinear alignment must NEVER alter candidate PNG on disk
            self.assertEqual(slight.read_bytes(), before_bytes)

            rep_bad = run_audit_only(orig, warped, root / "work_bad")
            self.assertFalse(rep_bad["aspect_ok"])
            self.assertFalse(rep_bad["pixel_guard_pass"])

    def test_15_audit_only_detects_2px_edge_clipping_as_non_blocking_warning(self) -> None:
        with managed_temp_dir("reef_a15_") as root:
            orig = root / "orig.png"
            _make_ctd_figure(orig, 600, 400)
            for edge in ("top", "bottom", "left", "right"):
                clipped = root / ("clip_" + edge + ".png")
                _make_ctd_figure(clipped, 600, 400, clip_edge=edge)
                rep = run_audit_only(orig, clipped, root / ("work_" + edge))
                self.assertFalse(rep["edge_clip_ok"], "Failed to detect clipping on " + edge)
                self.assertIn(edge, rep["edge_clipping"]["clipped_edges"])
                self.assertTrue(rep["pixel_guard_pass"], "2px edge clipping must be non-blocking warning")
                self.assertEqual(rep["failures"], [])
                self.assertTrue(any("EDGE_CLIPPING_2PX" in w for w in rep["warnings"]))

    def test_16_pil_fix_erase_removes_ghost_cleanly(self) -> None:
        with managed_temp_dir("reef_a16_") as root:
            clean = root / "clean.png"
            dirty = root / "dirty.png"
            fixed = root / "fixed.png"
            _make_ctd_figure(clean, 800, 500, draw_ghost=False)
            _make_ctd_figure(dirty, 800, 500, draw_ghost=True)
            rc, tel = _cli(
                reef_pil_fix.main,
                ["--in", str(dirty), "--out", str(fixed), "--mode", "erase", "--box", "532,20,620,46"],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(tel["mode"], "erase")
            aud = run_audit_only(clean, fixed, root / "work")
            self.assertTrue(aud["pixel_guard_pass"])

    def test_17_pil_fix_replace_honors_font_rules_wcag_and_normalized_box(self) -> None:
        with managed_temp_dir("reef_a17_") as root:
            src = root / "typo.png"
            out_png = root / "fixed.png"
            rules = root / "font_rules.json"
            report = root / "patch_report.json"
            _make_ctd_figure(src, 800, 500, draw_typo=True)
            rules.write_text(
                json.dumps({"family": "Arial", "min_font_size_px": 12, "max_font_size_px": 24, "min_contrast_ratio": 4.5}),
                encoding="utf-8",
            )
            rc, tel = _cli(
                reef_pil_fix.main,
                [
                    "--in", str(src),
                    "--out", str(out_png),
                    "--mode", "replace",
                    "--box", "150,400,362,480",
                    "--normalized",
                    "--text", "Salinity (psu)",
                    "--color", "#D8EEF8",
                    "--font-rules", str(rules),
                    "--report", str(report),
                ],
            )
            self.assertEqual(rc, 0)
            self.assertTrue(tel["contrast_auto_adjusted"])
            self.assertGreaterEqual(tel["wcag_contrast_ratio"], 4.5)
            self.assertLessEqual(tel["font_size_px"], 24)
            self.assertTrue(report.exists())

    def test_18_pil_fix_pure_pillow_fallback_without_numpy(self) -> None:
        with managed_temp_dir("reef_a18_") as root:
            src = root / "dirty.png"
            out_png = root / "fixed_nonumpy.png"
            _make_ctd_figure(src, 400, 260, draw_ghost=True)
            orig_flag = reef_pil_fix.HAS_NUMPY
            try:
                reef_pil_fix.HAS_NUMPY = False
                tel = reef_pil_fix.apply_surgical_pil_fix(
                    input_path=src,
                    output_path=out_png,
                    mode="erase",
                    box=(220, 15, 310, 45),
                )
                self.assertEqual(tel["status"], "patched")
                self.assertTrue(out_png.exists())
            finally:
                reef_pil_fix.HAS_NUMPY = orig_flag

    def test_19_scenario_adaptive_pixel_guard_thresholds_and_cli_flag(self) -> None:
        self.assertEqual(get_pixel_guard_thresholds("glossary_translate"), (0.78, 0.85))
        self.assertEqual(get_pixel_guard_thresholds("long_title_and_delete"), (0.84, 0.90))
        self.assertEqual(get_pixel_guard_thresholds("targeted_typo"), (0.88, 0.92))
        self.assertEqual(get_pixel_guard_thresholds("formula_fix"), (0.88, 0.92))

        with managed_temp_dir("reef_a19_") as root:
            orig = root / "orig.png"
            cand = root / "cand.png"
            _make_ctd_figure(orig, 800, 500)
            _make_ctd_figure(cand, 800, 500)
            rc, rep = _cli(
                reef_labels.main,
                [
                    "audit-only",
                    "--original", str(orig),
                    "--edited", str(cand),
                    "--scenario", "glossary_translate",
                    "--work-dir", str(root / "work_g"),
                ],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(rep["scenario"], "glossary_translate")
            self.assertAlmostEqual(rep["grid_corr_threshold"], 0.78)
            self.assertAlmostEqual(rep["color_cos_threshold"], 0.85)
            self.assertEqual(rep["changed_ratio"], 0.0)
            self.assertTrue(rep["pixel_guard_pass"])

    def test_20_mild_structural_drift_soft_warning_vs_large_change_hard_fail(self) -> None:
        with managed_temp_dir("reef_a20_") as root:
            # Mostly white scientific figure with concentrated colored legend band
            orig = root / "orig.png"
            mild = root / "mild.png"
            severe = root / "severe.png"

            base = Image.new("RGB", (600, 400), (255, 255, 255))
            d0 = ImageDraw.Draw(base)
            d0.rectangle([60, 60, 260, 120], fill=(20, 90, 150))
            d0.rectangle([300, 260, 540, 320], fill=(20, 90, 150))
            base.save(str(orig), format="PNG")

            # Localized small edit (~4% pixels changed) that lowers grid_corr slightly below 0.88
            im_m = base.copy()
            dm = ImageDraw.Draw(im_m)
            dm.rectangle([60, 60, 260, 102], fill=(255, 255, 255))  # 200x42 = 8400 px (~3.5% <= 8%)
            im_m.save(str(mild), format="PNG")

            # Larger structural alteration (>8% pixels changed)
            im_s = base.copy()
            ds = ImageDraw.Draw(im_s)
            ds.rectangle([60, 60, 260, 120], fill=(255, 255, 255))
            ds.rectangle([280, 140, 540, 240], fill=(20, 90, 150))
            im_s.save(str(severe), format="PNG")

            r_mild = run_audit_only(orig, mild, root / "work_mild", scenario="targeted_typo")
            self.assertLessEqual(r_mild["changed_ratio"], 0.08)
            self.assertGreaterEqual(r_mild["grid_corr"], 0.65)
            if not r_mild["grid_corr_ok"]:
                self.assertTrue(r_mild["pixel_guard_pass"])
                self.assertTrue(any("MILD_STRUCTURAL_DRIFT" in w for w in r_mild["warnings"]))

            r_sev = run_audit_only(orig, severe, root / "work_sev", scenario="targeted_typo")
            self.assertGreater(r_sev["changed_ratio"], 0.08)
            self.assertFalse(r_sev["pixel_guard_pass"])

    def test_21_edge_clipping_non_blocking_through_finalize(self) -> None:
        with managed_temp_dir("reef_a21_") as root:
            in_dir = root / "input"
            work_dir = root / "work"
            out_dir = root / "output"
            in_dir.mkdir(parents=True, exist_ok=True)
            orig = in_dir / "reef.png"
            clipped = work_dir / "edited_clipped.png"
            _make_ctd_figure(orig, 800, 500)
            _make_ctd_figure(clipped, 800, 500, clip_edge="top")
            (in_dir / "case.json").write_text(
                json.dumps(
                    {
                        "case_id": "v4-edge-warn",
                        "artwork": "reef.png",
                        "labels": [{"tag": "L1", "action": "replace", "before": "Salinty", "after": "Salinity"}],
                    }
                ),
                encoding="utf-8",
            )
            rc_i, _ = _cli(reef_labels.main, ["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
            self.assertEqual(rc_i, 0)
            attest = work_dir / "reading.json"
            attest.write_text(json.dumps({"L1": "Salinity"}), encoding="utf-8")
            rc_f, fin = _cli(
                reef_labels.main,
                [
                    "finalize",
                    "--plan", str(work_dir / "plan.starter.json"),
                    "--native-edit", str(clipped),
                    "--attest", str(attest),
                    "--output-dir", str(out_dir),
                    "--work-dir", str(work_dir),
                ],
            )
            self.assertEqual(rc_f, 0)
            self.assertEqual(fin["status"], "completed")
            self.assertTrue(any("EDGE_CLIPPING_2PX" in w for w in fin["warnings"]))
            lc = json.loads((out_dir / "labels_check.json").read_text(encoding="utf-8"))
            self.assertFalse(lc["pixel_guard"]["edge_clip_ok"])
            self.assertTrue(lc["pixel_guard"]["pixel_guard_pass"])

    def test_22_benign_fullwidth_punctuation_and_cjk_line_wrap_folding(self) -> None:
        # Full-width <-> half-width punctuation folding
        self.assertEqual(
            normalize_label_text("\u6df1\u5ea6\uff1a100 m\uff08\u8868\u5c42\uff0c\u590f\u5b63\uff09"),
            normalize_label_text("\u6df1\u5ea6: 100 m(\u8868\u5c42, \u590f\u5b63)"),
        )
        # CJK character line-break spacing folding
        self.assertEqual(
            normalize_label_text("\u6eb6\u89e3\u6c27\n\u6d53\u5ea6\n\uff08\u6df1\u5c42\u6c34\uff09"),
            normalize_label_text("\u6eb6\u89e3\u6c27\u6d53\u5ea6(\u6df1\u5c42\u6c34)"),
        )
        self.assertEqual(
            normalize_label_text("\u6eb6\u89e3\nCO\u2082\n\uff08\u8868\u5c42\uff09"),
            normalize_label_text("\u6eb6\u89e3CO\u2082(\u8868\u5c42)"),
        )
        # Strict subscript/superscript enforcement preserved even alongside CJK folding
        self.assertNotEqual(
            normalize_label_text("\u6eb6\u89e3CO\u2082\uff08\u8868\u5c42\uff09"),
            normalize_label_text("\u6eb6\u89e3CO2(\u8868\u5c42)"),
        )
        self.assertNotEqual(normalize_label_text("CaCO\u2083"), normalize_label_text("CaCO3"))
        self.assertNotEqual(normalize_label_text("HCO\u2083\u207b"), normalize_label_text("HCO3-"))


if __name__ == "__main__":
    unittest.main()
