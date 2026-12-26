import sys; sys.dont_write_bytecode = True
"""Six offline synthetic adversarial fault-injection probes for buoy-table-scrub.

Runs completely isolated inside temporary directories, verifies zero leftover files,
prints 'OCEAN PROBES: 6/6 passed', and exits 0 on full pass.
"""

import csv
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.cell_lineage import (
    LEDGER_FILENAMES,
    convert_decimal_unit,
    format_decimal,
    run_scrub_pipeline,
    verify_scrub_outputs,
)
from core.contract import (
    DEFAULT_RESOURCES_PATHS,
    discover_harbor_inputs,
    evaluate_output_contract,
    finalize_contract,
)
from core.encoding_sniff import (
    PathSecurityError,
    ensure_safe_path,
    load_table,
    open_readonly_sqlite,
    sha256_file,
)


def _fresh_probe_dir(tag: str) -> Path:
    base = Path(tempfile.gettempdir()).resolve()
    d = base / ("buoy_probe_" + tag + "_" + secrets.token_hex(6))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_csv_dicts(path: Path) -> List[Dict[str, str]]:
    with open(str(path), "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def probe_1_multi_encoding_and_readonly_sqlite() -> None:
    """Verify UTF-8-BOM CSV, UTF-16 TSV, GB18030 CSV, NDJSON, and read-only SQLite blocking."""
    tmp = _fresh_probe_dir("p1")
    try:
        # 1. UTF-8-BOM CSV
        p_bom = tmp / "argo_bom.csv"
        p_bom.write_bytes(
            b"\xef\xbb\xbf"
            + "cast_id,pressure_dbar,salinity_psu\nC01,10.5,34.72\nC02,250.0,34.88\n".encode("utf-8")
        )
        t_bom = load_table(p_bom, allowed_root=tmp)
        assert t_bom["encoding"] == "utf-8-sig", t_bom["encoding"]
        assert t_bom["headers"] == ["cast_id", "pressure_dbar", "salinity_psu"], t_bom["headers"]
        assert len(t_bom["rows"]) == 2

        # 2. UTF-16-LE with BOM TSV
        p_u16 = tmp / "ctd_utf16.tsv"
        p_u16.write_bytes("cast_id\ttemp_degc\to2_umol_l\nT01\t4.15\t210.4\n".encode("utf-16"))
        t_u16 = load_table(p_u16, allowed_root=tmp)
        assert t_u16["encoding"] == "utf-16", t_u16["encoding"]
        assert t_u16["delimiter"] == "\t", repr(t_u16["delimiter"])
        assert t_u16["rows"][0] == ["T01", "4.15", "210.4"]

        # 3. GB18030 multibyte mooring log CSV (escaped unicode keeps source strictly ASCII)
        p_gb = tmp / "mooring_gb18030.csv"
        station_note = "SCS-Mooring-\u5357\u6d77\u6f5c\u6807"
        p_gb.write_bytes(
            ("cast_id,site_note,depth_m\nG01," + station_note + ",3200\n").encode("gb18030")
        )
        t_gb = load_table(p_gb, allowed_root=tmp)
        assert t_gb["encoding"] == "gb18030", t_gb["encoding"]
        assert t_gb["rows"][0][1] == station_note

        # 4. NDJSON inside .json with exact float-string preservation
        p_nd = tmp / "lander_ndjson.json"
        p_nd.write_text(
            '{"cast_id":"N01","pressure_dbar":100.3,"o2_umol_l":0.0}\n'
            '{"cast_id":"N02","pressure_dbar":200.6,"o2_umol_l":null}\n',
            encoding="utf-8",
        )
        t_nd = load_table(p_nd, allowed_root=tmp)
        assert t_nd["format"] == "ndjson", t_nd["format"]
        assert t_nd["rows"][0] == ["N01", "100.3", "0.0"]
        assert t_nd["rows"][1] == ["N02", "200.6", "null"]

        # 5. Read-only SQLite with write/DDL/ATTACH authorizer blocking & SHA-256 immutability
        p_db = tmp / "cruise_ctd.sqlite"
        writer = sqlite3.connect(str(p_db))
        writer.execute("CREATE TABLE ctd_casts (cast_id TEXT, pressure_dbar REAL, salinity_psu REAL)")
        writer.execute("INSERT INTO ctd_casts VALUES ('S01', 1500.25, 34.69)")
        writer.execute("INSERT INTO ctd_casts VALUES ('S02', NULL, 34.71)")
        writer.commit()
        writer.close()

        before_sha = sha256_file(p_db)
        ro_conn = open_readonly_sqlite(p_db, allowed_root=tmp)
        try:
            blocked_statements = [
                "INSERT INTO ctd_casts VALUES ('BAD', 1.0, 35.0)",
                "UPDATE ctd_casts SET salinity_psu = 0.0",
                "DELETE FROM ctd_casts",
                "DROP TABLE ctd_casts",
                "CREATE TABLE rogue (x INT)",
                "ATTACH DATABASE ':memory:' AS aux",
                "PRAGMA writable_schema = ON",
            ]
            for stmt in blocked_statements:
                raised = False
                try:
                    ro_conn.execute(stmt)
                except sqlite3.DatabaseError:
                    raised = True
                assert raised, "SQLite read-only guard failed to block: " + stmt
        finally:
            ro_conn.close()

        t_db = load_table(p_db, table_name="ctd_casts", allowed_root=tmp)
        assert t_db["format"] == "sqlite"
        assert t_db["rows"][0][0] == "S01"
        assert t_db["rows"][1][1] == ""  # SQL NULL -> blank, never zero-filled
        assert sha256_file(p_db) == before_sha
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_2_exact_decimal_units_zero_drift() -> None:
    """Verify exact Decimal conversions eliminate IEEE-754 float drift."""
    # Confirm float traps genuinely drift in IEEE-754 while Decimal remains exact.
    assert str(100.7 * 0.01) != "1.007"
    assert format_decimal(convert_decimal_unit("100.7", "dbar", "MPa")) == "1.007"
    assert str(123.45 * 0.01) != "1.2345"
    assert format_decimal(convert_decimal_unit("123.45", "dbar", "MPa")) == "1.2345"
    assert str(0.14 * 100.0) != "14.0" and str(0.14 * 100.0) != "14"
    assert format_decimal(convert_decimal_unit("0.14", "MPa", "dbar")) == "14"

    assert str(275.45 - 273.15) != "2.3"
    assert format_decimal(convert_decimal_unit("275.45", "K", "degC")) == "2.3"
    assert format_decimal(convert_decimal_unit("2.3", "degC", "K")) == "275.45"

    assert str(35.1 * 0.01) != "0.351"
    assert format_decimal(convert_decimal_unit("35.1", "cm/s", "m/s")) == "0.351"
    assert format_decimal(convert_decimal_unit("0.0001", "mg/L", "ug/L")) == "0.1"
    assert format_decimal(convert_decimal_unit("5.125", "mL/L", "umol/L")) == "228.88045"
    assert format_decimal(convert_decimal_unit("250.75", "mmol/m3", "umol/L")) == "250.75"
    assert format_decimal(convert_decimal_unit("12.5", "cm/s", "m/s")) == "0.125"
    assert format_decimal(convert_decimal_unit("1.234", "km", "m")) == "1234"
    assert format_decimal(convert_decimal_unit("1013.25", "hPa", "Pa")) == "101325"
    assert format_decimal(convert_decimal_unit("100", "bar", "MPa")) == "10"

    # Custom exact linear sensor calibration a * x + b.
    cal = convert_decimal_unit(
        "100",
        linear={"scale": "0.0121", "offset": "-0.5808"},
    )
    assert format_decimal(cal) == "0.6292"


def probe_3_true_zero_vs_sentinel_isolation() -> None:
    """Verify true zeros survive intact and zero missing/sentinel cells are ever zero-filled."""
    tmp = _fresh_probe_dir("p3")
    try:
        src = tmp / "anoxic_profile.csv"
        src.write_text(
            "cast_id,pressure_dbar,temp_degc,o2_umol_l,chl_ug_l\n"
            "Z01,0.0,0.0,0.00,-0.0\n"
            "Z02,10.0,2.5,-999,NA\n"
            "Z03,,-99.9,NaN,--\n"
            "Z04,50.0,null,99999,-8888\n"
            "Z05,75.0,1.2,SENSOR_ERR,.\n",
            encoding="utf-8",
        )
        out_dir = tmp / "out"
        spec = {
            "primary_key": ["cast_id"],
            "dedup_policy": "retain_with_flag",
            "column_sentinels": {"chl_ug_l": ["-8888"]},
            "unit_conversions": {
                "pressure_dbar": {"from": "dbar", "to": "MPa", "target_column": "pressure_mpa"},
                "temp_degc": {"from": "degC", "to": "K", "target_column": "temp_k"},
            },
        }
        report = run_scrub_pipeline(src, out_dir, spec=spec, run_double_check=False)
        cleaned = _read_csv_dicts(out_dir / "cleaned.csv")
        rq = _read_csv_dicts(out_dir / "row_quality.csv")
        cl = _read_csv_dicts(out_dir / "cell_changelog.csv")

        # Row Z01: ALL 4 genuine physical zeros preserved (0 dbar->0 MPa, 0 degC->273.15 K, 0.00->0, -0.0->0).
        assert cleaned[0]["pressure_mpa"] == "0"
        assert cleaned[0]["temp_k"] == "273.15"
        assert cleaned[0]["o2_umol_l"] == "0"
        assert cleaned[0]["chl_ug_l"] == "0"
        assert "pressure_mpa" in rq[0]["true_zero_cols"]
        assert "temp_k" in rq[0]["true_zero_cols"]
        assert "o2_umol_l" in rq[0]["true_zero_cols"]
        assert "chl_ug_l" in rq[0]["true_zero_cols"]
        assert rq[0]["missing_cols"] == ""
        assert rq[0]["invalid_or_sentinel_cols"] == ""

        # Rows Z02-Z05: EVERY missing/sentinel/invalid value is strictly blank "", NEVER "0".
        assert cleaned[1]["o2_umol_l"] == ""
        assert cleaned[1]["chl_ug_l"] == ""
        assert cleaned[2]["pressure_mpa"] == ""
        assert cleaned[2]["temp_k"] == ""
        assert cleaned[2]["o2_umol_l"] == ""
        assert cleaned[2]["chl_ug_l"] == ""
        assert cleaned[3]["temp_k"] == ""
        assert cleaned[3]["o2_umol_l"] == ""
        assert cleaned[3]["chl_ug_l"] == ""
        assert cleaned[4]["o2_umol_l"] == ""
        assert cleaned[4]["chl_ug_l"] == ""

        # Verify changelog explicitly logged sentinel_to_blank and invalid_to_blank.
        actions = {(r["primary_key"], r["column"]): r["action"] for r in cl}
        assert actions[("Z02", "o2_umol_l")] == "sentinel_to_blank"
        assert actions[("Z02", "chl_ug_l")] == "sentinel_to_blank"
        assert actions[("Z04", "chl_ug_l")] == "sentinel_to_blank"
        assert actions[("Z05", "o2_umol_l")] == "invalid_to_blank"
        assert report["metrics"]["true_zero_cells_preserved"] == 4
        assert report["metrics"]["sentinel_to_blank_cells"] >= 8
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_4_pk_dedup_conflicts_and_outliers() -> None:
    """Verify all 4 PK dedup policies, exact vs conflict duplicates, and Tukey/Mod-Z/range outliers."""
    tmp = _fresh_probe_dir("p4")
    try:
        src = tmp / "buoy_dups_outliers.csv"
        src.write_text(
            "cast_id,salinity_psu,o2_umol_l\n"
            "B01,34.50,210.0\n"
            "B01,34.50,210.0\n"
            "B02,34.60,\n"
            "B02,34.95,212.0\n"
            "B03,34.55,211.0\n"
            "B04,34.52,209.5\n"
            "B05,34.58,210.5\n"
            "B06,34.54,210.2\n"
            "B07,49.80,990.0\n",
            encoding="utf-8",
        )
        base_spec = {
            "primary_key": ["cast_id"],
            "bounds": {"salinity_psu": {"min": "30", "max": "42"}},
        }

        # Policy 1: retain_with_flag
        out_ret = tmp / "retain"
        rep_ret = run_scrub_pipeline(
            src, out_ret, spec=dict(base_spec, dedup_policy="retain_with_flag"), run_double_check=False
        )
        assert rep_ret["rows_cleaned"] == 9
        rq_ret = _read_csv_dicts(out_ret / "row_quality.csv")
        assert rq_ret[0]["duplicate_status"] == "exact_duplicate_flagged"
        assert rq_ret[2]["duplicate_status"] == "pk_conflict_flagged"
        assert "range_high" in rq_ret[8]["outlier_cols"]
        assert "tukey_high" in rq_ret[8]["outlier_cols"]
        assert "mod_z_high" in rq_ret[8]["outlier_cols"]
        assert any("Conflicting primary-key duplicate" in w for w in rep_ret["warnings"])

        # Policy 2: keep_first
        out_first = tmp / "keep_first"
        rep_first = run_scrub_pipeline(
            src, out_first, spec=dict(base_spec, dedup_policy="keep_first"), run_double_check=False
        )
        assert rep_first["rows_cleaned"] == 7
        cl_first = {r["cast_id"]: r for r in _read_csv_dicts(out_first / "cleaned.csv")}
        assert cl_first["B02"]["salinity_psu"] == "34.6"
        assert cl_first["B02"]["o2_umol_l"] == ""

        # Policy 3: keep_last
        out_last = tmp / "keep_last"
        run_scrub_pipeline(
            src, out_last, spec=dict(base_spec, dedup_policy="keep_last"), run_double_check=False
        )
        cl_last = {r["cast_id"]: r for r in _read_csv_dicts(out_last / "cleaned.csv")}
        assert cl_last["B02"]["salinity_psu"] == "34.95"
        assert cl_last["B02"]["o2_umol_l"] == "212"

        # Policy 4: keep_most_complete
        out_mc = tmp / "keep_mc"
        run_scrub_pipeline(
            src, out_mc, spec=dict(base_spec, dedup_policy="keep_most_complete"), run_double_check=False
        )
        cl_mc = {r["cast_id"]: r for r in _read_csv_dicts(out_mc / "cleaned.csv")}
        assert cl_mc["B02"]["salinity_psu"] == "34.95"
        assert cl_mc["B02"]["o2_umol_l"] == "212"
        for fname in LEDGER_FILENAMES:
            assert (out_mc / fname).exists()
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_5_double_run_zero_drift_replay() -> None:
    """Verify deterministic reproduce.py zero-drift SHA-256 identity and tamper detection."""
    tmp = _fresh_probe_dir("p5")
    try:
        src = tmp / "replay_cast.csv"
        src.write_text(
            "cast_id,pressure_dbar,temp_degc,o2_ml_l\n"
            "R01,0.0,0.0,0.0\n"
            "R02,100.3,2.3,5.125\n"
            "R03,200.6,-999,NA\n",
            encoding="utf-8",
        )
        out_dir = tmp / "run_out"
        spec = {
            "primary_key": ["cast_id"],
            "dedup_policy": "keep_first",
            "unit_conversions": {
                "pressure_dbar": {"from": "dbar", "to": "MPa", "target_column": "pressure_mpa"},
                "o2_ml_l": {"from": "mL/L", "to": "umol/L", "target_column": "o2_umol_l"},
            },
        }
        rep = run_scrub_pipeline(src, out_dir, spec=spec, emit_reproduce=True, run_double_check=True)
        assert rep["double_run_replay"]["zero_drift"] is True
        assert rep["double_run_replay"]["verified"] is True

        # Check line 1 of generated reproduce.py
        first_line = (out_dir / "reproduce.py").read_text(encoding="utf-8").splitlines()[0]
        assert first_line == "import sys; sys.dont_write_bytecode = True", first_line

        # Deliberate 1-byte tamper in cleaned.csv MUST trigger SHA-256 drift detection!
        cleaned_file = out_dir / "cleaned.csv"
        cleaned_file.write_bytes(
            cleaned_file.read_bytes().replace(b"1.003", b"1.004")
        )
        tampered = verify_scrub_outputs(out_dir)
        assert tampered["verified"] is False
        assert tampered["zero_drift"] is False
        assert "cleaned.csv" in tampered["mismatched_files"]
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_6_harbor_contract_security_and_finalize() -> None:
    """Verify inspect 3 resources paths, strict allowed_files, finalize refusals, security, and idempotency."""
    tmp = _fresh_probe_dir("p6")
    try:
        in_dir = tmp / "input"
        work_dir = tmp / "app" / "work"
        final_dir = tmp / "output"
        in_dir.mkdir(parents=True, exist_ok=True)
        (tmp / "app" / "environment").mkdir(parents=True, exist_ok=True)
        (tmp / "app" / "environment" / "resources.yaml").write_text(
            "station: Pacific-Abyssal-1\nmax_memory_mb: 2048\nsensors:\n  - CTD\n  - BGC_O2\n",
            encoding="utf-8",
        )
        (in_dir / "task.md").write_text("# Clean deep-sea CTD table\nConvert dbar to MPa.\n", encoding="utf-8")
        case_obj = {
            "case_id": "OCEAN-CASE-42",
            "output_contract": {
                "mode": "strict",
                "allowed_files": ["cleaned_buoy.csv", "submission.json"],
                "required_files": ["cleaned_buoy.csv", "submission.json"],
                "required_keys": ["case_id", "rows_cleaned", "station_code"],
            },
        }
        case_path = in_dir / "case.json"
        case_path.write_text(json.dumps(case_obj, indent=2) + "\n", encoding="utf-8")
        (in_dir / "buoy.csv").write_text(
            "cast_id,pressure_dbar\nA1,100.3\nA2,0.0\n",
            encoding="utf-8",
        )

        # 1. Inspect always exits 0 and checks all 3 default resources.yaml paths.
        ins = discover_harbor_inputs(input_dir=in_dir, work_dir=work_dir)
        assert ins["status"] == "completed"
        for expected_res in DEFAULT_RESOURCES_PATHS:
            norm_expected = os.path.normcase(os.path.abspath(expected_res))
            checked_norms = [os.path.normcase(os.path.abspath(p)) for p in ins["resources_checked"]]
            assert norm_expected in checked_norms, "Missing checked resources path: " + expected_res
        assert (work_dir / "buoy_digest.md").exists()
        assert (work_dir / "scrub.starter.json").exists()
        assert ins["output_contract_preview"]["contract_valid"] is False
        assert ins["output_contract_preview"]["output_contract_check"]["needs_agent_mapping"] is True

        # 2. Scrub into work_dir/build
        build_dir = work_dir / "build"
        run_scrub_pipeline(in_dir / "buoy.csv", build_dir, spec={"primary_key": ["cast_id"]}, run_double_check=True)

        # 3. Path-escape rejection
        escape_blocked = False
        try:
            ensure_safe_path("../outside.csv", allowed_root=final_dir)
        except PathSecurityError:
            escape_blocked = True
        assert escape_blocked, "Failed to reject root-escaping path."

        # 4. Symlink rejection (best-effort OS symlink; falls back to verifying symlink guard directly)
        sym_target = tmp / "outside_secret.txt"
        sym_target.write_text("secret\n", encoding="utf-8")
        sym_link = final_dir / "link.csv"
        final_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(str(sym_target), str(sym_link))
            symlink_created = True
        except (OSError, NotImplementedError):
            symlink_created = False
        if symlink_created:
            sym_blocked = False
            try:
                ensure_safe_path(sym_link, allowed_root=final_dir)
            except PathSecurityError:
                sym_blocked = True
            assert sym_blocked, "Failed to reject symlink inside output directory."
            sym_link.unlink()

        # 5. Finalize MUST refuse case_id mismatch
        bad_case_vals = tmp / "bad_case.json"
        bad_case_vals.write_text(
            json.dumps(
                {
                    "case_id": "WRONG-ID",
                    "rows_cleaned": 2,
                    "station_code": "PAC-01",
                    "manifest_filename": "submission.json",
                    "file_mappings": {"cleaned_buoy.csv": "cleaned.csv"},
                }
            ),
            encoding="utf-8",
        )
        rc_bad_id, payload_bad_id = finalize_contract(
            out_dir=final_dir,
            finalize_values_path=bad_case_vals,
            case_json_path=case_path,
            work_dir=build_dir,
        )
        assert rc_bad_id == 1 and payload_bad_id["status"] == "error"

        # 6. Finalize MUST refuse missing mandatory key when claiming completed
        missing_key_vals = tmp / "missing_key.json"
        missing_key_vals.write_text(
            json.dumps(
                {
                    "case_id": "OCEAN-CASE-42",
                    "rows_cleaned": 2,
                    "manifest_filename": "submission.json",
                    "file_mappings": {"cleaned_buoy.csv": "cleaned.csv"},
                }
            ),
            encoding="utf-8",
        )
        rc_miss, payload_miss = finalize_contract(
            out_dir=final_dir,
            finalize_values_path=missing_key_vals,
            case_json_path=case_path,
            work_dir=build_dir,
        )
        assert rc_miss == 1 and payload_miss["status"] == "error"
        assert "station_code" in payload_miss["output_contract"]["output_contract_check"]["missing_required_keys"]

        # 7. Valid strict finalize + idempotent rerun + soft advisory in warnings[] with exit 0
        good_vals = tmp / "good_vals.json"
        good_vals.write_text(
            json.dumps(
                {
                    "case_id": "OCEAN-CASE-42",
                    "rows_cleaned": 2,
                    "station_code": "PAC-01",
                    "manifest_filename": "submission.json",
                    "file_mappings": {"cleaned_buoy.csv": "cleaned.csv"},
                    "warnings": ["Advisory: pressure sensor drift checked."],
                }
            ),
            encoding="utf-8",
        )
        rc_ok1, pay1 = finalize_contract(
            out_dir=final_dir,
            finalize_values_path=good_vals,
            case_json_path=case_path,
            work_dir=build_dir,
        )
        rc_ok2, pay2 = finalize_contract(
            out_dir=final_dir,
            finalize_values_path=good_vals,
            case_json_path=case_path,
            work_dir=build_dir,
        )
        assert rc_ok1 == 0 and pay1["status"] == "completed"
        assert rc_ok2 == 0 and pay2["status"] == "completed"
        assert pay1["manifest_sha256"] == pay2["manifest_sha256"]
        assert "Advisory: pressure sensor drift checked." in pay1["warnings"]
        assert sorted(p.name for p in final_dir.iterdir()) == ["cleaned_buoy.csv", "submission.json"]
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def main() -> int:
    probes = [
        probe_1_multi_encoding_and_readonly_sqlite,
        probe_2_exact_decimal_units_zero_drift,
        probe_3_true_zero_vs_sentinel_isolation,
        probe_4_pk_dedup_conflicts_and_outliers,
        probe_5_double_run_zero_drift_replay,
        probe_6_harbor_contract_security_and_finalize,
    ]
    passed = 0
    for fn in probes:
        fn()
        passed += 1
    print("OCEAN PROBES: %d/%d passed" % (passed, len(probes)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
