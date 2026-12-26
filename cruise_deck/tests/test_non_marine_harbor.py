import sys; sys.dont_write_bytecode = True

"""Non-marine Harbor simulation tests: case.json, task.md exclusion, template SHA-256, CJK <a:ea>, previews, finalize."""

import hashlib
import io
import json
import re
import shutil
import subprocess
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import finalize_delivery, make_temp_dir
from core.deck_audit import estimate_shape_text_overflow, inspect_pptx_geometry, run_full_audit
from core.paper_ingest import run_inspect

try:
    from pptx import Presentation  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    HAS_PPTX = True
except ImportError:
    Presentation = None
    Inches = None
    Pt = None
    HAS_PPTX = False

try:
    import pymupdf as fitz  # type: ignore
except ImportError:
    import importlib

    try:
        fitz = importlib.import_module("fitz")
    except ImportError:
        fitz = None
HAS_FITZ = fitz is not None


FORBIDDEN_MARINE_TERMS = (
    "CTD",
    "Winkler",
    "Benthic",
    "GO-SHIP",
    "GEOTRACES",
    "Marine",
    "Biogeochemistry",
    "deoxygenation",
    "Kuroshio",
    "Ocean",
)

PRESERVED_XML_RE = re.compile(r"^ppt/(?:slideMasters|slideLayouts|theme)/[^/]+\.xml$")


def _xml_hashes(pptx_path: Path) -> dict:
    hashes = {}
    with zipfile.ZipFile(str(pptx_path), "r") as zf:
        for name in sorted(zf.namelist()):
            if PRESERVED_XML_RE.match(name):
                hashes[name] = hashlib.sha256(zf.read(name)).hexdigest()
    return hashes


def _create_branded_template(template_path: Path) -> None:
    """Create a branded 16:9 PPTX template with custom theme palette, EA font, and sample slide."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    # Add a pre-existing template sample slide that build_deck must clear while keeping XML parts intact.
    prs.slides.add_slide(prs.slide_layouts[0])
    raw_buf = io.BytesIO()
    prs.save(raw_buf)

    # Patch ppt/theme/theme1.xml inside the zip with custom brand palette + East Asian typeface.
    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_buf.getvalue()), "r") as zin:
        with zipfile.ZipFile(out_buf, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "ppt/theme/theme1.xml":
                    txt = data.decode("utf-8")
                    # Inject distinctive brand colors and Microsoft YaHei East Asian typeface.
                    txt = re.sub(
                        r'(<a:accent1><a:srgbClr val=")[0-9A-Fa-f]{6}("/>)',
                        r"\g<1>4A235A\g<2>",
                        txt,
                    )
                    txt = re.sub(
                        r'(<a:accent2><a:srgbClr val=")[0-9A-Fa-f]{6}("/>)',
                        r"\g<1>1F618D\g<2>",
                        txt,
                    )
                    txt = re.sub(
                        r'(<a:ea typeface=")[^"]*("/>)',
                        r"\g<1>Microsoft YaHei\g<2>",
                        txt,
                    )
                    data = txt.encode("utf-8")
                zout.writestr(item, data, compress_type=item.compress_type)
    template_path.write_bytes(out_buf.getvalue())


def _extract_all_deck_text_and_notes(pptx_path: Path) -> str:
    prs = Presentation(str(pptx_path))
    chunks = []
    for slide in prs.slides:
        for sh in slide.shapes:
            if getattr(sh, "has_text_frame", False):
                chunks.append(sh.text_frame.text or "")
            if getattr(sh, "has_table", False):
                for row in sh.table.rows:
                    for cell in row.cells:
                        chunks.append(cell.text or "")
            if getattr(sh, "has_chart", False):
                chunks.append("".join(sh.chart._chartSpace.itertext()))
        if slide.has_notes_slide:
            chunks.append(slide.notes_slide.notes_text_frame.text or "")
    return "\n".join(chunks)


class TestNonMarineHarborSimulation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("test_harbor_battery_")
        self.in_dir = self.tmp / "input"
        self.work_dir = self.tmp / "work"
        self.out_dir = self.tmp / "output"
        for d in (self.in_dir, self.work_dir, self.out_dir):
            d.mkdir(parents=True, exist_ok=True)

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

    def test_non_marine_harbor_end_to_end_with_cjk_template_and_case_json(self) -> None:
        # 1. Plant /input/task.md decoy that MUST NEVER be parsed as the manuscript.
        (self.in_dir / "task.md").write_text(
            "# DECOY TASK PROMPT — DO NOT PARSE AS MANUSCRIPT\n\n"
            "Please build slides for the attached solid-state battery manuscript.\n",
            encoding="utf-8",
        )

        # 2. Plant non-marine manuscript (solid-state battery paper with CJK title & line).
        paper_path = self.in_dir / "solid_state_battery_2026.md"
        paper_path.write_text(
            "# 固态锂电池复合聚合物电解质界面优化研究 (Composite Polymer Electrolytes for Solid-State Batteries)\n\n"
            "高离子电导率与界面阻抗抑制：面向高能量密度全固态电池的协同调控策略。\n\n"
            "## 1. Materials Synthesis and Cell Assembly\n\n"
            "Garnet-polymer hybrid membranes achieved ionic conductivity of 1.85 mS/cm at 25 °C "
            "and specific energy density of 420 Wh/kg across pouch-cell prototypes.\n\n"
            "<!-- page: 2 -->\n"
            "## 2. Electrochemical Performance and Impedance Evolution\n\n"
            "Over 500 cycles at 1.0 C rate, capacity retention reached 92.6 % while interfacial "
            "resistance change dropped by -38.5 % relative to uncoated ceramic baselines.\n\n"
            "Table 1: Electrolyte Formulation Comparison\n\n"
            "| Formulation | Conductivity (mS/cm) | Impedance Delta (%) | Retention (%) |\n"
            "| --- | --- | --- | --- |\n"
            "| Neat PEO | 0.42 | +18.4 | 71.2 |\n"
            "| LLZO-PEO | 1.12 | -14.6 | 85.4 |\n"
            "| Hybrid-F | 1.85 | -38.5 | 92.6 |\n\n"
            "<!-- page: 3 -->\n"
            "## 3. Conclusions and Manufacturing Outlook\n\n"
            "Fluorinated interfacial layers suppress dendrite propagation up to 4.5 mA/cm2 "
            "and reduce overpotential by -125 mV during fast charging.\n"
            "Roll-to-roll solvent-free processing lowers cell stack cost by -22.0 %.\n",
            encoding="utf-8",
        )

        # 3. Plant branded template PPTX and snapshot its exact XML SHA-256 hashes.
        tpl_path = self.in_dir / "brand_template.pptx"
        _create_branded_template(tpl_path)
        tpl_hashes_before = _xml_hashes(tpl_path)
        self.assertGreater(len(tpl_hashes_before), 3)

        # 4. Plant /input/case.json with nested output_contract, slide count, duration, template.
        case_id = "BATTERY-HARBOR-2026"
        (self.in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": case_id,
                    "slide_count": 6,
                    "duration_minutes": 8,
                    "template": "brand_template.pptx",
                    "output_contract": {
                        "deck_pptx": {
                            "type": "path",
                            "value": "/app/output/solid_state_battery_deck.pptx",
                        },
                        "deck_pdf": {
                            "type": "path",
                            "value": "/app/output/solid_state_battery_deck.pdf",
                        },
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Stage 1: inspect (discovers case.json, ignores task.md, honors template).
        p1 = self._run_cli(
            ["inspect", "--input-dir", str(self.in_dir), "--work-dir", str(self.work_dir)]
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        ins = json.loads(p1.stdout)
        self.assertEqual(ins["status"], "completed")
        self.assertEqual(Path(ins["paper_path"]).name, "solid_state_battery_2026.md")
        self.assertEqual(ins["case_id"], case_id)
        self.assertEqual(ins["target_slide_count"], 6)
        self.assertEqual(ins["duration_seconds"], 480)
        self.assertEqual(ins["contracted_pptx"], "solid_state_battery_deck.pptx")
        self.assertEqual(ins["contracted_pdf"], "solid_state_battery_deck.pdf")
        self.assertEqual(Path(ins["template_path"]).resolve(), tpl_path.resolve())

        starter_text = Path(ins["starter_spec_path"]).read_text(encoding="utf-8")
        starter = json.loads(starter_text)
        self.assertNotIn("DECOY TASK PROMPT", starter_text)
        self.assertEqual(len(starter["slides"]), 6)
        self.assertEqual(sum(s["target_seconds"] for s in starter["slides"]), 480)
        self.assertEqual(starter["contracted_pptx"], "solid_state_battery_deck.pptx")

        # Stage 2: build (omitting --output, --template, and --case-id to verify auto-honoring!).
        p2 = self._run_cli(
            [
                "build",
                "--spec",
                ins["starter_spec_path"],
                "--work-dir",
                str(self.work_dir),
                "--output-dir",
                str(self.out_dir),
            ]
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        bld = json.loads(p2.stdout)
        built_deck = Path(bld["deck_path"])
        self.assertEqual(built_deck.name, "solid_state_battery_deck.pptx")
        self.assertTrue(built_deck.exists())
        self.assertTrue(bld["template_preservation"]["used_template"])
        self.assertTrue(bld["template_preservation"]["verified"])
        self.assertEqual(bld["pacing_summary"]["total_target_seconds"], 480)

        # Verify template XML SHA-256 identity immediately after build.
        self.assertEqual(_xml_hashes(built_deck), tpl_hashes_before)

        # Stage 3: audit (auto-discovers deck_path, case_id, contracted_pdf; persists previews).
        p3 = self._run_cli(["audit", "--work-dir", str(self.work_dir)])
        self.assertEqual(p3.returncode, 0, p3.stderr)
        aud = json.loads(p3.stdout)
        self.assertEqual(aud["status"], "completed")
        self.assertEqual(aud["summary"]["hard_failure_count"], 0)
        self.assertEqual(aud["summary"]["overlap_count"], 0)
        self.assertEqual(aud["summary"]["clipping_count"], 0)

        # Verify template XML SHA-256 identity STILL holds after audit (including any shrink).
        self.assertEqual(_xml_hashes(built_deck), tpl_hashes_before)

        # Verify <a:ea is present on text runs inside the saved PPTX slides.
        ea_run_count = 0
        with zipfile.ZipFile(str(built_deck), "r") as zf:
            for name in sorted(zf.namelist()):
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name):
                    xml_txt = zf.read(name).decode("utf-8")
                    ea_run_count += xml_txt.count("<a:ea ")
        self.assertGreater(ea_run_count, 5, "Expected <a:ea typeface=...> on slide text runs")

        # Verify persisted PDF/PNG previews and staged contracted PDF when LibreOffice + PyMuPDF exist.
        soffice_avail = bool(shutil.which("soffice") or shutil.which("libreoffice"))
        if soffice_avail and HAS_FITZ:
            self.assertTrue(aud["raster_audit"]["available"])
            preview_dir = self.work_dir / "previews"
            self.assertTrue((preview_dir / "deck_preview.pdf").exists())
            self.assertTrue((preview_dir / "slide_01.png").exists())
            self.assertEqual(len(list(preview_dir.glob("slide_*.png"))), 6)
            self.assertTrue((self.out_dir / "solid_state_battery_deck.pdf").exists())
        else:
            self.assertFalse(aud["raster_audit"]["available"])
            self.assertEqual(aud["status"], "completed")

        # Stage 4a: finalize WITHOUT --finalize-values -> must exit 0, completed, contract_valid=True!
        p4_omit = self._run_cli(
            ["finalize", "--work-dir", str(self.work_dir), "--output-dir", str(self.out_dir)]
        )
        self.assertEqual(p4_omit.returncode, 0, p4_omit.stderr + p4_omit.stdout)
        fin_omit = json.loads(p4_omit.stdout)
        self.assertEqual(fin_omit["status"], "completed")
        self.assertTrue(fin_omit["contract_valid"])
        self.assertEqual(fin_omit["case_id"], case_id)

        # Stage 4b: finalize WITH non-existent --finalize-values path -> must ALSO exit 0 cleanly!
        missing_fv = self.work_dir / "does_not_exist_contract_values.json"
        p4_missing = self._run_cli(
            [
                "finalize",
                "--work-dir",
                str(self.work_dir),
                "--output-dir",
                str(self.out_dir),
                "--finalize-values",
                str(missing_fv),
            ]
        )
        self.assertEqual(p4_missing.returncode, 0, p4_missing.stderr + p4_missing.stdout)
        fin_missing = json.loads(p4_missing.stdout)
        self.assertEqual(fin_missing["status"], "completed")
        self.assertTrue(fin_missing["contract_valid"])

        # 5. Assert ZERO leaked marine terms in starter spec, slide text, speaker notes, evidence_map, result.json.
        deck_text_all = _extract_all_deck_text_and_notes(built_deck)
        ev_text = Path(bld["evidence_map_path"]).read_text(encoding="utf-8")
        res_text = (self.out_dir / "result.json").read_text(encoding="utf-8")

        self.assertNotIn(case_id.lower(), deck_text_all.lower())
        self.assertNotIn("DECOY TASK PROMPT", deck_text_all)
        for label, blob in (
            ("deck.starter.json", starter_text),
            ("slide_text_and_notes", deck_text_all),
            ("evidence_map.json", ev_text),
            ("result.json", res_text),
        ):
            for term in FORBIDDEN_MARINE_TERMS:
                self.assertIsNone(
                    re.search(re.escape(term), blob, re.IGNORECASE),
                    "Forbidden marine term '%s' leaked into %s" % (term, label),
                )

    def test_task_md_case_insensitive_excluded_when_no_other_paper_exists(self) -> None:
        (self.in_dir / "TASK.MD").write_text(
            "# Task Instructions\n\nCreate a 5-slide deck.\n",
            encoding="utf-8",
        )
        res = run_inspect(work_dir=self.work_dir, input_dir=self.in_dir)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["page_count"], 0)
        self.assertTrue(any(w["code"] == "paper_not_found" for w in res["warnings"]))

    def test_cjk_wide_character_overflow_detection_and_template_preservation_during_shrink(self) -> None:
        # Place CJK text inside a compact box where Latin-only width would undercount lines,
        # but CJK 1.9x width accurately detects vertical overflow!
        tpl_path = self.in_dir / "cjk_tpl.pptx"
        _create_branded_template(tpl_path)
        tpl_hashes = _xml_hashes(tpl_path)

        deck = self.out_dir / "cjk_overflow.pptx"
        prs = Presentation(str(tpl_path))
        while len(prs.slides) > 0:
            rId = prs.slides._sldIdLst[0].rId
            prs.part.drop_rel(rId)
            del prs.slides._sldIdLst[0]
        blank = prs.slide_layouts[-1]
        for lay in prs.slide_layouts:
            if "blank" in (lay.name or "").lower():
                blank = lay
                break
        sld = prs.slides.add_slide(blank)
        # 3.4 in wide x 0.92 in tall (~230 pt avail w, ~59 pt avail h):
        # 44 CJK chars at 15 pt -> ~15.1 pt/char -> 15 chars/line -> 3 lines -> ~55.8 pt;
        # 60 CJK chars at 15 pt -> 4 lines -> ~74.4 pt > 59 pt -> MUST detect overflow!
        tb = sld.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(3.4), Inches(0.92))
        tb.text_frame.word_wrap = True
        r = tb.text_frame.paragraphs[0].add_run()
        r.text = (
            "固态复合电解质界面阻抗抑制与高镍正极循环稳定性协同机制研究结果显示"
            "在常温条件下电池首周库仑效率显著提升且长循环衰减大幅降低"
        )
        r.font.size = Pt(15.0)
        buf = io.BytesIO()
        prs.save(buf)
        from core.deck_layout import restore_template_xml_parts

        fixed_bytes, _ = restore_template_xml_parts(tpl_path.read_bytes(), buf.getvalue())
        deck.write_bytes(fixed_bytes)

        geom_before = inspect_pptx_geometry(deck)
        self.assertEqual(geom_before["summary"]["overflow_count"], 1)

        rep = run_full_audit(
            deck,
            self.work_dir,
            enable_repair=True,
            enable_raster=False,
            min_font_pt=10.5,
            max_shrink_steps=4,
        )
        self.assertEqual(rep["repair"]["action"], "applied")
        self.assertEqual(rep["summary"]["overflow_count"], 0)
        # Bounded micro-shrink must also keep template XML parts SHA-256 identical!
        self.assertEqual(_xml_hashes(deck), tpl_hashes)

    def test_finalize_strictly_refuses_missing_mandatory_keys_and_case_id_mismatch(self) -> None:
        (self.out_dir / "slides.pptx").write_bytes(b"PK")
        (self.out_dir / "evidence_map.json").write_text("{}", encoding="utf-8")
        res_yaml = self.tmp / "resources.yaml"
        res_yaml.write_text(
            "case_id: CASE-STRICT-KEY\n"
            "output_contract:\n"
            "  mode: open\n"
            "  required_keys:\n"
            "    - reviewer_signoff\n",
            encoding="utf-8",
        )
        # Open-mode unmapped custom key does NOT self-destruct valid deliverables (exit 0, completed, needs_agent_mapping=True)
        rc1, p1 = finalize_delivery(
            work_dir=self.work_dir,
            output_dir=self.out_dir,
            resources_path=res_yaml,
            finalize_values_path=self.work_dir / "absent_values.json",
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(p1["status"], "completed")
        self.assertFalse(p1["contract_valid"])
        self.assertTrue(p1["output_contract_check"]["needs_agent_mapping"])
        self.assertIn("reviewer_signoff", p1["output_contract_check"]["missing_keys"])
        self.assertTrue((self.out_dir / "speaker_notes.md").exists())

        # Mismatched case_id in existing --finalize-values MUST strictly fail with exit 2!
        bad_fv = self.work_dir / "bad_fv.json"
        bad_fv.write_text(
            json.dumps({"case_id": "WRONG-CASE", "reviewer_signoff": "OK", "status": "completed"}),
            encoding="utf-8",
        )
        rc2, p2 = finalize_delivery(
            work_dir=self.work_dir,
            output_dir=self.out_dir,
            resources_path=res_yaml,
            finalize_values_path=bad_fv,
        )
        self.assertEqual(rc2, 2)
        self.assertEqual(p2["status"], "failed")
        self.assertFalse(p2["contract_valid"])


if __name__ == "__main__":
    unittest.main()
