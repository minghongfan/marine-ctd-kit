import sys; sys.dont_write_bytecode = True

"""Six offline adversarial fault-injection probes for cruise-paper-deck."""

import hashlib
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import PathSecurityError, ensure_safe_path, finalize_delivery, make_temp_dir
from core.deck_audit import inspect_pptx_geometry, run_full_audit
from core.deck_layout import build_deck
from core.paper_ingest import run_inspect

try:
    import pymupdf as fitz  # type: ignore
except ImportError:
    import importlib

    try:
        fitz = importlib.import_module("fitz")
    except ImportError:
        fitz = None
HAS_FITZ = fitz is not None

try:
    from PIL import Image, ImageDraw  # type: ignore

    HAS_PIL = True
except ImportError:
    Image = None
    ImageDraw = None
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


def _make_ctd_figure_png_bytes(width: int = 1200, height: int = 800, margin: int = 140) -> bytes:
    """Create a synthetic landscape CTD oxygen profile image with wide white outer margins."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    x0, y0, x1, y1 = margin, margin, width - margin, height - margin
    draw.rectangle([x0, y0, x1, y1], fill=(244, 248, 252), outline=(11, 37, 69), width=4)
    # OMZ shaded band between 400 and 900 dbar.
    omz_top = y0 + int((y1 - y0) * 0.32)
    omz_bot = y0 + int((y1 - y0) * 0.68)
    draw.rectangle([x0 + 4, omz_top, x1 - 4, omz_bot], fill=(247, 224, 219))
    # Synthetic dissolved O2 profile curve.
    pts = [
        (x0 + int((x1 - x0) * 0.85), y0 + 20),
        (x0 + int((x1 - x0) * 0.55), omz_top),
        (x0 + int((x1 - x0) * 0.14), (omz_top + omz_bot) // 2),
        (x0 + int((x1 - x0) * 0.35), omz_bot),
        (x0 + int((x1 - x0) * 0.62), y1 - 24),
    ]
    draw.line(pts, fill=(19, 111, 99), width=8)
    # Draw plot legend strip.
    draw.rectangle([x1 - 260, y0 + 20, x1 - 24, y0 + 84], fill=(11, 37, 69))
    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(300, 300))
    return buf.getvalue()


def _create_rotated_marine_pdf(pdf_path: Path) -> None:
    """Synthesize a 3-page marine biogeochemistry PDF with a 90-deg rotated landscape figure page."""
    doc = fitz.open()
    try:
        # Page 1: Title, abstract, quantitative marine claims.
        p1 = doc.new_page(width=612, height=792)
        p1_text = (
            "Deep-Sea Oxygen Minimum Zone Expansion Along the Western Pacific Margin\n\n"
            "Cruise RV Abyssal Horizon (AH-2026-04) — CTD Hydrography & Benthic Flux Synthesis\n\n"
            "Abstract: Full-depth CTD rosette casts across 24 stations documented a core oxygen "
            "minimum of 14.2 umol/kg at 650 dbar and a mean salinity of 34.48 PSU across the "
            "intermediate water mass. Kuroshio subsurface nitrate transport reached 215.4 kmol/s, "
            "while the aragonite saturation horizon shoaled by -185 m relative to 1995 climatology. "
            "Autonomous benthic lander chambers measured sediment oxygen uptake of 6.8 mmol/m2/d "
            "at 2400 m depth.\n"
        )
        p1.insert_textbox(fitz.Rect(50, 50, 562, 740), p1_text, fontsize=11)

        # Page 2: 90-degree rotated page carrying wide-margin landscape CTD figure
        # (laid out sideways on portrait MediaBox then rotated 90 deg, matching LaTeX pdflscape).
        p2 = doc.new_page(width=612, height=792)
        fig_bytes = _make_ctd_figure_png_bytes(width=1200, height=800, margin=150)
        p2.insert_image(fitz.Rect(110, 45, 565, 745), stream=fig_bytes, rotate=270)
        p2.set_rotation(90)
        p2.insert_textbox(
            fitz.Rect(50, 500, 742, 585),
            "Figure 1: Rotated CTD dissolved oxygen section showing core OMZ minimum of 14.2 umol/kg "
            "between 450 dbar and 850 dbar across the Kuroshio extension.",
            fontsize=11,
        )

        # Page 3: Structured hydrographic station anomaly table (with negative anomalies).
        p3 = doc.new_page(width=612, height=792)
        p3.insert_textbox(
            fitz.Rect(50, 48, 562, 95),
            "Table 1: Hydrographic Station Anomalies Across the Western Pacific Transect",
            fontsize=12,
        )
        headers = ["Station", "Depth (dbar)", "O2 Anomaly (umol/kg)", "NO3 Flux (mmol/m2/d)"]
        rows = [
            ["ST-01 Shelf", "250", "-42.5", "+18.4"],
            ["ST-04 Slope", "650", "-18.7", "+12.1"],
            ["ST-08 Core", "1100", "+12.4", "+6.8"],
            ["ST-12 Abyss", "2400", "+28.1", "+3.2"],
        ]
        all_rows = [headers] + rows
        col_xs = [50, 185, 305, 445, 562]
        y_top = 110
        row_h = 30
        for r_idx, row in enumerate(all_rows):
            y0 = y_top + r_idx * row_h
            y1 = y0 + row_h
            for c_idx, val in enumerate(row):
                rect = fitz.Rect(col_xs[c_idx], y0, col_xs[c_idx + 1], y1)
                p3.draw_rect(rect, color=(0.2, 0.2, 0.2), width=0.8)
                p3.insert_textbox(
                    fitz.Rect(rect.x0 + 4, rect.y0 + 7, rect.x1 - 4, rect.y1 - 4),
                    val,
                    fontsize=9.5,
                )
        p3.insert_textbox(
            fitz.Rect(50, 290, 562, 420),
            "Benthic chamber deployments confirmed persistent oxygen depletion (-42.5 umol/kg at "
            "ST-01 Shelf and -18.7 umol/kg at ST-04 Slope) balanced by deep ventilation (+28.1 umol/kg "
            "at ST-12 Abyss).",
            fontsize=10.5,
        )

        doc.save(str(pdf_path))
    finally:
        doc.close()


def probe_1_rotated_pdf_figure_and_aspect_fidelity() -> None:
    """Probe 1: Rotated 90-deg PDF page renders upright at 300 DPI, auto-crops margins, and keeps <=5% distortion."""
    assert HAS_FITZ and HAS_PIL and HAS_PPTX, "Probe 1 requires PyMuPDF, Pillow, and python-pptx"
    tmp = make_temp_dir("ocean_p1_")
    try:
        pdf_path = tmp / "omz_cruise.pdf"
        work_dir = tmp / "work"
        out_dir = tmp / "output"
        _create_rotated_marine_pdf(pdf_path)

        ins = run_inspect(work_dir=work_dir, paper_path=pdf_path, dpi=300)
        assert ins["status"] == "completed", "inspect must complete"
        assert ins["page_count"] == 3, "expected 3 pages"
        assert ins["figure_count"] >= 1, "expected extracted figure from rotated page"

        fig0 = ins["figures"][0]
        assert fig0["page_rotation"] == 90, "expected rotated page metadata (90 deg)"
        assert fig0["dpi"] == 300, "expected 300 DPI rendering"
        assert fig0["auto_cropped"] is True, "expected wide white margins to be auto-cropped"
        assert fig0["pixel_width"] > fig0["pixel_height"], "rotated landscape figure must be upright (w > h)"
        assert Path(fig0["path"]).exists(), "extracted figure asset must exist"

        manifest = build_deck(
            spec_path=Path(ins["starter_spec_path"]),
            work_dir=work_dir,
            output_dir=out_dir,
        )
        assert manifest["figure_metrics"], "expected figure placement metrics"
        for fm in manifest["figure_metrics"]:
            assert fm["distortion"] <= 0.05, "aspect distortion exceeded 5%%: %s" % fm

        audit = run_full_audit(
            deck_path=Path(manifest["deck_path"]),
            work_dir=work_dir,
            enable_repair=False,
            enable_raster=False,
        )
        assert audit["summary"]["aspect_violation_count"] == 0, "audit found aspect distortion violation"
        assert audit["summary"]["clipping_count"] == 0, "audit found edge clipping"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_2_negative_bar_chart_and_three_line_table() -> None:
    """Probe 2: Negative-bar chart uses tickLblPos=low and academic table uses strict 3-line borders."""
    assert HAS_PPTX, "Probe 2 requires python-pptx"
    tmp = make_temp_dir("ocean_p2_")
    try:
        work_dir = tmp / "work"
        out_dir = tmp / "output"
        work_dir.mkdir(parents=True, exist_ok=True)
        spec_path = work_dir / "deck_spec.json"
        spec = {
            "schema_version": "1.0",
            "deck_title": "Kuroshio Nutrient & Oxygen Anomaly Transect",
            "source_path": "kuroshio_transect.md",
            "pages": [
                {
                    "page": 1,
                    "text": (
                        "Observed dissolved oxygen anomalies spanned -42.5 umol/kg at ST-01, "
                        "-18.7 umol/kg at ST-04, +12.4 umol/kg at ST-08, and +28.1 umol/kg at ST-12."
                    ),
                }
            ],
            "slides": [
                {
                    "archetype": "academic_table",
                    "title": "Table 1: Hydrographic Station Anomalies",
                    "headers": ["Station", "Depth (dbar)", "O2 Anomaly (umol/kg)", "Salinity (PSU)"],
                    "rows": [
                        ["ST-01", "250", "-42.5", "34.21"],
                        ["ST-04", "650", "-18.7", "34.48"],
                        ["ST-08", "1100", "+12.4", "34.61"],
                        ["ST-12", "2400", "+28.1", "34.69"],
                    ],
                    "source_page": 1,
                    "target_seconds": 60,
                    "speaker_notes": "Compare shelf oxygen deficits against deep-basin ventilation.",
                },
                {
                    "archetype": "chart",
                    "title": "Dissolved Oxygen Anomalies Across Stations",
                    "chart": {
                        "chart_type": "COLUMN_CLUSTERED",
                        "categories": ["ST-01", "ST-04", "ST-08", "ST-12"],
                        "series": [{"name": "O2 Anomaly (umol/kg)", "values": [-42.5, -18.7, 12.4, 28.1]}],
                        "value_axis_title": "umol/kg",
                    },
                    "takeaways": [
                        "Shelf oxygen depletion reaches -42.5 umol/kg.",
                        "Abyssal inflow maintains +28.1 umol/kg positive anomaly.",
                    ],
                    "source_page": 1,
                    "target_seconds": 60,
                    "speaker_notes": "Highlight negative-bar clarity with labels pinned below zero.",
                },
            ],
        }
        spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
        manifest = build_deck(spec_path=spec_path, work_dir=work_dir, output_dir=out_dir)
        geom = inspect_pptx_geometry(Path(manifest["deck_path"]))

        assert geom["summary"]["chart_issue_count"] == 0, "negative-bar chart failed safety check"
        assert len(geom["geometry"]["table_checks"] if "geometry" in geom else geom["table_checks"]) == 1
        tbl_chk = geom["table_checks"][0]
        assert tbl_chk["is_three_line_compliant"] is True, "table failed 3-line border check: %s" % tbl_chk

        # Adversarial fault injection: create an unsafe negative-bar chart (NEXT_TO_AXIS) and confirm audit catches it.
        bad_deck = out_dir / "unsafe_chart.pptx"
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        sld = prs.slides.add_slide(prs.slide_layouts[-1])
        cdata = CategoryChartData()
        cdata.categories = ["A", "B"]
        cdata.add_series("Deficit", [-30.0, 15.0])
        cshape = sld.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(8), Inches(5), cdata
        )
        cshape.chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.NEXT_TO_AXIS
        prs.save(str(bad_deck))

        bad_geom = inspect_pptx_geometry(bad_deck)
        assert bad_geom["summary"]["chart_issue_count"] == 1, "audit failed to catch unsafe negative-bar chart"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_3_bounded_font_micro_shrink_and_rollback() -> None:
    """Probe 3: Bounded font micro-shrink resolves mild overflow AND cleanly rolls back on floor/overlap."""
    assert HAS_PPTX, "Probe 3 requires python-pptx"
    tmp = make_temp_dir("ocean_p3_")
    try:
        work_a = tmp / "work_a"
        work_b = tmp / "work_b"
        work_a.mkdir(parents=True, exist_ok=True)
        work_b.mkdir(parents=True, exist_ok=True)

        # Part A: Mildly overflowing box at 16 pt -> bounded micro-shrink repairs cleanly >= 10.5 pt.
        mild_pptx = tmp / "mild_overflow.pptx"
        prs_a = Presentation()
        prs_a.slide_width = Inches(13.333)
        prs_a.slide_height = Inches(7.5)
        sld_a = prs_a.slides.add_slide(prs_a.slide_layouts[-1])
        tb_a = sld_a.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(5.0), Inches(1.30))
        tb_a.name = "benthic_flux_summary"
        tb_a.text_frame.word_wrap = True
        p_a = tb_a.text_frame.paragraphs[0]
        r_a = p_a.add_run()
        r_a.text = (
            "Benthic lander incubations at 2400 m recorded steady carbon mineralization across "
            "all four sediment chambers with dissolved oxygen uptake of 6.8 mmol/m2/d and nitrate "
            "efflux matching core porewater gradients."
        )
        r_a.font.size = Pt(16.0)
        prs_a.save(str(mild_pptx))

        before_a = inspect_pptx_geometry(mild_pptx)
        assert before_a["summary"]["overflow_count"] == 1, "Part A setup must start with 1 overflow"

        rep_a = run_full_audit(
            deck_path=mild_pptx,
            work_dir=work_a,
            enable_repair=True,
            enable_raster=False,
            min_font_pt=10.5,
            max_shrink_steps=4,
        )
        assert rep_a["repair"]["action"] == "applied", "expected bounded shrink to apply: %s" % rep_a["repair"]
        assert rep_a["summary"]["overflow_count"] == 0, "expected overflow resolved after micro-shrink"

        # Part B: Irreducible overlap + already at readability floor -> MUST roll back byte-for-byte!
        hard_pptx = tmp / "hard_rollback.pptx"
        prs_b = Presentation()
        prs_b.slide_width = Inches(13.333)
        prs_b.slide_height = Inches(7.5)
        sld_b = prs_b.slides.add_slide(prs_b.slide_layouts[-1])
        tb_b1 = sld_b.shapes.add_textbox(Inches(1.0), Inches(1.5), Inches(3.0), Inches(0.65))
        tb_b1.name = "crowded_box_1"
        tb_b1.text_frame.word_wrap = True
        r1 = tb_b1.text_frame.paragraphs[0].add_run()
        r1.text = (
            "Extremely dense deep-sea carbonate alkalinity and dissolved inorganic carbon telemetry "
            "listing twenty hydrographic stations, sensor drifts, Winkler titrations, and mooring logs "
            "that cannot physically fit inside a tiny 0.65-inch text box even at minimum readable size."
        )
        r1.font.size = Pt(10.5)
        # Deliberately overlapping second textbox.
        tb_b2 = sld_b.shapes.add_textbox(Inches(2.0), Inches(1.7), Inches(3.0), Inches(1.0))
        tb_b2.name = "colliding_box_2"
        r2 = tb_b2.text_frame.paragraphs[0].add_run()
        r2.text = "Colliding CTD caption overlay"
        r2.font.size = Pt(12.0)
        prs_b.save(str(hard_pptx))

        sha_before = hashlib.sha256(hard_pptx.read_bytes()).hexdigest()
        rep_b = run_full_audit(
            deck_path=hard_pptx,
            work_dir=work_b,
            enable_repair=True,
            enable_raster=False,
            min_font_pt=10.5,
            max_shrink_steps=4,
        )
        sha_after = hashlib.sha256(hard_pptx.read_bytes()).hexdigest()
        assert rep_b["repair"]["action"] == "rolled_back", "expected rollback: %s" % rep_b["repair"]
        assert sha_before == sha_after, "rollback must preserve exact pre-repair bytes"
        assert any(w.get("code") == "micro_shrink_rolled_back" for w in rep_b["warnings"])
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_4_evidence_provenance_and_case_id_anti_leak() -> None:
    """Probe 4: evidence_map traces numbers to page+quote; cover/closing strip case_id; leaked case_id blocks finalize."""
    assert HAS_PPTX, "Probe 4 requires python-pptx"
    tmp = make_temp_dir("ocean_p4_")
    try:
        work_dir = tmp / "work"
        out_dir = tmp / "output"
        work_dir.mkdir(parents=True, exist_ok=True)
        secret_cid = "CASE-OMZ-9981"
        spec_path = work_dir / "spec.json"
        spec = {
            "schema_version": "1.0",
            "deck_title": "Benthic Carbon Export Study",
            "source_path": "benthic_carbon.md",
            "pages": [
                {
                    "page": 2,
                    "text": (
                        "Core oxygen fell to 14.2 umol/kg at 650 dbar while benthic sediment uptake "
                        "reached 6.8 mmol/m2/d."
                    ),
                }
            ],
            "slides": [
                {
                    "archetype": "cover",
                    "title": "Deep-Sea Carbon Flux Cruise",
                    "subtitle": "Internal Ref %s | Pacific Basin" % secret_cid,
                    "metadata": "Run %s | RV Abyssal Horizon" % secret_cid,
                    "target_seconds": 45,
                    "speaker_notes": "Introduce the cruise (note %s stripped)." % secret_cid,
                },
                {
                    "archetype": "kpi_bar",
                    "title": "Core Cruise Measurements",
                    "kpis": [
                        {
                            "label": "Core Oxygen",
                            "value": "14.2 umol/kg",
                            "detail": "Minimum dissolved oxygen at 650 dbar",
                            "page": 2,
                            "quote": "Core oxygen fell to 14.2 umol/kg while sediment uptake reached 6.8 mmol/m2/d.",
                        },
                        {
                            "label": "Sediment Uptake",
                            "value": "6.8 mmol/m2/d",
                            "detail": "Benthic lander chamber flux",
                            "page": 2,
                            "quote": "Core oxygen fell to 14.2 umol/kg while sediment uptake reached 6.8 mmol/m2/d.",
                        },
                    ],
                    "target_seconds": 60,
                    "speaker_notes": "Present oxygen minimum and benthic uptake.",
                },
                {
                    "archetype": "closing",
                    "title": "Conclusions",
                    "bullets": ["Carbon export tracks midwater deoxygenation."],
                    "footer": "Thank you | %s" % secret_cid,
                    "target_seconds": 45,
                    "speaker_notes": "Close discussion.",
                },
            ],
        }
        spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
        manifest = build_deck(
            spec_path=spec_path,
            work_dir=work_dir,
            output_dir=out_dir,
            case_id=secret_cid,
        )

        ev = json.loads(Path(manifest["evidence_map_path"]).read_text(encoding="utf-8"))
        assert ev["total_claims"] >= 2, "expected grounded quantitative claims"
        assert ev["coverage_ratio"] == 1.0, "expected 100%% grounded coverage"
        for entry in ev["entries"]:
            assert entry["source_page"] == 2
            assert "14.2" in entry["quote"] or "6.8" in entry["quote"]

        # Clean deck must pass audit with zero case_id leaks.
        clean_audit = run_full_audit(
            deck_path=Path(manifest["deck_path"]),
            work_dir=work_dir,
            case_id=secret_cid,
            enable_repair=False,
            enable_raster=False,
        )
        assert not clean_audit["hard_failures"], "sanitized deck must not leak case_id"

        # Tamper deck to inject case_id directly on slide 1 -> audit must hard-fail and finalize must refuse!
        prs = Presentation(manifest["deck_path"])
        tb = prs.slides[0].shapes.add_textbox(Inches(1.0), Inches(6.5), Inches(5.0), Inches(0.4))
        tb.text_frame.text = "LEAKED: " + secret_cid
        prs.save(manifest["deck_path"])

        bad_audit = run_full_audit(
            deck_path=Path(manifest["deck_path"]),
            work_dir=work_dir,
            case_id=secret_cid,
            enable_repair=False,
            enable_raster=False,
        )
        assert any("case_id_leak" in hf for hf in bad_audit["hard_failures"]), "audit must catch case_id leak"

        rc, fin_res = finalize_delivery(work_dir=work_dir, output_dir=out_dir, case_id=secret_cid)
        assert rc == 2 and fin_res["status"] == "failed", "finalize must refuse leaked deck"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_5_harbor_strict_contract_and_finalize_values_guard() -> None:
    """Probe 5: Dual-mode strict output_contract, case_id mismatch, missing mandatory keys, and idempotent convergence."""
    assert HAS_PPTX, "Probe 5 requires python-pptx"
    tmp = make_temp_dir("ocean_p5_")
    try:
        work_dir = tmp / "work"
        out_dir = tmp / "output"
        env_dir = tmp / "environment"
        work_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        env_dir.mkdir(parents=True, exist_ok=True)

        resources_yaml = env_dir / "resources.yaml"
        resources_yaml.write_text(
            "case_id: CRUISE-77\n"
            "output_contract:\n"
            "  mode: strict\n"
            "  allowed_files:\n"
            "    - final_presentation.pptx\n"
            "    - result.json\n"
            "  required_files:\n"
            "    - final_presentation.pptx\n"
            "  required_keys:\n"
            "    - cruise_id\n",
            encoding="utf-8",
        )

        # Build deck with default unmapped name inside output_dir -> triggers needs_agent_mapping!
        spec_path = work_dir / "spec.json"
        spec = {
            "schema_version": "1.0",
            "deck_title": "Strict Contract Cruise Deck",
            "source_path": "strict.md",
            "pages": [{"page": 1, "text": "Mean temperature was 2.1 degC at 3000 dbar."}],
            "slides": [
                {
                    "archetype": "cover",
                    "title": "Deep Basin CTD Synthesis",
                    "subtitle": "Western Pacific Cruise",
                    "target_seconds": 45,
                }
            ],
        }
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        build_deck(
            spec_path=spec_path,
            work_dir=work_dir,
            output_dir=out_dir,
            deck_filename="cruise_deck.pptx",
            case_id="CRUISE-77",
        )

        # (a) Unmapped files violate strict allowed_files -> needs_agent_mapping=True, contract_valid=False.
        rc_a, res_a = finalize_delivery(
            work_dir=work_dir, output_dir=out_dir, resources_path=resources_yaml
        )
        assert rc_a == 2
        assert res_a["contract_valid"] is False
        assert res_a["output_contract_check"]["needs_agent_mapping"] is True

        # Clean unmapped files and rebuild mapped strictly to final_presentation.pptx (evidence_map in work_dir).
        for f in list(out_dir.glob("*")):
            f.unlink()
        build_deck(
            spec_path=spec_path,
            work_dir=work_dir,
            output_dir=out_dir,
            deck_filename="final_presentation.pptx",
            evidence_map_override=work_dir / "evidence_map.json",
            case_id="CRUISE-77",
        )

        # (b) Mismatched case_id in --finalize-values -> refused!
        bad_cid_fv = work_dir / "bad_cid.json"
        bad_cid_fv.write_text(
            json.dumps({"case_id": "WRONG-99", "cruise_id": "AH-2026", "status": "completed"}),
            encoding="utf-8",
        )
        rc_b, res_b = finalize_delivery(
            work_dir=work_dir,
            output_dir=out_dir,
            resources_path=resources_yaml,
            finalize_values_path=bad_cid_fv,
        )
        assert rc_b == 2 and res_b["status"] == "failed"

        # (c) Missing mandatory cruise_id while claiming completed -> refused!
        missing_key_fv = work_dir / "missing_key.json"
        missing_key_fv.write_text(
            json.dumps({"case_id": "CRUISE-77", "status": "completed"}), encoding="utf-8"
        )
        rc_c, res_c = finalize_delivery(
            work_dir=work_dir,
            output_dir=out_dir,
            resources_path=resources_yaml,
            finalize_values_path=missing_key_fv,
        )
        assert rc_c == 2 and res_c["contract_valid"] is False
        assert "cruise_id" in res_c["output_contract_check"]["missing_keys"]

        # (d) Valid --finalize-values converges idempotently across two runs!
        good_fv = work_dir / "good_values.json"
        good_fv.write_text(
            json.dumps({"case_id": "CRUISE-77", "cruise_id": "AH-2026-04", "status": "completed"}),
            encoding="utf-8",
        )
        rc_1, res_1 = finalize_delivery(
            work_dir=work_dir,
            output_dir=out_dir,
            resources_path=resources_yaml,
            finalize_values_path=good_fv,
        )
        rc_2, res_2 = finalize_delivery(
            work_dir=work_dir,
            output_dir=out_dir,
            resources_path=resources_yaml,
            finalize_values_path=good_fv,
        )
        assert rc_1 == 0 and rc_2 == 0
        assert res_1["status"] == "completed" and res_1["contract_valid"] is True
        assert res_1 == res_2, "idempotent finalize reruns must produce identical result.json"
        leftover_tmps = [p for p in out_dir.glob(".tmp_*")]
        assert not leftover_tmps, "atomic write left temp files behind"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_6_symlink_path_escape_and_soft_raster_fallback() -> None:
    """Probe 6: Path escape/symlink rejected, pure-stdlib --help works with deps blocked, missing soffice warns softly."""
    tmp = make_temp_dir("ocean_p6_")
    try:
        safe_root = tmp / "sandbox"
        outside = tmp / "outside_secret.txt"
        safe_root.mkdir(parents=True, exist_ok=True)
        outside.write_text("classified bathymetry", encoding="utf-8")

        # (a) Parent traversal escape rejected.
        escaped_blocked = False
        try:
            ensure_safe_path(Path("../outside_secret.txt"), safe_root)
        except PathSecurityError:
            escaped_blocked = True
        assert escaped_blocked, "ensure_safe_path failed to block .. traversal"

        # (b) Symlink rejection when OS allows creating symlinks; otherwise verify explicit check on mock symlink path.
        link_path = safe_root / "escape_link.txt"
        symlink_created = False
        try:
            os.symlink(str(outside), str(link_path))
            symlink_created = True
        except (OSError, NotImplementedError):
            symlink_created = False

        if symlink_created:
            sym_blocked = False
            try:
                ensure_safe_path(link_path, safe_root)
            except PathSecurityError:
                sym_blocked = True
            assert sym_blocked, "ensure_safe_path failed to block symlink"

        # (c) Pure-stdlib CLI --help with all optional third-party modules actively blocked.
        code = (
            "import sys, runpy; "
            "blocked={'pptx','fitz','pymupdf','PIL','numpy','yaml','lxml'}; "
            "[sys.modules.__setitem__(m, None) for m in blocked]; "
            "sys.argv=['tools/build_cruise_deck.py', '--help']; "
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
        assert proc.returncode == 0, "pure-stdlib --help failed: %s" % proc.stderr
        assert "inspect" in proc.stdout and "finalize" in proc.stdout

        # (d) Missing soffice produces soft advisory warning in warnings[], exit 0 (never crashes).
        if HAS_PPTX:
            work_dir = tmp / "work"
            out_dir = tmp / "out"
            work_dir.mkdir(parents=True, exist_ok=True)
            spec_path = work_dir / "spec.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "deck_title": "Soft Raster Fallback Test",
                        "source_path": "soft.md",
                        "pages": [{"page": 1, "text": "Dissolved O2 was 14.2 umol/kg."}],
                        "slides": [
                            {
                                "archetype": "cover",
                                "title": "Abyssal CTD Overview",
                                "subtitle": "Raster fallback verification",
                                "target_seconds": 45,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            manifest = build_deck(spec_path=spec_path, work_dir=work_dir, output_dir=out_dir)
            audit_rep = run_full_audit(
                deck_path=Path(manifest["deck_path"]),
                work_dir=work_dir,
                enable_repair=False,
                enable_raster=True,
                soffice_override="",
            )
            assert audit_rep["status"] == "completed", "missing soffice must not fail audit"
            assert audit_rep["raster_audit"]["available"] is False
            assert any(
                w.get("code") == "raster_audit_unavailable" for w in audit_rep["warnings"]
            ), "expected soft advisory warning when soffice is unavailable"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def run_all_probes() -> int:
    probes: List[Tuple[str, Callable[[], None]]] = [
        ("probe_1_rotated_pdf_figure_and_aspect_fidelity", probe_1_rotated_pdf_figure_and_aspect_fidelity),
        ("probe_2_negative_bar_chart_and_three_line_table", probe_2_negative_bar_chart_and_three_line_table),
        ("probe_3_bounded_font_micro_shrink_and_rollback", probe_3_bounded_font_micro_shrink_and_rollback),
        ("probe_4_evidence_provenance_and_case_id_anti_leak", probe_4_evidence_provenance_and_case_id_anti_leak),
        ("probe_5_harbor_strict_contract_and_finalize_values_guard", probe_5_harbor_strict_contract_and_finalize_values_guard),
        ("probe_6_symlink_path_escape_and_soft_raster_fallback", probe_6_symlink_path_escape_and_soft_raster_fallback),
    ]
    passed = 0
    for name, fn in probes:
        try:
            fn()
            passed += 1
            sys.stdout.write("[PASS] %s\n" % name)
        except Exception as exc:
            sys.stdout.write("[FAIL] %s: %s\n" % (name, exc))
    sys.stdout.write("OCEAN PROBES: %d/%d passed\n" % (passed, len(probes)))
    return 0 if passed == len(probes) else 1


if __name__ == "__main__":
    raise SystemExit(run_all_probes())
