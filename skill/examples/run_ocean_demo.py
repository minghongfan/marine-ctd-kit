import sys; sys.dont_write_bytecode = True
"""End-to-end offline synthetic Marine Biogeochemistry & CTD Hydrography demo for sonar-slide-patch."""

import json
import subprocess
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import atomic_write_text, cleanup_tempdir, make_safe_tempdir
from core.contract import atomic_write_json, load_json_file
from selftest.ocean_fixtures import build_ocean_expedition_pptx
from tools.patch_sonar_deck import main as cli_main


def run_demo() -> int:
    """Run full inspect -> patch -> verify -> reproduce.py -> finalize closed loop in an isolated temp dir."""
    tmp = make_safe_tempdir(prefix="sonar_ocean_demo_")
    try:
        input_dir = tmp / "input"
        work_dir = tmp / "work"
        output_dir = tmp / "output"
        env_dir = input_dir / "environment"
        att_dir = input_dir / "attachments"
        env_dir.mkdir(parents=True, exist_ok=True)
        att_dir.mkdir(parents=True, exist_ok=True)

        # 1. Build synthetic 5-slide Marine CTD & Multibeam Sonar expedition deck
        deck_path = build_ocean_expedition_pptx(input_dir / "mariana_ctd_briefing.pptx")
        atomic_write_text(
            input_dir / "task.md",
            "# Mariana Trench Hadal CTD Patch Task\n\n"
            "- Update Slide 1 cross-run cruise tag from `CTD Cast 04` to `CTD Cast 07` without losing bold/italic/color, BCO-DMO hyperlink, or `<a:fld type=\"slidenum\">`.\n"
            "- Update Slide 2 backscatter & DO table values for station MT-01 and create speaker notes (Slide 2 has no notes slide).\n"
            "- Update Slide 3 trench salinity chart (`shape_id=6`) across multiple points in lockstep with embedded `TrenchCTD` workbook while preserving all 4 formula cells.\n"
            "- Delete superseded Slide 5 and append a new ROV Dive Synthesis slide.\n"
            "- Preserve Slide 4, all slideMasters, slideLayouts, and themes with strict SHA-256 zero-drift.\n",
        )
        atomic_write_text(
            att_dir / "ctd_cast07_delta.csv",
            "station,depth_m,backscatter_db,do_umol_kg,salinity_psu\n"
            "MT-01,4500,-67.8,158.9,34.71\n"
            "MT-03,8900,-74.5,148.0,34.76\n",
        )
        atomic_write_text(
            env_dir / "resources.yaml",
            "vessel: R/V Kilo Moana\n"
            "instrument: Sea-Bird SBE 911plus CTD\n"
            "sonar_system: Kongsberg EM122\n"
            "offline_mode: true\n",
        )
        atomic_write_json(
            input_dir / "case.json",
            {
                "case_id": "OCEAN-DEMO-Q09",
                "source_pptx": "mariana_ctd_briefing.pptx",
                "output_contract": {
                    "allowed_files": [
                        "mariana_ctd_patched.pptx",
                        "change_log.md",
                        "reproduce.py",
                        "contract_summary.json",
                    ],
                    "mandatory_keys": ["cruise_id", "formula_cells_preserved", "zero_drift_status"],
                },
            },
        )

        # 2. INSPECT (read-only reconnaissance, always exits 0)
        rc_ins = cli_main(
            ["inspect", "--input-dir", str(input_dir), "--work-dir", str(work_dir)]
        )
        assert rc_ins == 0, "inspect must exit 0"
        assert (work_dir / "patch_digest.md").exists(), "patch_digest.md missing"
        assert (work_dir / "patch.starter.json").exists(), "patch.starter.json missing"
        starter = load_json_file(work_dir / "patch.starter.json")
        assert len(starter["formula_protected_cells"]) == 4, "Expected 4 formula-protected cells"

        # 3. PLAN / SPEC
        patch_spec = {
            "case_id": "OCEAN-DEMO-Q09",
            "source_pptx": str(deck_path),
            "operations": [
                {
                    "op": "replace_text",
                    "slide_index": 1,
                    "shape_id": "3",
                    "old_text": "CTD Cast 04",
                    "new_text": "CTD Cast 07",
                },
                {
                    "op": "update_notes",
                    "slide_index": 1,
                    "mode": "append",
                    "text": "Updated for Cast 07 SBE 911plus post-cast QC.",
                },
                {
                    "op": "update_table_cell",
                    "slide_index": 2,
                    "shape_id": "4",
                    "row": 1,
                    "col": 2,
                    "expected_old": "-68.4",
                    "new_text": "-67.8",
                },
                {
                    "op": "update_table_cell",
                    "slide_index": 2,
                    "shape_id": "4",
                    "row": 1,
                    "col": 3,
                    "expected_old": "156.2",
                    "new_text": "158.9",
                },
                {
                    "op": "update_notes",
                    "slide_index": 2,
                    "mode": "replace",
                    "text": "Synthesized watchstander notes for MT-01 backscatter revision.",
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 0,
                    "point_index": 0,
                    "expected_old": 34.68,
                    "new_value": 34.71,
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "val",
                    "series_index": 0,
                    "point_index": 2,
                    "expected_old": "34.72",
                    "new_value": 34.76,
                },
                {
                    "op": "update_chart",
                    "slide_index": 3,
                    "shape_id": "6",
                    "target": "cat",
                    "series_index": 0,
                    "point_index": 0,
                    "new_value": "2050m",
                },
                {"op": "delete_slide", "slide_index": 5},
                {
                    "op": "add_slide",
                    "title": "ROV Jason II Dive Synthesis — Cast 07",
                    "body": [
                        "Bottom water dissolved oxygen increased to 158.9 umol/kg at MT-01.",
                        "Practical salinity at 6000m confirmed at 34.76 PSU with zero formula drift.",
                    ],
                    "notes": "Post-dive science party debriefing slide.",
                },
            ],
        }
        spec_path = work_dir / "patch_spec.json"
        atomic_write_json(spec_path, patch_spec)

        # 4. BUILD (PATCH)
        rc_patch = cli_main(["patch", "--spec", str(spec_path), "--work-dir", str(work_dir)])
        assert rc_patch == 0, "patch must exit 0"
        manifest = load_json_file(work_dir / "patch_manifest.json")
        assert len(manifest["versions"]) >= 9, "Expected incremental v0..vK snapshots"
        assert (work_dir / "versions" / "v0.pptx").exists(), "v0.pptx missing"
        assert (work_dir / "change_log.md").exists(), "change_log.md missing"
        assert (work_dir / "reproduce.py").exists(), "reproduce.py missing"

        # 5. VERIFY (independent reopened read-back + SHA-256 zero-drift)
        rc_ver = cli_main(["verify", "--work-dir", str(work_dir)])
        assert rc_ver == 0, "verify must exit 0"
        verify_rep = load_json_file(work_dir / "verify_report.json")
        assert verify_rep["passed"] is True
        assert verify_rep["zero_drift"]["passed"] is True
        assert verify_rep["formula_integrity"]["formula_cells_checked"] == 4

        # 6. REPRODUCE (execute deterministic reproduce.py in subprocess)
        proc_repro = subprocess.run(
            [sys.executable, "-B", str(work_dir / "reproduce.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_repro.returncode == 0, "reproduce.py failed: " + proc_repro.stderr + proc_repro.stdout
        repro_out = json.loads(proc_repro.stdout)
        assert repro_out["sha256_match"] is True, "reproduce.py must produce bit-identical SHA-256"
        assert repro_out["verify_passed"] is True

        # 7. FINALIZE (strict contract gate -> valid mapping)
        rc_blocked = cli_main(
            ["finalize", "--input-dir", str(input_dir), "--work-dir", str(work_dir), "--output-dir", str(output_dir)]
        )
        assert rc_blocked != 0, "Strict contract without --finalize-values must block"

        fv_path = work_dir / "contract_values.json"
        atomic_write_json(
            fv_path,
            {
                "case_id": "OCEAN-DEMO-Q09",
                "values": {
                    "cruise_id": "KM2607-MARIANA",
                    "formula_cells_preserved": 4,
                    "zero_drift_status": "PASS",
                },
                "file_mapping": {
                    "mariana_ctd_patched.pptx": "patched_pptx",
                    "change_log.md": "change_log",
                    "reproduce.py": "reproduce",
                    "contract_summary.json": "@contract_values",
                },
            },
        )
        rc_fin = cli_main(
            [
                "finalize",
                "--input-dir", str(input_dir),
                "--work-dir", str(work_dir),
                "--output-dir", str(output_dir),
                "--finalize-values", str(fv_path),
            ]
        )
        assert rc_fin == 0, "Valid finalize must exit 0"
        fin_rep = load_json_file(work_dir / "finalize_report.json")
        assert fin_rep["status"] == "completed"
        assert fin_rep["contract_valid"] is True
        assert sorted(p.name for p in output_dir.iterdir()) == [
            "change_log.md",
            "contract_summary.json",
            "mariana_ctd_patched.pptx",
            "reproduce.py",
        ]

        print(
            "OCEAN DEMO PASS: case="
            + fin_rep["case_id"]
            + " versions="
            + str(len(manifest["versions"]))
            + " sha256="
            + repro_out["reproduced_sha256"][:16]
            + " formula_cells_preserved=4 zero_drift=PASS"
        )
        return 0
    finally:
        cleanup_tempdir(tmp)


if __name__ == "__main__":
    sys.exit(run_demo())
