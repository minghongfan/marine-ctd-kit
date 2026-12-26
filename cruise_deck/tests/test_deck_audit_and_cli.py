import sys; sys.dont_write_bytecode = True

"""Unit tests for independent PPTX visual audit, bounded micro-shrink rollback, and CLI subcommands."""

import hashlib
import json
import shutil
import subprocess
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import make_temp_dir
from core.deck_audit import inspect_pptx_geometry, run_full_audit
from core.deck_layout import build_deck

try:
    from PIL import Image  # type: ignore

    HAS_PIL = True
except ImportError:
    Image = None
    HAS_PIL = False

try:
    from pptx import Presentation  # type: ignore
    from pptx.chart.data import CategoryChartData  # type: ignore
    from pptx.enum.chart import XL_CHART_TYPE, XL_TICK_LABEL_POSITION  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    CategoryChartData = None
    XL_CHART_TYPE = None
    XL_TICK_LABEL_POSITION = None
    Inches = None
    Pt = None
    HAS_PPTX = False


def _new_16_9_prs():
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[-1]
    for layout in prs.slide_layouts:
        if "blank" in (layout.name or "").lower():
            blank = layout
            break
    return prs, prs.slides.add_slide(blank)


class TestDeckAuditAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_audit_")
        self.work_dir = self.tmp / "work"
        self.out_dir = self.tmp / "output"
        self.work_dir.mkdir()
        self.out_dir.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def _run_cli(self, args: list) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SKILL_ROOT / "tools" / "build_cruise_deck.py")] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    def test_audit_clean_deck_has_zero_overlaps_clipping_and_overflow(self) -> None:
        spec_path = self.work_dir / "spec.json"
        spec_path.write_text(
            json.dumps(
                {
                    "deck_title": "Clean Hydrographic Deck",
                    "source_path": "clean.md",
                    "pages": [{"page": 1, "text": "Core oxygen was 14.2 umol/kg."}],
                    "slides": [
                        {"archetype": "cover", "title": "Clean Cruise Deck", "subtitle": "CTD Review"},
                        {
                            "archetype": "kpi_bar",
                            "title": "Key Metrics",
                            "kpis": [{"label": "Core O2", "value": "14.2 umol/kg", "detail": "Minimum", "page": 1}],
                        },
                        {"archetype": "closing", "title": "Summary", "bullets": ["Clean geometry verified."]},
                    ],
                }
            ),
            encoding="utf-8",
        )
        m = build_deck(spec_path, self.work_dir, self.out_dir)
        rep = run_full_audit(Path(m["deck_path"]), self.work_dir, enable_repair=True, enable_raster=False)
        self.assertEqual(rep["status"], "completed")
        self.assertEqual(rep["repair"]["action"], "none")
        self.assertEqual(rep["summary"]["overlap_count"], 0)
        self.assertEqual(rep["summary"]["clipping_count"], 0)
        self.assertEqual(rep["summary"]["overflow_count"], 0)

    def test_audit_detects_foreground_shape_overlap(self) -> None:
        deck = self.out_dir / "overlap.pptx"
        prs, sld = _new_16_9_prs()
        tb1 = sld.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(4.0), Inches(1.5))
        tb1.text_frame.text = "Box A"
        tb2 = sld.shapes.add_textbox(Inches(2.5), Inches(2.0), Inches(4.0), Inches(1.5))
        tb2.text_frame.text = "Box B"
        prs.save(str(deck))
        geom = inspect_pptx_geometry(deck)
        self.assertGreaterEqual(geom["summary"]["overlap_count"], 1)

    def test_audit_detects_edge_clipping_outside_canvas(self) -> None:
        deck = self.out_dir / "clip.pptx"
        prs, sld = _new_16_9_prs()
        tb = sld.shapes.add_textbox(Inches(11.0), Inches(2.0), Inches(3.2), Inches(1.0))
        tb.text_frame.text = "Clipped off right edge"
        prs.save(str(deck))
        geom = inspect_pptx_geometry(deck)
        self.assertEqual(geom["summary"]["clipping_count"], 1)

    def test_audit_detects_stretched_figure_aspect_distortion(self) -> None:
        img_path = self.tmp / "square.png"
        Image.new("RGB", (400, 400), (19, 111, 99)).save(str(img_path), format="PNG")
        deck = self.out_dir / "stretched.pptx"
        prs, sld = _new_16_9_prs()
        # Natural aspect is 1.0; placing at 4.0 x 1.5 yields aspect 2.67 (167% distortion > 5%).
        sld.shapes.add_picture(str(img_path), Inches(1.0), Inches(1.5), width=Inches(4.0), height=Inches(1.5))
        prs.save(str(deck))
        geom = inspect_pptx_geometry(deck)
        self.assertEqual(geom["summary"]["aspect_violation_count"], 1)

    def test_audit_detects_unsafe_negative_bar_next_to_axis(self) -> None:
        deck = self.out_dir / "unsafe_bar.pptx"
        prs, sld = _new_16_9_prs()
        cd = CategoryChartData()
        cd.categories = ["ST-01", "ST-02"]
        cd.add_series("O2 Anomaly", [-25.0, 10.0])
        cs = sld.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(7), Inches(4.5), cd)
        cs.chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.NEXT_TO_AXIS
        prs.save(str(deck))
        geom = inspect_pptx_geometry(deck)
        self.assertEqual(geom["summary"]["chart_issue_count"], 1)

    def test_audit_detects_case_id_leak_as_hard_failure(self) -> None:
        deck = self.out_dir / "leak.pptx"
        prs, sld = _new_16_9_prs()
        tb = sld.shapes.add_textbox(Inches(1.0), Inches(1.0), Inches(5.0), Inches(1.0))
        tb.text_frame.text = "Cruise Benchmark CASE-LEAK-88"
        prs.save(str(deck))
        rep = run_full_audit(deck, self.work_dir, case_id="CASE-LEAK-88", enable_repair=False, enable_raster=False)
        self.assertEqual(rep["status"], "failed")
        self.assertEqual(rep["summary"]["hard_failure_count"], 1)

    def test_bounded_micro_shrink_repairs_mild_overflow_within_floor(self) -> None:
        deck = self.out_dir / "mild.pptx"
        prs, sld = _new_16_9_prs()
        tb = sld.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(5.0), Inches(1.30))
        tb.text_frame.word_wrap = True
        r = tb.text_frame.paragraphs[0].add_run()
        r.text = (
            "Deep-sea benthic lander chambers recorded steady sediment oxygen uptake across "
            "four deployments at 2400 m depth matching porewater dissolved inorganic carbon gradients."
        )
        r.font.size = Pt(16.0)
        prs.save(str(deck))

        rep = run_full_audit(
            deck, self.work_dir, enable_repair=True, enable_raster=False, min_font_pt=10.5, max_shrink_steps=4
        )
        self.assertEqual(rep["repair"]["action"], "applied")
        self.assertEqual(rep["summary"]["overflow_count"], 0)
        # Verify resulting font stayed strictly >= readability floor.
        prs_after = Presentation(str(deck))
        final_pt = prs_after.slides[0].shapes[0].text_frame.paragraphs[0].runs[0].font.size.pt
        self.assertGreaterEqual(final_pt, 10.5)

    def test_bounded_micro_shrink_rolls_back_byte_for_byte_on_readability_floor(self) -> None:
        deck = self.out_dir / "floor_rollback.pptx"
        prs, sld = _new_16_9_prs()
        tb = sld.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(3.2), Inches(0.65))
        tb.text_frame.word_wrap = True
        r = tb.text_frame.paragraphs[0].add_run()
        r.text = (
            "Dense hydrographic telemetry paragraph with many station readings, nutrient ratios, "
            "alkalinity titrations, and deep-water anomalies that cannot fit into 0.65 inches."
        )
        r.font.size = Pt(11.0)
        prs.save(str(deck))
        sha_before = hashlib.sha256(deck.read_bytes()).hexdigest()

        rep = run_full_audit(
            deck, self.work_dir, enable_repair=True, enable_raster=False, min_font_pt=10.5, max_shrink_steps=4
        )
        sha_after = hashlib.sha256(deck.read_bytes()).hexdigest()
        self.assertEqual(rep["repair"]["action"], "rolled_back")
        self.assertEqual(sha_before, sha_after)
        self.assertTrue(any(w["code"] == "micro_shrink_rolled_back" for w in rep["warnings"]))

    def test_bounded_micro_shrink_rolls_back_byte_for_byte_on_non_improving_overlap(self) -> None:
        deck = self.out_dir / "overlap_rollback.pptx"
        prs, sld = _new_16_9_prs()
        tb1 = sld.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(4.0), Inches(1.2))
        r1 = tb1.text_frame.paragraphs[0].add_run()
        r1.text = "Colliding hydrographic panel A"
        r1.font.size = Pt(15.0)
        tb2 = sld.shapes.add_textbox(Inches(2.5), Inches(1.8), Inches(4.0), Inches(1.2))
        r2 = tb2.text_frame.paragraphs[0].add_run()
        r2.text = "Colliding hydrographic panel B"
        r2.font.size = Pt(15.0)
        prs.save(str(deck))
        sha_before = hashlib.sha256(deck.read_bytes()).hexdigest()

        rep = run_full_audit(deck, self.work_dir, enable_repair=True, enable_raster=False)
        sha_after = hashlib.sha256(deck.read_bytes()).hexdigest()
        self.assertEqual(rep["repair"]["action"], "rolled_back")
        self.assertEqual(sha_before, sha_after)

    def test_raster_audit_degrades_softly_when_soffice_unavailable(self) -> None:
        deck = self.out_dir / "soft.pptx"
        prs, sld = _new_16_9_prs()
        tb = sld.shapes.add_textbox(Inches(1.0), Inches(1.0), Inches(6.0), Inches(1.0))
        tb.text_frame.text = "Soft raster test"
        prs.save(str(deck))

        rep = run_full_audit(
            deck, self.work_dir, enable_repair=False, enable_raster=True, soffice_override=""
        )
        self.assertEqual(rep["status"], "completed")
        self.assertFalse(rep["raster_audit"]["available"])
        self.assertTrue(any(w["code"] == "raster_audit_unavailable" for w in rep["warnings"]))

    def test_cli_help_runs_in_pure_stdlib_with_optional_deps_blocked(self) -> None:
        code = (
            "import sys, runpy; "
            "[sys.modules.__setitem__(m, None) for m in ('pptx','fitz','pymupdf','PIL','numpy','yaml','lxml')]; "
            "sys.argv = ['build_cruise_deck.py', '--help']; "
            "runpy.run_path(r'%s', run_name='__main__')"
            % str(SKILL_ROOT / "tools" / "build_cruise_deck.py")
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for sub in ("inspect", "build", "audit", "finalize"):
            self.assertIn(sub, proc.stdout)

    def test_cli_inspect_always_exits_0_and_emits_clean_json(self) -> None:
        empty_dir = self.tmp / "empty"
        empty_dir.mkdir()
        proc = self._run_cli(["inspect", "--input-dir", str(empty_dir), "--work-dir", str(self.work_dir)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "completed")
        self.assertEqual(data["phase"], "inspect")

    def test_cli_end_to_end_inspect_build_audit_finalize_pipeline(self) -> None:
        in_dir = self.tmp / "in_e2e"
        in_dir.mkdir()
        (in_dir / "cruise.md").write_text(
            "# Pacific Carbonate Chemistry Cruise\n\n"
            "Core O2 reached 14.2 umol/kg at 650 dbar and sediment flux averaged 6.8 mmol/m2/d.\n\n"
            "Table 1: Station Anomalies\n\n"
            "| Station | Depth (dbar) | O2 Anomaly (umol/kg) |\n"
            "| --- | --- | --- |\n"
            "| ST-01 | 250 | -42.5 |\n"
            "| ST-09 | 1500 | +22.0 |\n",
            encoding="utf-8",
        )
        p1 = self._run_cli(["inspect", "--input-dir", str(in_dir), "--work-dir", str(self.work_dir)])
        self.assertEqual(p1.returncode, 0, p1.stderr)
        ins = json.loads(p1.stdout)

        p2 = self._run_cli(
            [
                "build",
                "--spec",
                ins["starter_spec_path"],
                "--work-dir",
                str(self.work_dir),
                "--output-dir",
                str(self.out_dir),
                "--case-id",
                "CLI-E2E-01",
            ]
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        bld = json.loads(p2.stdout)

        p3 = self._run_cli(
            [
                "audit",
                "--deck",
                bld["deck_path"],
                "--work-dir",
                str(self.work_dir),
                "--case-id",
                "CLI-E2E-01",
                "--no-raster",
            ]
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)

        p4 = self._run_cli(
            [
                "finalize",
                "--work-dir",
                str(self.work_dir),
                "--output-dir",
                str(self.out_dir),
                "--case-id",
                "CLI-E2E-01",
            ]
        )
        self.assertEqual(p4.returncode, 0, p4.stderr)
        fin = json.loads(p4.stdout)
        self.assertEqual(fin["status"], "completed")
        self.assertTrue(fin["contract_valid"])

    def test_cli_finalize_exits_2_on_strict_contract_violation(self) -> None:
        res_yaml = self.tmp / "strict_resources.yaml"
        res_yaml.write_text(
            "case_id: STRICT-99\n"
            "output_contract:\n"
            "  mode: strict\n"
            "  allowed_files:\n"
            "    - exact_target.pptx\n"
            "    - result.json\n"
            "  required_files:\n"
            "    - exact_target.pptx\n",
            encoding="utf-8",
        )
        (self.out_dir / "wrong_name.pptx").write_bytes(b"PK")
        proc = self._run_cli(
            [
                "finalize",
                "--work-dir",
                str(self.work_dir),
                "--output-dir",
                str(self.out_dir),
                "--resources",
                str(res_yaml),
                "--case-id",
                "STRICT-99",
            ]
        )
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["contract_valid"])
        self.assertTrue(payload["output_contract_check"]["needs_agent_mapping"])


if __name__ == "__main__":
    unittest.main()
