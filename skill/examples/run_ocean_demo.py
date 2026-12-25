import sys; sys.dont_write_bytecode = True
"""End-to-end offline synthetic demo for bathymetry-deck-fit (zero leftover files)."""

import csv
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import atomic_write_json, atomic_write_text, cleanup_temp_dir, make_temp_dir
from core.slide_migrate import (
    create_marine_template_pptx,
    create_synthetic_png,
    create_synthetic_source_deck,
)


def _run_cli(script_rel: str, args: List[str]) -> Dict[str, Any]:
    cmd = [sys.executable, "-B", str(SKILL_ROOT / script_rel)] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            "Command failed (rc=%d): %s\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.returncode, " ".join(cmd), proc.stdout, proc.stderr)
        )
    return json.loads(proc.stdout)


def run_demo() -> Dict[str, Any]:
    """Run full inspect -> build -> audit -> finalize pipeline in an isolated temp dir."""
    tmp = make_temp_dir("ocean_demo_")
    try:
        inbox_dir = tmp / "inbox"
        env_dir = inbox_dir / "environment"
        assets_dir = inbox_dir / "assets"
        work_dir = tmp / "work"
        out_dir = tmp / "output"
        for d in (inbox_dir, env_dir, assets_dir, work_dir, out_dir):
            d.mkdir(parents=True, exist_ok=True)

        template_pptx = inbox_dir / "ocean_observatory_template.pptx"
        source_pptx = inbox_dir / "starting_expedition_deck.pptx"
        swath_png = assets_dir / "challenger_deep_swath.png"
        ctd_csv = assets_dir / "ctd_hydrography_stations.csv"

        create_marine_template_pptx(template_pptx)
        create_synthetic_source_deck(source_pptx)
        create_synthetic_png(swath_png, width=960, height=480)

        with open(str(ctd_csv), "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Station", "Depth_m", "Temp_C", "Salinity_PSU", "O2_umol_kg"])
            writer.writerow(["MT-01", "1000", "4.32", "34.54", "74.1"])
            writer.writerow(["MT-02", "4500", "1.48", "34.69", "156.8"])
            writer.writerow(["MT-03", "8200", "1.94", "34.70", "158.4"])
            writer.writerow(["MT-04", "10890", "2.46", "34.70", "157.9"])

        case_id = "MARIANA-HYD-2026-01"
        case_json = inbox_dir / "case.json"
        atomic_write_json(
            case_json,
            {
                "case_id": case_id,
                "expedition": "Challenger Deep Hadal Hydrography Survey",
                "footer_requested": False,
                "output_contract": {
                    "mode": "strict",
                    "allowed_files": ["expedition_fitted_deck.pptx"],
                },
            },
        )

        task_md = inbox_dir / "task.md"
        atomic_write_text(
            task_md,
            (
                "# Mariana Trench Bathymetry Deck Adaptation\n\n"
                "Adapt the starting CTD expedition slides and paper assets onto the\n"
                "institutional light+dark marine observatory template.\n"
                "Do not add footers. Preserve all masters, layouts, and themes verbatim.\n"
            ),
        )

        resources_yaml = env_dir / "resources.yaml"
        atomic_write_text(
            resources_yaml,
            (
                "dataset: mariana_ctd_2026\n"
                "output_contract:\n"
                "  mode: strict\n"
                "  allowed_files:\n"
                "    - expedition_fitted_deck.pptx\n"
            ),
        )

        # Step 1: Read-only inspect
        inspect_res = _run_cli(
            "tools/fit_bathymetry_deck.py",
            [
                "inspect",
                "--template", str(template_pptx),
                "--work-dir", str(work_dir),
                "--source-deck", str(source_pptx),
                "--assets-dir", str(assets_dir),
                "--workspace-dir", str(tmp),
                "--input-dir", str(inbox_dir),
            ],
        )
        assert (work_dir / "fit_digest.md").is_file()
        assert (work_dir / "fit.starter.json").is_file()
        assert inspect_res["context"]["resources_found"] is True

        # Step 2: Refine starter spec with light+dark slides, long+short titles, untitled figure, table
        starter = json.loads((work_dir / "fit.starter.json").read_text(encoding="utf-8"))
        spec: Dict[str, Any] = {
            "schema_version": "1.0",
            "case_id": case_id,
            "template_path": str(template_pptx),
            "footer": {"enabled": False, "text": ""},
            "output_contract": starter["output_contract"],
            "slides": [
                {
                    "slide_number": 1,
                    "role": "cover",
                    "layout_index": 0,
                    "title": "Mariana Trench Bathymetry and CTD Hydrography Brief (%s)" % case_id,
                    "subtitle": "Challenger Deep Multibeam Swath and Water-Column Profiles",
                },
                {
                    "slide_number": 2,
                    "role": "content",
                    "layout_index": 1,
                    "title": (
                        "Full-Ocean-Depth Multibeam Bathymetry Calibration and "
                        "Biogeochemical Water-Column Hydrography Transect Across "
                        "the Southern Mariana Forearc and Challenger Deep Basin"
                    ),
                    "source_items": [
                        "Sea-Bird 911plus CTD rosette profiling from 1,000 m to 10,890 m",
                        "Continuous dissolved oxygen optode and transmissometer drift checks",
                        "Winkler titration and dissolved silicate laboratory intercalibration",
                    ],
                    "bullets": [
                        "Sea-Bird 911plus CTD rosette profiling from 1,000 m to 10,890 m",
                        "Continuous dissolved oxygen optode and transmissometer drift checks",
                        "Winkler titration and dissolved silicate laboratory intercalibration",
                    ],
                },
                {
                    "slide_number": 3,
                    "role": "content",
                    "layout_index": 2,
                    "title": "Abyssal Sensor Array",
                    "text_color": "#0C2138",
                    "bullets": [
                        "Autonomous benthic lander acoustic release telemetry at 10,850 m",
                        "Deep-ocean conductivity stability verified against IAPSO standards",
                    ],
                },
                {
                    "slide_number": 4,
                    "role": "figure",
                    "layout_index": 8,
                    "title": "",
                    "image": {
                        "path": str(swath_png),
                        "caption": "Synthetic 12 kHz multibeam depth swath profile (960x480 px)",
                    },
                },
                {
                    "slide_number": 5,
                    "role": "table",
                    "layout_index": 1,
                    "title": "CTD Station Hydrography Table",
                    "table": {
                        "source_csv": str(ctd_csv),
                    },
                },
            ],
        }
        spec_path = work_dir / "fit_spec.json"
        atomic_write_json(spec_path, spec)

        # Step 3: Build fitted deck
        output_pptx = out_dir / "expedition_fitted_deck.pptx"
        build_res = _run_cli(
            "tools/fit_bathymetry_deck.py",
            [
                "build",
                "--template", str(template_pptx),
                "--spec", str(spec_path),
                "--output", str(output_pptx),
                "--work-dir", str(work_dir),
            ],
        )
        assert build_res["template_sha256_verified"] is True
        assert build_res["slide_count"] == 5

        # Step 4: Independent OOXML audit
        audit_report_path = work_dir / "audit_report.json"
        audit_res = _run_cli(
            "tools/audit_deck_ooxml.py",
            [
                "--template", str(template_pptx),
                "--output", str(output_pptx),
                "--spec", str(spec_path),
                "--case-json", str(case_json),
                "--report", str(audit_report_path),
            ],
        )
        assert audit_res["passed"] is True
        assert audit_res["violation_count"] == 0
        assert audit_res["checks"]["wcag_contrast"]["dark_slides"] == 2
        assert audit_res["checks"]["wcag_contrast"]["light_slides"] == 3

        # Step 5: Finalize Harbor contract
        finalize_vals_path = work_dir / "contract_values.json"
        atomic_write_json(
            finalize_vals_path,
            {
                "case_id": case_id,
                "status": "completed",
                "output_pptx": str(output_pptx),
                "audit_passed": True,
                "warnings": build_res.get("warnings", []),
            },
        )
        fin_res = _run_cli(
            "tools/fit_bathymetry_deck.py",
            [
                "finalize",
                "--finalize-values", str(finalize_vals_path),
                "--work-dir", str(work_dir),
                "--workspace-dir", str(tmp),
                "--input-dir", str(inbox_dir),
                "--audit-report", str(audit_report_path),
            ],
        )
        assert fin_res["converged"] is True
        assert fin_res["output_contract_check"]["contract_valid"] is True

        summary = {
            "demo_status": "passed",
            "slides_built": build_res["slide_count"],
            "preserved_template_parts": build_res["preserved_template_parts"],
            "audit_passed": audit_res["passed"],
            "audit_violations": audit_res["violation_count"],
            "light_slides_audited": audit_res["checks"]["wcag_contrast"]["light_slides"],
            "dark_slides_audited": audit_res["checks"]["wcag_contrast"]["dark_slides"],
            "finalize_converged": fin_res["converged"],
            "warnings_count": len(fin_res["warnings"]),
        }
        return summary
    finally:
        cleanup_temp_dir(tmp)


def main() -> int:
    summary = run_demo()
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
