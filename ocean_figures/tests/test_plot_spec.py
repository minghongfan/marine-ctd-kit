import sys; sys.dont_write_bytecode = True
"""Unit tests for core.plot_spec (stats, label collision solver, archetypes, guards)."""

import json
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_utils import atomic_write_text, cleanup_temp_dir, make_temp_dir
from core.plot_spec import (
    HAS_MATPLOTLIB,
    SpecValidationError,
    compute_group_stat,
    compute_ols_regression,
    craft_figure,
    resolve_label_collisions,
    t_critical_95,
)


def _write_bar_csv(path: Path) -> Path:
    lines = ["station,season,chlorophyll_a_mg_m3"]
    rows = [
        ("St1", "Summer", [0.50, 0.54, 0.48, 0.52, 0.51, 0.49]),
        ("St1", "Winter", [0.80, 0.85, 0.78, 0.82, 0.81, 0.79]),
        ("St2", "Summer", [1.20, 1.26, 1.18, 1.22, 1.24, 1.19]),
        ("St2", "Winter", [1.65, 1.72, 1.60, 1.68, 1.64, 1.67]),
    ]
    for st, sn, vals in rows:
        for v in vals:
            lines.append("{},{},{:.3f}".format(st, sn, v))
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


def _write_ocean_multi_csv(path: Path) -> Path:
    lines = ["depth_m,basin,oxygen_umol_kg,omega_arag"]
    depths = [20, 100, 300, 800, 1500]
    pac_o2 = [210.0, 175.0, 110.0, 58.0, 95.0]
    so_o2 = [310.0, 275.0, 220.0, 195.0, 215.0]
    pac_om = [3.6, 2.8, 1.6, 0.9, 0.7]
    so_om = [2.4, 1.9, 1.4, 1.0, 0.8]
    for i, d in enumerate(depths):
        for delta in (-2.0, 0.0, 2.0):
            lines.append("{},Pacific,{:.2f},{:.3f}".format(d, pac_o2[i] + delta, pac_om[i] + delta * 0.02))
            lines.append("{},Southern,{:.2f},{:.3f}".format(d, so_o2[i] + delta, so_om[i] + delta * 0.02))
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


class TestPlotSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("ocean_test_spec_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def test_t_critical_and_group_stats(self) -> None:
        self.assertAlmostEqual(t_critical_95(10), 2.2281, places=4)
        self.assertAlmostEqual(t_critical_95(200), 1.972, places=2)
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]
        st_sd = compute_group_stat(vals, "SD")
        self.assertEqual(st_sd["n"], 5)
        self.assertAlmostEqual(st_sd["mean"], 3.0, places=5)
        self.assertAlmostEqual(st_sd["err_hi"], st_sd["sd"], places=5)

        st_sem = compute_group_stat(vals, "SEM")
        self.assertAlmostEqual(st_sem["err_hi"], st_sem["sem"], places=5)

        st_ci = compute_group_stat(vals, "CI95")
        self.assertAlmostEqual(st_ci["err_hi"], st_ci["ci95"], places=5)

        st_iqr = compute_group_stat(vals, "IQR")
        self.assertAlmostEqual(st_iqr["center"], 3.0, places=5)
        self.assertAlmostEqual(st_iqr["err_lo"], 1.0, places=5)
        self.assertAlmostEqual(st_iqr["err_hi"], 1.0, places=5)

    def test_ols_regression_exact(self) -> None:
        xs = [0.0, 1.0, 2.0, 3.0, 4.0]
        ys = [2.0, 4.0, 6.0, 8.0, 10.0]
        reg = compute_ols_regression(xs, ys)
        self.assertIsNotNone(reg)
        self.assertAlmostEqual(reg["slope"], 2.0, places=5)
        self.assertAlmostEqual(reg["intercept"], 2.0, places=5)
        self.assertAlmostEqual(reg["r2"], 1.0, places=5)

    def test_resolve_label_collisions_non_overlapping_and_clamped(self) -> None:
        cands = [
            {"text": "Pacific_St1", "x": 100.0, "y": 100.0, "width": 60.0, "height": 12.0, "ha": "center"},
            {"text": "Southern_St2", "x": 100.0, "y": 100.0, "width": 60.0, "height": 12.0, "ha": "center"},
            {"text": "Edge_Label", "x": 2.0, "y": 2.0, "width": 50.0, "height": 12.0, "ha": "center"},
        ]
        placed = resolve_label_collisions(cands, canvas_bounds=(0.0, 0.0, 300.0, 200.0), padding=2.0)
        self.assertEqual(len(placed), 3)
        for p in placed:
            b = p["bbox"]
            self.assertGreaterEqual(b[0], -0.01)
            self.assertGreaterEqual(b[1], -0.01)
            self.assertLessEqual(b[2], 300.01)
            self.assertLessEqual(b[3], 200.01)
        # First two must no longer overlap
        b0, b1 = placed[0]["bbox"], placed[1]["bbox"]
        overlaps = not (b0[2] <= b1[0] or b1[2] <= b0[0] or b0[3] <= b1[1] or b1[3] <= b0[1])
        self.assertFalse(overlaps)

    def test_refuse_truncated_bar_baseline_positive_and_negative(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "b.csv")
        base_spec = {
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chlorophyll_a_mg_m3",
            "show_error_bars": True,
            "error_type": "CI95",
        }
        spec_pos = dict(base_spec, ylim=[0.4, 2.0])
        with self.assertRaises(SpecValidationError):
            craft_figure(spec_pos, csv_p, self.tmp / "out1")

        spec_neg = dict(base_spec, ylim=[-2.0, -0.2])
        with self.assertRaises(SpecValidationError):
            craft_figure(spec_neg, csv_p, self.tmp / "out2")

    def test_refuse_ambiguous_error_bar_definition(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "eb.csv")
        for bad_et in (None, "", "error", "unknown", "STDDEV"):
            spec = {
                "chart_type": "bar",
                "x_col": "station",
                "y_col": "chlorophyll_a_mg_m3",
                "show_error_bars": True,
                "error_type": bad_et,
            }
            with self.assertRaises(SpecValidationError):
                craft_figure(spec, csv_p, self.tmp / "out_eb")

    def test_refuse_low_dpi(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "dpi.csv")
        spec = {
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chlorophyll_a_mg_m3",
            "show_error_bars": True,
            "error_type": "SD",
            "dpi": 150,
        }
        with self.assertRaises(SpecValidationError):
            craft_figure(spec, csv_p, self.tmp / "out_dpi")

    def test_craft_bar_emits_all_formats_and_reproduce_script(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "bar.csv")
        out = self.tmp / "out_bar"
        spec = {
            "title": "Chlorophyll-a by Station and Season",
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chlorophyll_a_mg_m3",
            "group_col": "season",
            "show_error_bars": True,
            "error_type": "CI95",
            "palette": "okabe_ito",
            "output_stem": "chl_bar",
            "secondary_caption": "Secondary archival description of chlorophyll-a station bars.",
            "secondary_language": "Archival-Summary",
        }
        man = craft_figure(spec, csv_p, out)
        self.assertTrue((out / man["formats"]["svg"]).exists())
        if HAS_MATPLOTLIB:
            self.assertTrue((out / man["formats"]["pdf"]).exists())
            self.assertTrue((out / man["formats"]["png"]).exists())
        self.assertTrue((out / man["caption_file"]).exists())
        self.assertTrue((out / "reproduce.py").exists())
        cap_txt = (out / man["caption_file"]).read_text(encoding="utf-8")
        self.assertIn(man["data_hash"], cap_txt)
        self.assertIn("Secondary archival description", cap_txt)
        repro_first_line = (out / "reproduce.py").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(repro_first_line, "import sys; sys.dont_write_bytecode = True")

    def test_craft_profile_inverted_depth_axis(self) -> None:
        csv_p = _write_ocean_multi_csv(self.tmp / "prof.csv")
        out = self.tmp / "out_prof"
        spec = {
            "title": "CTD Vertical Dissolved Oxygen Profile",
            "chart_type": "profile",
            "x_col": "oxygen_umol_kg",
            "y_col": "depth_m",
            "group_col": "basin",
            "invert_y": True,
            "show_error_bars": True,
            "error_type": "CI95",
            "output_stem": "ctd_o2",
        }
        man = craft_figure(spec, csv_p, out)
        self.assertTrue(man["axis_bounds"]["panels"][0]["invert_y"])
        self.assertTrue((out / "ctd_o2.svg").exists())

    def test_craft_line_transect(self) -> None:
        csv_p = _write_ocean_multi_csv(self.tmp / "line.csv")
        out = self.tmp / "out_line"
        spec = {
            "title": "Aragonite Saturation vs Depth Transect",
            "chart_type": "line",
            "x_col": "depth_m",
            "y_col": "omega_arag",
            "group_col": "basin",
            "show_error_bars": True,
            "error_type": "SEM",
            "output_stem": "omega_line",
        }
        man = craft_figure(spec, csv_p, out)
        self.assertEqual(man["error_bar_spec"]["error_type"], "SEM")
        self.assertTrue((out / "omega_line.svg").exists())

    def test_craft_scatter_with_trendline(self) -> None:
        csv_p = _write_ocean_multi_csv(self.tmp / "scat.csv")
        out = self.tmp / "out_scat"
        spec = {
            "title": "Aragonite Saturation State vs Depth",
            "chart_type": "scatter",
            "x_col": "depth_m",
            "y_col": "omega_arag",
            "group_col": "basin",
            "show_trendline": True,
            "output_stem": "omega_scatter",
        }
        man = craft_figure(spec, csv_p, out)
        regs = man["panels"][0]["summary"]["regressions"]
        self.assertIn("Pacific", regs)
        self.assertLess(regs["Pacific"]["slope"], 0.0)

    def test_craft_box_violin_and_strip(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "box.csv")
        for ctype in ("box_violin", "strip"):
            out = self.tmp / ("out_" + ctype)
            spec = {
                "title": "Replicate Bottle Chlorophyll-a Distribution",
                "chart_type": ctype,
                "x_col": "station",
                "y_col": "chlorophyll_a_mg_m3",
                "group_col": "season",
                "show_error_bars": True,
                "error_type": "IQR",
                "output_stem": "dist_" + ctype,
            }
            man = craft_figure(spec, csv_p, out)
            self.assertEqual(man["chart_type"], ctype)
            self.assertTrue((out / ("dist_" + ctype + ".svg")).exists())

    def test_craft_multi_panel_ab(self) -> None:
        csv_p = _write_ocean_multi_csv(self.tmp / "mp.csv")
        out = self.tmp / "out_mp"
        spec = {
            "title": "Pacific and Southern Ocean Hydrography Overview",
            "chart_type": "multi_panel",
            "palette": "okabe_ito",
            "output_stem": "ocean_multipanel",
            "panels": [
                {
                    "panel_tag": "a",
                    "title": "Dissolved Oxygen Profile",
                    "chart_type": "profile",
                    "x_col": "oxygen_umol_kg",
                    "y_col": "depth_m",
                    "group_col": "basin",
                    "invert_y": True,
                    "show_error_bars": True,
                    "error_type": "CI95",
                    "xlabel": "O2 (umol kg-1)",
                    "ylabel": "Depth (m)",
                },
                {
                    "panel_tag": "b",
                    "title": "Aragonite Saturation vs Depth",
                    "chart_type": "scatter",
                    "x_col": "depth_m",
                    "y_col": "omega_arag",
                    "group_col": "basin",
                    "show_trendline": True,
                    "xlabel": "Depth (m)",
                    "ylabel": "Omega Arag",
                },
            ],
        }
        man = craft_figure(spec, csv_p, out)
        self.assertEqual(len(man["panels"]), 2)
        self.assertTrue((out / "ocean_multipanel.svg").exists())

    def test_stdlib_svg_fallback_discloses_soft_warning(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "fb.csv")
        out = self.tmp / "out_fb"
        spec = {
            "title": "Stdlib Fallback Surface Chlorophyll-a",
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chlorophyll_a_mg_m3",
            "show_error_bars": True,
            "error_type": "CI95",
            "output_stem": "fb_bar",
        }
        man = craft_figure(spec, csv_p, out, force_stdlib_fallback=True)
        self.assertTrue(man["matplotlib_fallback"])
        self.assertEqual(man["renderer"], "stdlib_svg_fallback")
        self.assertIn("svg", man["formats"])
        self.assertNotIn("pdf", man["formats"])
        self.assertTrue(any("matplotlib unavailable" in w for w in man["warnings"]))

    def test_refuse_missing_column_in_dataset(self) -> None:
        csv_p = _write_bar_csv(self.tmp / "miss.csv")
        spec = {
            "chart_type": "bar",
            "x_col": "nonexistent_col",
            "y_col": "chlorophyll_a_mg_m3",
        }
        with self.assertRaises(SpecValidationError):
            craft_figure(spec, csv_p, self.tmp / "out_miss")


if __name__ == "__main__":
    unittest.main()
