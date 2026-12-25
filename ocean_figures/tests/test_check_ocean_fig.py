import sys; sys.dont_write_bytecode = True
"""Unit tests for independent figure verifier tools.check_ocean_fig."""

import json
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_utils import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    make_temp_dir,
    upsert_png_metadata_and_dpi,
)
from core.plot_spec import HAS_MATPLOTLIB, craft_figure
from tools.check_ocean_fig import audit_pdf_file, audit_svg_file, verify_ocean_figure


def _make_chl_csv(path: Path) -> Path:
    lines = ["station,basin,chl_a"]
    groups = [
        ("StA", "Pacific", [0.40, 0.44, 0.42, 0.45, 0.41, 0.43]),
        ("StA", "Southern", [0.75, 0.79, 0.77, 0.81, 0.76, 0.78]),
        ("StB", "Pacific", [1.10, 1.15, 1.12, 1.18, 1.11, 1.14]),
        ("StB", "Southern", [1.85, 1.92, 1.88, 1.95, 1.87, 1.90]),
    ]
    for st, bs, vals in groups:
        for v in vals:
            lines.append("{},{},{:.3f}".format(st, bs, v))
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


def _make_ctd_csv(path: Path) -> Path:
    lines = ["depth_m,basin,o2_umol_kg,omega_arag"]
    for d, po, so, pom, som in (
        (10, 212.0, 310.0, 3.5, 2.3),
        (100, 180.0, 275.0, 2.6, 1.8),
        (500, 70.0, 200.0, 1.1, 1.1),
        (1500, 95.0, 220.0, 0.7, 0.8),
    ):
        for delta in (-1.5, 0.0, 1.5):
            lines.append("{},Pacific,{:.2f},{:.3f}".format(d, po + delta, pom + delta * 0.01))
            lines.append("{},Southern,{:.2f},{:.3f}".format(d, so + delta, som + delta * 0.01))
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


class TestCheckOceanFig(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("ocean_test_check_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def test_verify_valid_bar_figure_passes_all_checks(self) -> None:
        csv_p = _make_chl_csv(self.tmp / "chl.csv")
        out = self.tmp / "out_bar"
        spec = {
            "title": "Surface Chlorophyll-a Across Pacific and Southern Stations",
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chl_a",
            "group_col": "basin",
            "show_error_bars": True,
            "error_type": "CI95",
            "output_stem": "chl_ok",
        }
        craft_figure(spec, csv_p, out)
        rep = verify_ocean_figure(out / "figure_manifest.json", require_all_formats=HAS_MATPLOTLIB)
        self.assertTrue(rep["passed"], msg=str(rep["errors"]))
        self.assertGreater(rep["checks"]["raw_data_consistency"]["checked_numeric_values"], 0)
        self.assertTrue(rep["checks"]["svg_integrity"]["passed"])
        self.assertTrue(rep["checks"]["color_accessibility"]["passed"])
        self.assertTrue(rep["checks"]["zero_baseline_bar"]["passed"])
        self.assertTrue(rep["checks"]["error_bar_disclosure"]["passed"])

    def test_verify_valid_profile_scatter_and_multipanel(self) -> None:
        csv_p = _make_ctd_csv(self.tmp / "ctd.csv")
        specs = [
            {
                "title": "CTD Vertical Oxygen Profile",
                "chart_type": "profile",
                "x_col": "o2_umol_kg",
                "y_col": "depth_m",
                "group_col": "basin",
                "invert_y": True,
                "show_error_bars": True,
                "error_type": "CI95",
                "output_stem": "prof_ok",
            },
            {
                "title": "Aragonite Saturation vs Depth",
                "chart_type": "scatter",
                "x_col": "depth_m",
                "y_col": "omega_arag",
                "group_col": "basin",
                "show_trendline": True,
                "output_stem": "scat_ok",
            },
            {
                "title": "Combined CTD Hydrography",
                "chart_type": "multi_panel",
                "output_stem": "mp_ok",
                "panels": [
                    {
                        "panel_tag": "a",
                        "title": "O2 Profile",
                        "chart_type": "profile",
                        "x_col": "o2_umol_kg",
                        "y_col": "depth_m",
                        "group_col": "basin",
                        "invert_y": True,
                        "show_error_bars": True,
                        "error_type": "SD",
                    },
                    {
                        "panel_tag": "b",
                        "title": "Omega vs Depth",
                        "chart_type": "scatter",
                        "x_col": "depth_m",
                        "y_col": "omega_arag",
                        "group_col": "basin",
                        "show_trendline": True,
                    },
                ],
            },
        ]
        for idx, sp in enumerate(specs):
            out = self.tmp / ("out_arch_" + str(idx))
            craft_figure(sp, csv_p, out)
            rep = verify_ocean_figure(out / "figure_manifest.json", require_all_formats=HAS_MATPLOTLIB)
            self.assertTrue(rep["passed"], msg="{} failed: {}".format(sp["chart_type"], rep["errors"]))

    def test_verify_stdlib_fallback_passes_and_strict_formats_fails(self) -> None:
        csv_p = _make_chl_csv(self.tmp / "fb.csv")
        out = self.tmp / "out_fb"
        spec = {
            "title": "Stdlib Fallback Bar",
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chl_a",
            "show_error_bars": True,
            "error_type": "CI95",
            "output_stem": "fb_ok",
        }
        craft_figure(spec, csv_p, out, force_stdlib_fallback=True)
        rep_soft = verify_ocean_figure(out / "figure_manifest.json", require_all_formats=False)
        self.assertTrue(rep_soft["passed"], msg=str(rep_soft["errors"]))
        self.assertTrue(len(rep_soft["warnings"]) >= 1)

        rep_strict = verify_ocean_figure(out / "figure_manifest.json", require_all_formats=True)
        self.assertFalse(rep_strict["passed"])

    def test_detect_png_low_dpi(self) -> None:
        if not HAS_MATPLOTLIB:
            return
        csv_p = _make_chl_csv(self.tmp / "dpi.csv")
        out = self.tmp / "out_dpi"
        man = craft_figure(
            {"chart_type": "bar", "x_col": "station", "y_col": "chl_a", "show_error_bars": True, "error_type": "CI95", "output_stem": "lowdpi"},
            csv_p,
            out,
        )
        upsert_png_metadata_and_dpi(out / man["formats"]["png"], {"data_hash": man["data_hash"]}, dpi=96, allowed_root=out)
        rep = verify_ocean_figure(out / "figure_manifest.json")
        self.assertFalse(rep["passed"])
        self.assertFalse(rep["checks"]["png_resolution"]["passed"])

    def test_detect_png_data_hash_mismatch(self) -> None:
        if not HAS_MATPLOTLIB:
            return
        csv_p = _make_chl_csv(self.tmp / "phash.csv")
        out = self.tmp / "out_phash"
        man = craft_figure(
            {"chart_type": "bar", "x_col": "station", "y_col": "chl_a", "show_error_bars": True, "error_type": "CI95", "output_stem": "phash"},
            csv_p,
            out,
        )
        upsert_png_metadata_and_dpi(out / man["formats"]["png"], {"data_hash": "0" * 64}, dpi=300, allowed_root=out)
        rep = verify_ocean_figure(out / "figure_manifest.json")
        self.assertFalse(rep["passed"])
        self.assertFalse(rep["checks"]["png_resolution"]["passed"])

    def test_detect_corrupt_pdf(self) -> None:
        bad_pdf = atomic_write_bytes(self.tmp / "bad.pdf", b"NOT A REAL PDF FILE")
        res = audit_pdf_file(bad_pdf, "abc")
        self.assertFalse(res["passed"])

        stub_pdf = atomic_write_bytes(self.tmp / "stub.pdf", b"%PDF-1.4\n1 0 obj\n<< /Type /Page >>\nendobj\n%%EOF\n")
        res2 = audit_pdf_file(stub_pdf, "abc")
        self.assertFalse(res2["passed"])

    def test_detect_svg_clipped_and_overlapping_text(self) -> None:
        svg_bad = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="400pt" height="300pt" viewBox="0 0 400 300">\n'
            '  <text x="100" y="100" font-size="12">Alpha_Label</text>\n'
            '  <text x="102" y="101" font-size="12">Beta_Overlap</text>\n'
            '  <text x="390" y="50" font-size="12">Clipped_Off_Right_Edge</text>\n'
            '</svg>\n'
        )
        p = atomic_write_text(self.tmp / "bad.svg", svg_bad)
        res = audit_svg_file(p)
        self.assertFalse(res["passed"])
        self.assertTrue(len(res["overlapping_texts"]) >= 1)
        self.assertTrue(len(res["clipped_texts"]) >= 1)

    def test_svg_rotated_y_axis_label_passes(self) -> None:
        svg_ok = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="400pt" height="300pt" viewBox="0 0 400 300">\n'
            '  <text x="200" y="25" font-size="12" text-anchor="middle">Ocean Title</text>\n'
            '  <text x="24" y="150" font-size="10" text-anchor="middle" transform="rotate(-90 24 150)">Depth (m)</text>\n'
            '</svg>\n'
        )
        p = atomic_write_text(self.tmp / "rot.svg", svg_ok)
        res = audit_svg_file(p)
        self.assertTrue(res["passed"], msg=str(res["errors"]))

    def test_detect_raw_data_tamper(self) -> None:
        csv_p = _make_chl_csv(self.tmp / "tamper.csv")
        out = self.tmp / "out_tamper"
        craft_figure(
            {"chart_type": "bar", "x_col": "station", "y_col": "chl_a", "show_error_bars": True, "error_type": "CI95", "output_stem": "t1"},
            csv_p,
            out,
        )
        txt = csv_p.read_text(encoding="utf-8").replace("0.400", "2.999", 1)
        atomic_write_text(csv_p, txt)
        rep = verify_ocean_figure(out / "figure_manifest.json")
        self.assertFalse(rep["passed"])
        self.assertFalse(rep["checks"]["raw_data_consistency"]["passed"])

    def test_detect_plotted_value_drift_in_manifest(self) -> None:
        csv_p = _make_chl_csv(self.tmp / "drift.csv")
        out = self.tmp / "out_drift"
        craft_figure(
            {"chart_type": "bar", "x_col": "station", "y_col": "chl_a", "show_error_bars": True, "error_type": "CI95", "output_stem": "d1"},
            csv_p,
            out,
        )
        man = json.loads((out / "figure_manifest.json").read_text(encoding="utf-8"))
        man["panels"][0]["summary"]["series"]["All"][0]["mean"] += 0.77
        atomic_write_json(out / "figure_manifest.json", man)
        rep = verify_ocean_figure(out / "figure_manifest.json")
        self.assertFalse(rep["passed"])
        self.assertFalse(rep["checks"]["raw_data_consistency"]["passed"])

    def test_detect_missing_n_disclosure_in_caption_and_manifest(self) -> None:
        csv_p = _make_chl_csv(self.tmp / "ndisc.csv")
        out = self.tmp / "out_ndisc"
        man = craft_figure(
            {"chart_type": "bar", "x_col": "station", "y_col": "chl_a", "show_error_bars": True, "error_type": "SD", "output_stem": "nd1"},
            csv_p,
            out,
        )
        tampered = json.loads((out / "figure_manifest.json").read_text(encoding="utf-8"))
        tampered["error_bar_spec"]["n_by_group"] = {}
        atomic_write_json(out / "figure_manifest.json", tampered)
        rep = verify_ocean_figure(out / "figure_manifest.json")
        self.assertFalse(rep["passed"])
        self.assertFalse(rep["checks"]["error_bar_disclosure"]["passed"])

    def test_detect_tampered_bar_baseline(self) -> None:
        csv_p = _make_chl_csv(self.tmp / "zb.csv")
        out = self.tmp / "out_zb"
        craft_figure(
            {"chart_type": "bar", "x_col": "station", "y_col": "chl_a", "show_error_bars": True, "error_type": "CI95", "output_stem": "zb1"},
            csv_p,
            out,
        )
        tampered = json.loads((out / "figure_manifest.json").read_text(encoding="utf-8"))
        tampered["axis_bounds"]["panels"][0]["ylim"] = [0.25, 2.5]
        atomic_write_json(out / "figure_manifest.json", tampered)
        rep = verify_ocean_figure(out / "figure_manifest.json")
        self.assertFalse(rep["passed"])
        self.assertFalse(rep["checks"]["zero_baseline_bar"]["passed"])


if __name__ == "__main__":
    unittest.main()
