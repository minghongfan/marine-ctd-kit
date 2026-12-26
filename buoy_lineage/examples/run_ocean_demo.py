import sys; sys.dont_write_bytecode = True
"""End-to-end offline synthetic marine telemetry demo for buoy-table-scrub.

Generates temporary fixtures across 5 formats (UTF-8-BOM CSV, UTF-16 TSV,
GB18030 CSV, JSON, and SQLite), runs the complete CLI workflow:
  inspect -> scrub -> verify (double-run zero-drift replay) -> finalize
and cleans up all temporary directories cleanly, leaving 0 leftover files.
"""

import json
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List


_SKILL_ROOT = Path(__file__).resolve().parent.parent
_CLI_PATH = _SKILL_ROOT / "tools" / "scrub_buoy.py"


def _run_cli(args: List[str]) -> Dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-B", str(_CLI_PATH)] + args,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "CLI failed (rc=%d): %s\nSTDOUT: %s\nSTDERR: %s"
            % (proc.returncode, " ".join(args), proc.stdout, proc.stderr)
        )
    return json.loads(proc.stdout)


def _create_fixtures(input_dir: Path) -> Dict[str, Path]:
    att_dir = input_dir / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)

    # 1. UTF-8-BOM CSV (Argo BGC cast with true zeros, sentinels, duplicate PK, and outlier)
    p_bom = att_dir / "argo_bgc_utf8bom.csv"
    p_bom.write_bytes(
        b"\xef\xbb\xbf"
        + (
            "cast_id,pressure_dbar,temp_degc,salinity_psu,o2_ml_l\n"
            "ARGO-001,0.0,0.0,34.52,0.00\n"
            "ARGO-002,100.3,2.3,34.61,5.125\n"
            "ARGO-003,250.5,1.8,34.68,-999\n"
            "ARGO-003,250.5,1.8,34.68,-999\n"
            "ARGO-004,500.0,1.2,34.70,4.850\n"
            "ARGO-005,1000.0,0.9,34.72,4.610\n"
            "ARGO-006,2000.0,NA,48.90,4.400\n"
        ).encode("utf-8")
    )

    # 2. UTF-16 TSV (CTD rosette profile)
    p_u16 = att_dir / "ctd_profile_utf16.tsv"
    p_u16.write_bytes(
        (
            "cast_id\tpressure_dbar\tchl_mg_l\tcurrent_cm_s\n"
            "CTD-101\t5.0\t0.0001\t12.5\n"
            "CTD-102\t50.0\t0.0004\t0.0\n"
            "CTD-103\t150.0\t-99.9\t--\n"
        ).encode("utf-16")
    )

    # 3. GB18030 CSV (Deep-sea mooring telemetry with multibyte site remark)
    p_gb = att_dir / "mooring_log_gb18030.csv"
    p_gb.write_bytes(
        (
            "cast_id,mooring_remark,depth_km,o2_mmol_m3\n"
            "MOOR-01,Station-\u5357\u6d77\u6df1\u6d77,1.234,185.5\n"
            "MOOR-02,Station-\u897f\u592a\u5e73\u6d0b,2.500,-9999\n"
        ).encode("gb18030")
    )

    # 4. JSON nested record envelope (Benthic lander log)
    p_json = att_dir / "benthic_lander.json"
    p_json.write_text(
        json.dumps(
            {
                "cruise": "HADAL-2026",
                "observations": [
                    {"cast_id": "BL-01", "pressure_dbar": 4000.5, "o2_umol_l": 162.4},
                    {"cast_id": "BL-02", "pressure_dbar": 4000.5, "o2_umol_l": None},
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 5. SQLite hydrography archive
    p_db = att_dir / "hydrography_archive.sqlite"
    conn = sqlite3.connect(str(p_db))
    conn.execute("CREATE TABLE bgc_casts (cast_id TEXT, pressure_dbar REAL, temp_degc REAL, o2_umol_l REAL)")
    conn.execute("INSERT INTO bgc_casts VALUES ('DB-01', 0.0, 0.0, 0.0)")
    conn.execute("INSERT INTO bgc_casts VALUES ('DB-02', 300.3, 4.15, 198.2)")
    conn.execute("INSERT INTO bgc_casts VALUES ('DB-03', NULL, -999.0, 175.0)")
    conn.commit()
    conn.close()

    # Case & task files
    (input_dir / "task.md").write_text(
        "# Demo Task: Scrub Multi-Format Marine Telemetry\n"
        "Convert sea pressure dbar to MPa, preserve true zeros, and verify zero-drift replay.\n",
        encoding="utf-8",
    )
    (input_dir / "case.json").write_text(
        json.dumps(
            {
                "case_id": "DEMO-MARINE-2026",
                "output_contract": {
                    "mode": "strict",
                    "allowed_files": ["argo_cleaned.csv", "argo_quality.csv", "demo_result.json"],
                    "required_files": ["argo_cleaned.csv", "argo_quality.csv", "demo_result.json"],
                    "required_keys": ["case_id", "fixtures_verified", "zero_drift_all"],
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return {
        "utf8bom_csv": p_bom,
        "utf16_tsv": p_u16,
        "gb18030_csv": p_gb,
        "json": p_json,
        "sqlite": p_db,
    }


def main() -> int:
    tmp = Path(tempfile.gettempdir()).resolve() / ("buoy_demo_" + secrets.token_hex(6))
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        input_dir = tmp / "input"
        work_dir = tmp / "work"
        final_dir = tmp / "output"
        fixtures = _create_fixtures(input_dir)

        # Stage 1: inspect (read-only)
        ins = _run_cli(["inspect", "--input-dir", str(input_dir), "--work-dir", str(work_dir)])
        assert ins["status"] == "completed"
        assert len(ins["datasets"]) == 5, len(ins["datasets"])

        # Stage 2 & 3 & 4: scrub + verify (double-run zero-drift replay) across all 5 fixtures
        specs = {
            "utf8bom_csv": {
                "primary_key": ["cast_id"],
                "dedup_policy": "keep_first",
                "unit_conversions": {
                    "pressure_dbar": {"from": "dbar", "to": "MPa", "target_column": "pressure_mpa"},
                    "temp_degc": {"from": "degC", "to": "K", "target_column": "temp_k"},
                    "o2_ml_l": {"from": "mL/L", "to": "umol/L", "target_column": "o2_umol_l"},
                },
                "bounds": {"salinity_psu": {"min": "30", "max": "42"}},
            },
            "utf16_tsv": {
                "primary_key": ["cast_id"],
                "dedup_policy": "retain_with_flag",
                "unit_conversions": {
                    "chl_mg_l": {"from": "mg/L", "to": "ug/L", "target_column": "chl_ug_l"},
                    "current_cm_s": {"from": "cm/s", "to": "m/s", "target_column": "current_m_s"},
                },
            },
            "gb18030_csv": {
                "primary_key": ["cast_id"],
                "dedup_policy": "retain_with_flag",
                "unit_conversions": {
                    "depth_km": {"from": "km", "to": "m", "target_column": "depth_m"},
                    "o2_mmol_m3": {"from": "mmol/m3", "to": "umol/L", "target_column": "o2_umol_l"},
                },
            },
            "json": {
                "primary_key": ["cast_id"],
                "dedup_policy": "retain_with_flag",
                "unit_conversions": {
                    "pressure_dbar": {"from": "dbar", "to": "MPa", "target_column": "pressure_mpa"},
                },
            },
            "sqlite": {
                "table": "bgc_casts",
                "primary_key": ["cast_id"],
                "dedup_policy": "retain_with_flag",
                "unit_conversions": {
                    "pressure_dbar": {"from": "dbar", "to": "MPa", "target_column": "pressure_mpa"},
                },
            },
        }

        verified_summary = {}  # type: Dict[str, Any]
        for label, src_path in fixtures.items():
            spec_path = work_dir / ("spec_" + label + ".json")
            spec_obj = dict(specs[label])
            spec_obj["source_path"] = str(src_path)
            spec_path.write_text(json.dumps(spec_obj, indent=2) + "\n", encoding="utf-8")

            build_dir = work_dir / ("build_" + label)
            scrub_rep = _run_cli(
                [
                    "scrub",
                    "--spec",
                    str(spec_path),
                    "--out-dir",
                    str(build_dir),
                    "--case-json",
                    str(input_dir / "case.json"),
                ]
            )
            ver_rep = _run_cli(
                [
                    "verify",
                    "--out-dir",
                    str(build_dir),
                    "--case-json",
                    str(input_dir / "case.json"),
                ]
            )
            assert ver_rep["verified"] is True, label
            assert ver_rep["zero_drift"] is True, label
            verified_summary[label] = {
                "encoding": scrub_rep["source_encoding"],
                "rows_in": scrub_rep["rows_in"],
                "rows_cleaned": scrub_rep["rows_cleaned"],
                "zero_drift": ver_rep["zero_drift"],
                "cleaned_sha256": ver_rep["primary_sha256"]["cleaned.csv"][:16],
            }

        # Stage 5: finalize under strict output_contract
        fv_path = work_dir / "contract_values.json"
        fv_path.write_text(
            json.dumps(
                {
                    "case_id": "DEMO-MARINE-2026",
                    "fixtures_verified": 5,
                    "zero_drift_all": True,
                    "manifest_filename": "demo_result.json",
                    "file_mappings": {
                        "argo_cleaned.csv": "cleaned.csv",
                        "argo_quality.csv": "row_quality.csv",
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        fin = _run_cli(
            [
                "finalize",
                "--out-dir",
                str(final_dir),
                "--work-dir",
                str(work_dir / "build_utf8bom_csv"),
                "--case-json",
                str(input_dir / "case.json"),
                "--finalize-values",
                str(fv_path),
            ]
        )
        assert fin["status"] == "completed"
        assert fin["output_contract"]["contract_valid"] is True

        print(
            json.dumps(
                {
                    "demo_status": "passed",
                    "fixtures_verified": verified_summary,
                    "final_status": fin["status"],
                    "contract_valid": fin["output_contract"]["contract_valid"],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
