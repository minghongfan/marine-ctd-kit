import sys; sys.dont_write_bytecode = True

"""Unit tests for native 16:9 PPTX layout builder, charts, 3-line tables, pacing, and evidence_map."""

import io
import json
import shutil
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import make_temp_dir
from core.deck_audit import inspect_pptx_geometry
from core.deck_layout import (
    SLIDE_HEIGHT_IN,
    SLIDE_WIDTH_IN,
    build_deck,
    compute_aspect_fit,
    resolve_palette,
    sanitize_no_case_id,
)

try:
    from PIL import Image, ImageDraw  # type: ignore

    HAS_PIL = True
except ImportError:
    Image = None
    ImageDraw = None
    HAS_PIL = False

try:
    from pptx import Presentation  # type: ignore
    from pptx.util import Inches  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    Inches = None
    HAS_PPTX = False


def _save_png(path: Path, w: int, h: int) -> Path:
    img = Image.new("RGB", (w, h), (236, 244, 249))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, w - 10, h - 10], outline=(11, 37, 69), width=4)
    img.save(str(path), format="PNG", dpi=(300, 300))
    return path


class TestDeckLayout(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_layout_")
        self.work_dir = self.tmp / "work"
        self.out_dir = self.tmp / "output"
        self.work_dir.mkdir()
        self.out_dir.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def _write_spec(self, spec: dict, name: str = "spec.json") -> Path:
        p = self.work_dir / name
        p.write_text(json.dumps(spec, indent=2), encoding="utf-8")
        return p

    def test_resolve_palette_preserves_contrast_guards(self) -> None:
        # Attempting to inject pure white into navy/ink must be blocked by luminance contrast guard.
        pal = resolve_palette({"dk1": "#FFFFFF", "dk2": "#FAFAFA", "lt2": "#111111", "accent1": "#1D4E89"})
        self.assertEqual(pal["navy"], "#0B2545")
        self.assertEqual(pal["ink"], "#102A43")
        self.assertEqual(pal["surface"], "#F4F7FA")
        self.assertEqual(pal["blue"], "#1D4E89")

    def test_compute_aspect_fit_landscape_portrait_and_panoramic_within_5_percent(self) -> None:
        for w, h in ((1600, 900), (600, 1200), (2400, 400), (800, 800)):
            fit = compute_aspect_fit(w, h, 0.65, 1.38, 7.05, 4.75)
            self.assertLessEqual(fit["distortion"], 0.05)
            self.assertGreaterEqual(fit["x"], 0.65 - 1e-3)
            self.assertGreaterEqual(fit["y"], 1.38 - 1e-3)
            self.assertLessEqual(fit["x"] + fit["w"], 0.65 + 7.05 + 1e-3)
            self.assertLessEqual(fit["y"] + fit["h"], 1.38 + 4.75 + 1e-3)

    def test_sanitize_no_case_id_strips_case_insensitive_tokens(self) -> None:
        cleaned = sanitize_no_case_id("Cruise Report | case-omz-55 | RV Horizon", "CASE-OMZ-55")
        self.assertNotIn("case-omz-55", cleaned.lower())
        self.assertIn("Cruise Report", cleaned)
        self.assertIn("RV Horizon", cleaned)

    def test_build_deck_creates_native_16_9_canvas(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "Pacific CTD Transect",
                "source_path": "ctd.md",
                "pages": [{"page": 1, "text": "Mean salinity was 34.48 PSU."}],
                "slides": [
                    {"archetype": "cover", "title": "Pacific CTD Transect", "subtitle": "Hydrography"}
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        prs = Presentation(manifest["deck_path"])
        self.assertAlmostEqual(prs.slide_width.inches, SLIDE_WIDTH_IN, places=2)
        self.assertAlmostEqual(prs.slide_height.inches, SLIDE_HEIGHT_IN, places=2)

    def test_build_deck_cover_and_closing_never_leak_case_id(self) -> None:
        cid = "INTERNAL-CASE-771"
        spec_path = self._write_spec(
            {
                "deck_title": "Benthic Carbon Export",
                "source_path": "benthic.md",
                "pages": [{"page": 1, "text": "Flux was 6.8 mmol/m2/d."}],
                "slides": [
                    {
                        "archetype": "cover",
                        "title": "Benthic Fluxes (%s)" % cid,
                        "subtitle": "Ref %s" % cid,
                        "metadata": "ID: %s | RV Horizon" % cid,
                        "speaker_notes": "Opening notes %s" % cid,
                    },
                    {
                        "archetype": "closing",
                        "title": "Summary %s" % cid,
                        "bullets": ["Findings verified without %s." % cid],
                        "footer": "End %s" % cid,
                        "speaker_notes": "Closing %s" % cid,
                    },
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir, case_id=cid)
        geom = inspect_pptx_geometry(Path(manifest["deck_path"]), case_id=cid)
        self.assertEqual(geom["hard_failures"], [])

    def test_build_deck_kpi_bar_multi_card_and_process_archetypes(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "OMZ Synthesis",
                "source_path": "omz.md",
                "pages": [
                    {
                        "page": 1,
                        "text": "Core O2 was 14.2 umol/kg at 650 dbar and salinity averaged 34.48 PSU.",
                    }
                ],
                "slides": [
                    {
                        "archetype": "kpi_bar",
                        "title": "Headline Measurements",
                        "kpis": [
                            {"label": "Core O2", "value": "14.2 umol/kg", "detail": "Minimum at 650 dbar", "page": 1},
                            {"label": "Salinity", "value": "34.48 PSU", "detail": "Intermediate water", "page": 1},
                        ],
                        "takeaways": ["Strong vertical oxygen gradient across 650 dbar."],
                    },
                    {
                        "archetype": "multi_card",
                        "title": "Water Mass Structure",
                        "cards": [
                            {"heading": "Surface Layer", "bullets": ["Warm oligotrophic inflow."]},
                            {"heading": "OMZ Core", "bullets": ["Minimum dissolved O2 of 14.2 umol/kg."]},
                            {"heading": "Abyssal Layer", "bullets": ["Ventilated North Pacific Deep Water."]},
                        ],
                    },
                    {
                        "archetype": "process",
                        "title": "Cruise Sampling Workflow",
                        "steps": [
                            {"step": "01", "title": "CTD Cast", "detail": "Full-depth sensors."},
                            {"step": "02", "title": "Winkler O2", "detail": "Shipboard titration."},
                            {"step": "03", "title": "Lander", "detail": "Benthic flux chambers."},
                        ],
                        "footer_note": "Calibrated against GO-SHIP standards.",
                    },
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        self.assertEqual(manifest["slide_count"], 3)
        geom = inspect_pptx_geometry(Path(manifest["deck_path"]))
        self.assertEqual(geom["summary"]["overlap_count"], 0)
        self.assertEqual(geom["summary"]["clipping_count"], 0)

    def test_build_deck_figure_split_preserves_aspect_ratio(self) -> None:
        portrait_png = _save_png(self.work_dir / "tall_ctd.png", 500, 1100)
        wide_png = _save_png(self.work_dir / "wide_section.png", 1800, 500)
        spec_path = self._write_spec(
            {
                "deck_title": "Figure Aspect Verification",
                "source_path": "fig.md",
                "pages": [{"page": 1, "text": "Core O2 was 14.2 umol/kg."}],
                "slides": [
                    {
                        "archetype": "figure_split",
                        "title": "Tall CTD Profile",
                        "image_path": str(portrait_png),
                        "caption": "Figure 1: Portrait CTD cast",
                        "bullets": ["Preserves tall profile proportions."],
                    },
                    {
                        "archetype": "figure_split",
                        "title": "Wide Transect Section",
                        "image_path": str(wide_png),
                        "caption": "Figure 2: Wide transect",
                        "bullets": ["Preserves panoramic section proportions."],
                    },
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        self.assertEqual(len(manifest["figure_metrics"]), 2)
        for fm in manifest["figure_metrics"]:
            self.assertLessEqual(fm["distortion"], 0.05)
        geom = inspect_pptx_geometry(Path(manifest["deck_path"]))
        self.assertEqual(geom["summary"]["aspect_violation_count"], 0)

    def test_build_deck_academic_table_has_three_line_borders_only(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "Hydrographic Table",
                "source_path": "tbl.md",
                "pages": [{"page": 2, "text": "Station ST-01 depth 250 dbar O2 anomaly -42.5 umol/kg."}],
                "slides": [
                    {
                        "archetype": "academic_table",
                        "title": "Station Summary",
                        "caption": "Table 1: CTD Stations",
                        "headers": ["Station", "Depth (dbar)", "O2 Anomaly (umol/kg)"],
                        "rows": [["ST-01", "250", "-42.5"], ["ST-04", "650", "+12.4"]],
                        "source_page": 2,
                    }
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        geom = inspect_pptx_geometry(Path(manifest["deck_path"]))
        self.assertEqual(len(geom["table_checks"]), 1)
        chk = geom["table_checks"][0]
        self.assertTrue(chk["is_three_line_compliant"])
        self.assertTrue(chk["has_top_rule"])
        self.assertTrue(chk["has_header_rule"])
        self.assertTrue(chk["has_bottom_rule"])
        self.assertTrue(chk["vertical_borders_suppressed"])

    def test_build_deck_negative_bar_chart_pins_labels_low_and_colors_negatives(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "Negative Anomaly Chart",
                "source_path": "chart.md",
                "pages": [{"page": 1, "text": "Anomalies: -42.5 umol/kg, -18.7 umol/kg, +28.1 umol/kg."}],
                "slides": [
                    {
                        "archetype": "chart",
                        "title": "Oxygen Anomaly Across Stations",
                        "chart": {
                            "chart_type": "COLUMN_CLUSTERED",
                            "categories": ["ST-01", "ST-04", "ST-12"],
                            "series": [{"name": "O2 Anomaly (umol/kg)", "values": [-42.5, -18.7, 28.1]}],
                            "value_axis_title": "umol/kg",
                        },
                        "takeaways": ["Shelf shows -42.5 umol/kg depletion."],
                        "source_page": 1,
                    }
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        prs = Presentation(manifest["deck_path"])
        chart_shapes = [s for s in prs.slides[0].shapes if s.has_chart]
        self.assertEqual(len(chart_shapes), 1)
        xml_str = ET.tostring(chart_shapes[0].chart._chartSpace, encoding="unicode")
        self.assertIn('val="low"', xml_str)
        # Coral (#C84B31) used for negative points and Teal (#136F63) for positive point.
        self.assertIn("C84B31", xml_str)
        self.assertIn("136F63", xml_str)

    def test_build_deck_speaker_notes_and_pacing_budget(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "Pacing Check",
                "source_path": "pace.md",
                "pages": [{"page": 1, "text": "Mean salinity 34.48 PSU."}],
                "slides": [
                    {
                        "archetype": "cover",
                        "title": "Cruise Intro",
                        "target_seconds": 45,
                        "speaker_notes": "Welcome colleagues to the Pacific hydrography review.",
                    },
                    {
                        "archetype": "closing",
                        "title": "Wrap Up",
                        "bullets": ["Open CTD dataset published."],
                        "target_seconds": 75,
                        "speaker_notes": "Invite questions on carbonate saturation horizons.",
                    },
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        ps = manifest["pacing_summary"]
        self.assertEqual(ps["total_target_seconds"], 120)
        self.assertAlmostEqual(ps["total_target_minutes"], 2.0, places=2)
        self.assertTrue(ps["all_within_budget"])

        prs = Presentation(manifest["deck_path"])
        notes_s1 = prs.slides[0].notes_slide.notes_text_frame.text
        self.assertIn("Pacing Budget: 45s", notes_s1)
        self.assertIn("Pacific hydrography review", notes_s1)

    def test_build_deck_evidence_map_links_numbers_units_and_quotes(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "Evidence Map Verification",
                "source_path": "ev.md",
                "pages": [
                    {
                        "page": 3,
                        "text": (
                            "Benthic chambers measured sediment uptake of 6.8 mmol/m2/d "
                            "and bottom dissolved oxygen of 14.2 umol/kg."
                        ),
                    }
                ],
                "slides": [
                    {
                        "archetype": "kpi_bar",
                        "title": "Measured Biogeochemical Rates",
                        "kpis": [
                            {
                                "label": "Sediment Uptake",
                                "value": "6.8 mmol/m2/d",
                                "detail": "Autonomous seafloor chamber rate",
                                "page": 3,
                            },
                            {
                                "label": "Bottom Oxygen",
                                "value": "14.2 umol/kg",
                                "detail": "Minimum benthic boundary value",
                                "page": 3,
                            },
                        ],
                        "source_page": 3,
                    }
                ],
            }
        )
        manifest = build_deck(spec_path, self.work_dir, self.out_dir)
        ev = json.loads(Path(manifest["evidence_map_path"]).read_text(encoding="utf-8"))
        self.assertEqual(ev["coverage_ratio"], 1.0)
        self.assertGreaterEqual(ev["grounded_claims"], 2)
        numbers = {e["number"] for e in ev["entries"]}
        self.assertIn(6.8, numbers)
        self.assertIn(14.2, numbers)
        for e in ev["entries"]:
            self.assertEqual(e["source_page"], 3)
            self.assertTrue(len(e["quote"]) > 10)

    def test_build_deck_supports_template_and_custom_evidence_map_in_work_dir(self) -> None:
        tpl_path = self.tmp / "custom_tpl.pptx"
        tpl = Presentation()
        tpl.slide_width = Inches(13.333)
        tpl.slide_height = Inches(7.5)
        tpl.slides.add_slide(tpl.slide_layouts[-1])  # Pre-existing sample slide should be cleared.
        tpl.save(str(tpl_path))

        spec_path = self._write_spec(
            {
                "deck_title": "Template Deck",
                "source_path": "tpl.md",
                "pages": [{"page": 1, "text": "Salinity 34.5 PSU."}],
                "slides": [{"archetype": "cover", "title": "Template Cruise Deck"}],
            }
        )
        manifest = build_deck(
            spec_path=spec_path,
            work_dir=self.work_dir,
            output_dir=self.out_dir,
            deck_filename="mapped_slides.pptx",
            evidence_map_override=self.work_dir / "evidence_map.json",
            template_path=tpl_path,
        )
        self.assertTrue((self.out_dir / "mapped_slides.pptx").exists())
        self.assertTrue((self.work_dir / "evidence_map.json").exists())
        self.assertFalse((self.out_dir / "evidence_map.json").exists())
        prs = Presentation(manifest["deck_path"])
        self.assertEqual(len(prs.slides), 1)

    def test_build_deck_idempotent_reruns_leave_zero_tmp_files(self) -> None:
        spec_path = self._write_spec(
            {
                "deck_title": "Idempotent Deck",
                "source_path": "idem.md",
                "pages": [{"page": 1, "text": "Salinity 34.5 PSU."}],
                "slides": [{"archetype": "cover", "title": "Idempotent Cruise Run"}],
            }
        )
        m1 = build_deck(spec_path, self.work_dir, self.out_dir)
        m2 = build_deck(spec_path, self.work_dir, self.out_dir)
        self.assertEqual(m1["slide_count"], m2["slide_count"])
        self.assertEqual(m1["pacing_summary"], m2["pacing_summary"])
        self.assertEqual(list(self.out_dir.glob(".tmp_*")), [])
        self.assertEqual(list(self.work_dir.glob(".tmp_*")), [])


if __name__ == "__main__":
    unittest.main()
