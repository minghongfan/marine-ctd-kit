import sys; sys.dont_write_bytecode = True
"""Unit tests for core.color_audit (WCAG 2.1, CVD simulation, monochrome print)."""

import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.color_audit import (
    audit_palette,
    delta_e_lab,
    get_palette,
    get_series_styles,
    parse_color,
    relative_luminance,
    rgb_to_hex,
    simulate_cvd,
    wcag_contrast_ratio,
)


class TestColorAudit(unittest.TestCase):
    def test_parse_color_formats(self) -> None:
        self.assertEqual(parse_color("#0072B2"), (0, 114, 178))
        self.assertEqual(parse_color("#fff"), (255, 255, 255))
        self.assertEqual(parse_color("rgb(213, 94, 0)"), (213, 94, 0))
        self.assertEqual(parse_color("black"), (0, 0, 0))
        self.assertEqual(rgb_to_hex((0, 158, 115)), "#009E73")
        with self.assertRaises(ValueError):
            parse_color("not-a-color")

    def test_wcag_contrast_black_white(self) -> None:
        self.assertAlmostEqual(relative_luminance("#000000"), 0.0, places=6)
        self.assertAlmostEqual(relative_luminance("#FFFFFF"), 1.0, places=6)
        self.assertAlmostEqual(wcag_contrast_ratio("#000000", "#FFFFFF"), 21.0, places=3)
        self.assertAlmostEqual(wcag_contrast_ratio("#777777", "#777777"), 1.0, places=3)

    def test_okabe_ito_default_passes_all_audits(self) -> None:
        pal = get_palette("okabe_ito", n=4)
        report = audit_palette(pal, background="#FFFFFF", text_colors=("#1A1A1A",), redundant_encoding=True)
        self.assertTrue(report["passed"], msg=str(report["violations"]))
        self.assertGreaterEqual(report["min_text_contrast"], 4.5)
        self.assertGreaterEqual(report["min_graphic_contrast"], 3.0)
        self.assertGreaterEqual(report["min_cvd_delta_e"], 14.0)

    def test_okabe_ito_top3_passes_even_without_redundant_encoding(self) -> None:
        pal = get_palette("okabe_ito", n=3)
        report = audit_palette(pal, background="#FFFFFF", redundant_encoding=False)
        self.assertTrue(report["passed"], msg=str(report["violations"]))
        self.assertGreaterEqual(report["min_monochrome_delta_l"], 5.0)

    def test_unsafe_pure_red_green_rejected(self) -> None:
        report = audit_palette(["#FF0000", "#00FF00"], background="#FFFFFF", redundant_encoding=True)
        self.assertFalse(report["passed"])
        joined = " ".join(report["violations"]).lower()
        self.assertIn("red-green", joined)

    def test_classic_red_green_deuteranopia_collision_rejected(self) -> None:
        report = audit_palette(["#D62728", "#2CA02C"], background="#FFFFFF", redundant_encoding=True)
        self.assertFalse(report["passed"])
        joined = " ".join(report["violations"]).lower()
        self.assertIn("deuteranopia", joined)

    def test_low_text_contrast_rejected(self) -> None:
        report = audit_palette(["#0072B2"], background="#FFFFFF", text_colors=("#AAAAAA",), redundant_encoding=True)
        self.assertFalse(report["passed"])
        self.assertTrue(any("Text color" in v for v in report["violations"]))

    def test_low_graphic_contrast_rejected(self) -> None:
        report = audit_palette(["#F0E442", "#0072B2"], background="#FFFFFF", redundant_encoding=True)
        self.assertFalse(report["passed"])
        self.assertTrue(any("Series color #F0E442" in v for v in report["violations"]))

    def test_monochrome_collision_requires_redundant_encoding(self) -> None:
        # #D55E00 (L*=54.2) and #009E73 (L*=57.7) have Delta-L* = 3.5 < 5.0
        rep_no_red = audit_palette(["#D55E00", "#009E73"], background="#FFFFFF", redundant_encoding=False)
        self.assertFalse(rep_no_red["passed"])
        self.assertTrue(any("Monochrome" in v for v in rep_no_red["violations"]))

        rep_with_red = audit_palette(["#D55E00", "#009E73"], background="#FFFFFF", redundant_encoding=True)
        self.assertTrue(rep_with_red["passed"], msg=str(rep_with_red["violations"]))
        self.assertTrue(len(rep_with_red["warnings"]) >= 1)

    def test_duplicate_series_color_rejected(self) -> None:
        report = audit_palette(["#0072B2", "#0072B2"], background="#FFFFFF", redundant_encoding=True)
        self.assertFalse(report["passed"])
        self.assertTrue(any("Duplicate" in v for v in report["violations"]))

    def test_builtin_palettes_and_series_styles(self) -> None:
        for name in ("okabe_ito", "viridis", "cividis", "diverging_ocean"):
            pal = get_palette(name, n=3)
            self.assertEqual(len(pal), 3)
        styles = get_series_styles(4, palette_name="okabe_ito")
        self.assertEqual(len(styles), 4)
        self.assertEqual(len(set(s["marker"] for s in styles)), 4)
        self.assertEqual(len(set(s["hatch"] for s in styles)), 4)
        with self.assertRaises(ValueError):
            get_palette("nonexistent_palette")

    def test_cvd_simulation_valid_and_invalid_modes(self) -> None:
        for mode in ("protanopia", "deuteranopia", "tritanopia"):
            sim = simulate_cvd("#0072B2", mode)
            self.assertEqual(len(sim), 3)
        self.assertGreater(delta_e_lab(simulate_cvd("#0072B2", "deuteranopia"), simulate_cvd("#D55E00", "deuteranopia")), 50.0)
        with self.assertRaises(ValueError):
            simulate_cvd("#0072B2", "unknown_cvd")


if __name__ == "__main__":
    unittest.main()
