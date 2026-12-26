import sys; sys.dont_write_bytecode = True

"""End-to-end offline synthetic marine cruise deck demo: inspect -> build -> audit -> finalize."""

import io
import json
import shutil
import subprocess
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import make_temp_dir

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


def _render_synthetic_omz_figure() -> bytes:
    """Render a synthetic CTD/OMZ vertical section image with white outer margins."""
    w, h, pad = 1200, 760, 120
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    x0, y0, x1, y1 = pad, pad, w - pad, h - pad
    draw.rectangle([x0, y0, x1, y1], fill=(242, 247, 251), outline=(11, 37, 69), width=4)
    # Highlight oxygen minimum zone core.
    draw.rectangle([x0 + 4, y0 + 160, x1 - 4, y0 + 340], fill=(248, 226, 220))
    # Draw dissolved O2 vertical profile & nitrate curve.
    o2_pts = [
        (x0 + 780, y0 + 25),
        (x0 + 490, y0 + 150),
        (x0 + 130, y0 + 255),
        (x0 + 310, y0 + 370),
        (x0 + 540, y1 - 25),
    ]
    no3_pts = [
        (x0 + 120, y0 + 25),
        (x0 + 380, y0 + 160),
        (x0 + 710, y0 + 280),
        (x0 + 790, y1 - 30),
    ]
    draw.line(o2_pts, fill=(19, 111, 99), width=8)
    draw.line(no3_pts, fill=(200, 75, 49), width=6)
    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(300, 300))
    return buf.getvalue()


def _generate_demo_manuscript(input_dir: Path) -> Path:
    """Create a realistic synthetic 3-page PDF (with rotated page 2) or Markdown fallback."""
    if HAS_FITZ and HAS_PIL and fitz is not None and Image is not None:
        pdf_path = input_dir / "kuroshio_omz_cruise_2026.pdf"
        doc = fitz.open()
        try:
            # Page 1: Title, abstract, headline biogeochemical numbers.
            p1 = doc.new_page(width=612, height=792)
            p1.insert_textbox(
                fitz.Rect(50, 50, 562, 740),
                (
                    "Kuroshio Nutrient Transport and Deep-Sea Oxygen Minimum Zone Intensification\n\n"
                    "R/V Abyssal Horizon Cruise AH-2026-04 — Full-Depth CTD Hydrography & Benthic Lander Study\n\n"
                    "Abstract: Across 28 full-depth CTD rosette casts spanning the western North Pacific "
                    "subtropical gyre, core oxygen dropped to 14.2 umol/kg at 650 dbar with salinity "
                    "34.48 PSU and potential temperature 5.4 degC. Subsurface Kuroshio nitrate transport "
                    "averaged 215.4 kmol/s across the Tokara Strait, while the aragonite saturation "
                    "horizon shoaled by -185 m relative to baseline climatology. Seafloor benthic lander "
                    "chambers measured sediment oxygen uptake of 6.8 mmol/m2/d at 2400 m.\n"
                ),
                fontsize=11,
            )

            # Page 2: 90-degree rotated landscape CTD profile figure (pdflscape layout).
            p2 = doc.new_page(width=612, height=792)
            p2.insert_image(
                fitz.Rect(110, 45, 565, 745),
                stream=_render_synthetic_omz_figure(),
                rotate=270,
            )
            p2.set_rotation(90)
            p2.insert_textbox(
                fitz.Rect(50, 500, 742, 585),
                "Figure 1: Rotated full-depth CTD dissolved oxygen and nitrate vertical section "
                "highlighting core OMZ depletion (14.2 umol/kg at 650 dbar).",
                fontsize=11,
            )

            # Page 3: Hydrographic station summary table with negative anomalies.
            p3 = doc.new_page(width=612, height=792)
            p3.insert_textbox(
                fitz.Rect(50, 48, 562, 92),
                "Table 1: Station Hydrography, Oxygen Anomalies, and Benthic Carbon Fluxes",
                fontsize=12,
            )
            headers = ["Station", "Depth (dbar)", "O2 Anomaly (umol/kg)", "C Flux (mmol/m2/d)"]
            rows = [
                ["ST-01 Shelf", "250", "-42.5", "11.4"],
                ["ST-05 Slope", "650", "-18.7", "6.8"],
                ["ST-11 Gyre", "1200", "+12.4", "4.1"],
                ["ST-18 Abyss", "2400", "+28.1", "2.6"],
            ]
            col_xs = [50, 185, 305, 445, 562]
            y_top, row_h = 108, 30
            for r_idx, row in enumerate([headers] + rows):
                y0, y1 = y_top + r_idx * row_h, y_top + (r_idx + 1) * row_h
                for c_idx, cell_val in enumerate(row):
                    rect = fitz.Rect(col_xs[c_idx], y0, col_xs[c_idx + 1], y1)
                    p3.draw_rect(rect, color=(0.15, 0.25, 0.35), width=0.8)
                    p3.insert_textbox(
                        fitz.Rect(rect.x0 + 4, rect.y0 + 7, rect.x1 - 4, rect.y1 - 4),
                        cell_val,
                        fontsize=9.5,
                    )
            p3.insert_textbox(
                fitz.Rect(50, 285, 562, 410),
                "Upper-slope stations exhibited pronounced negative oxygen anomalies (-42.5 umol/kg "
                "at ST-01 Shelf and -18.7 umol/kg at ST-05 Slope), whereas abyssal stations remained "
                "ventilated (+28.1 umol/kg at ST-18 Abyss).",
                fontsize=10.5,
            )
            doc.save(str(pdf_path))
        finally:
            doc.close()
        return pdf_path

    # Pure-stdlib Markdown fallback if PyMuPDF/Pillow are absent.
    md_path = input_dir / "kuroshio_omz_cruise_2026.md"
    md_path.write_text(
        "# Kuroshio Nutrient Transport and Deep-Sea Oxygen Minimum Zone Intensification\n\n"
        "R/V Abyssal Horizon Cruise AH-2026-04 — Full-Depth CTD Hydrography & Benthic Lander Study\n\n"
        "Core oxygen dropped to 14.2 umol/kg at 650 dbar with salinity 34.48 PSU and sediment uptake "
        "of 6.8 mmol/m2/d.\n\n"
        "<!-- page: 2 -->\n"
        "## Station Hydrographic Anomalies\n\n"
        "Table 1: Station Hydrography and Oxygen Anomalies\n\n"
        "| Station | Depth (dbar) | O2 Anomaly (umol/kg) | C Flux (mmol/m2/d) |\n"
        "| --- | --- | --- | --- |\n"
        "| ST-01 Shelf | 250 | -42.5 | 11.4 |\n"
        "| ST-05 Slope | 650 | -18.7 | 6.8 |\n"
        "| ST-11 Gyre | 1200 | +12.4 | 4.1 |\n"
        "| ST-18 Abyss | 2400 | +28.1 | 2.6 |\n",
        encoding="utf-8",
    )
    return md_path


def _run_cli(args_list: list) -> dict:
    cli = str(SKILL_ROOT / "tools" / "build_cruise_deck.py")
    proc = subprocess.run(
        [sys.executable, "-B", cli] + args_list,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "CLI command failed (rc=%d): %s\nSTDERR: %s\nSTDOUT: %s"
            % (proc.returncode, " ".join(args_list), proc.stderr, proc.stdout)
        )
    return json.loads(proc.stdout)


def run_demo() -> int:
    tmp_root = make_temp_dir("ocean_demo_")
    try:
        in_dir = tmp_root / "input"
        env_dir = tmp_root / "environment"
        work_dir = tmp_root / "work"
        out_dir = tmp_root / "output"
        for d in (in_dir, env_dir, work_dir, out_dir):
            d.mkdir(parents=True, exist_ok=True)

        paper_path = _generate_demo_manuscript(in_dir)
        res_yaml = env_dir / "resources.yaml"
        res_yaml.write_text(
            "case_id: DEMO-OCEAN-08\n"
            "output_contract:\n"
            "  mode: open\n",
            encoding="utf-8",
        )

        # Stage 1: inspect (read-only)
        ins = _run_cli(
            [
                "inspect",
                "--input-dir",
                str(in_dir),
                "--resources",
                str(res_yaml),
                "--work-dir",
                str(work_dir),
                "--dpi",
                "300",
            ]
        )
        assert Path(ins["digest_path"]).exists()
        assert Path(ins["starter_spec_path"]).exists()

        # Stage 2: build (native 16:9 PPTX + evidence_map.json)
        bld = _run_cli(
            [
                "build",
                "--spec",
                ins["starter_spec_path"],
                "--work-dir",
                str(work_dir),
                "--output-dir",
                str(out_dir),
                "--case-id",
                "DEMO-OCEAN-08",
            ]
        )
        assert Path(bld["deck_path"]).exists()
        assert Path(bld["evidence_map_path"]).exists()

        # Stage 3: audit (independent geometry/aspect/chart audit + bounded shrink + optional raster)
        aud = _run_cli(
            [
                "audit",
                "--deck",
                bld["deck_path"],
                "--work-dir",
                str(work_dir),
                "--evidence-map",
                bld["evidence_map_path"],
                "--case-id",
                "DEMO-OCEAN-08",
            ]
        )
        assert aud["status"] == "completed"
        assert aud["summary"]["hard_failure_count"] == 0

        # Stage 4: finalize (contract convergence & atomic result.json)
        fin = _run_cli(
            [
                "finalize",
                "--work-dir",
                str(work_dir),
                "--output-dir",
                str(out_dir),
                "--resources",
                str(res_yaml),
                "--case-id",
                "DEMO-OCEAN-08",
            ]
        )
        assert fin["status"] == "completed" and fin["contract_valid"] is True

        summary = {
            "demo_status": "passed",
            "paper_format": ins["source_type"],
            "pages": ins["page_count"],
            "figures_extracted": ins["figure_count"],
            "tables_extracted": ins["table_count"],
            "slides_built": bld["slide_count"],
            "evidence_claims": bld["evidence_summary"],
            "pacing_minutes": bld["pacing_summary"]["total_target_minutes"],
            "audit_summary": aud["summary"],
            "raster_available": aud["raster_audit"]["available"],
            "contract_valid": fin["contract_valid"],
        }
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
        return 0
    finally:
        shutil.rmtree(str(tmp_root), ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(run_demo())
