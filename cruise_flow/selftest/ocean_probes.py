import sys; sys.dont_write_bytecode = True
"""Offline synthetic 6-probe adversarial fault-injection suite for cruise-multi-flow."""

import csv
import io
import json
import os
import sqlite3
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import ContractValidationError, finalize_contract_outputs
from core.ingest_join import (
    JoinCardinalityError,
    TableData,
    clean_and_audit_table,
    join_two_tables,
    open_sqlite_readonly,
)
from core.io_safety import (
    PathSafetyError,
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    make_temp_dir,
    read_text_multi_encoding,
    safe_resolve_within,
    sha256_file,
)
from core.report_hydrate import run_independent_audit
from tools import cruise_flow


def _build_synthetic_expedition(input_dir: Path, strict_contract: bool = False) -> Path:
    """Create a realistic Pacific/Kuroshio/Southern Ocean CSV + TSV + SQLite cruise fixture."""
    input_dir.mkdir(parents=True, exist_ok=True)

    # 1. Station metadata CSV (UTF-8-SIG with BOM).
    stations_lines = [
        "station_id,ocean_basin,transect,latitude,longitude",
        "STN-K01,Kuroshio,KR-North,31.20,136.40",
        "STN-K02,Kuroshio,KR-North,32.10,137.10",
        "STN-K03,Kuroshio,KR-North,33.05,138.00",
        "STN-K04,Kuroshio,KR-South,29.80,135.20",
        "STN-P01,NorthPacific,NP-Line,42.50,-152.30",
        "STN-P02,NorthPacific,NP-Line,43.80,-151.10",
        "STN-P03,NorthPacific,NP-Line,44.90,-150.00",
        "STN-P04,NorthPacific,NP-Line,46.10,-148.80",
        "STN-S01,SouthernOcean,SO-SR3,-54.20,141.50",
        "STN-S02,SouthernOcean,SO-SR3,-56.40,141.80",
        "STN-S03,SouthernOcean,SO-SR3,-58.60,142.00",
        "STN-S04,SouthernOcean,SO-SR3,-60.10,142.30",
    ]
    (input_dir / "stations.csv").write_bytes(
        ("\ufeff" + "\n".join(stations_lines) + "\n").encode("utf-8")
    )

    # 2. CTD sensor summary SQLite archive (1:1 with stations).
    db_path = input_dir / "ctd_archive.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE ctd_casts ("
        "station_id TEXT PRIMARY KEY, "
        "surface_temp_c REAL, "
        "salinity_psu REAL, "
        "mixed_layer_m REAL)"
    )
    ctd_rows = [
        ("STN-K01", 21.4, 34.72, 42.0),
        ("STN-K02", 20.6, 34.68, 48.0),
        ("STN-K03", 19.8, 34.61, 52.0),
        ("STN-K04", 22.1, 34.78, 38.0),
        ("STN-P01", 10.8, 32.85, 76.0),
        ("STN-P02", 9.9, 32.78, 82.0),
        ("STN-P03", 9.1, 32.71, 88.0),
        ("STN-P04", 8.4, 32.65, 95.0),
        ("STN-S01", 2.9, 33.91, 134.0),
        ("STN-S02", 2.1, 33.98, 146.0),
        ("STN-S03", 1.2, 34.04, 158.0),
        ("STN-S04", 0.4, 34.12, 165.0),
    ]
    conn.executemany("INSERT INTO ctd_casts VALUES (?, ?, ?, ?)", ctd_rows)
    conn.commit()
    conn.close()

    # 3. Niskin bottle chemistry TSV (UTF-16 encoded, m:1 onto stations).
    # Includes true zero (0.0 nitrate in oligotrophic Kuroshio), sentinels (-999, BDL),
    # invalid numeric ('sensor_err'), one exact duplicate, and one extreme outlier.
    bottle_header = "bottle_id\tstation_id\tdepth_m\tdissolved_o2_umol\tnitrate_umol\tchlorophyll_ug_l"
    bottle_rows = [
        "B001\tSTN-K01\t10\t205.2\t0.0\t0.18",
        "B002\tSTN-K01\t200\t178.4\t8.4\t0.04",
        "B003\tSTN-K02\t20\t209.6\t0.2\t0.21",
        "B004\tSTN-K02\t180\t174.9\t9.1\t0.05",
        "B005\tSTN-K03\t15\t214.1\t0.6\t0.25",
        "B006\tSTN-K03\t220\t181.2\t-999\t0.03",
        "B007\tSTN-K04\t10\t201.5\t0.0\t0.15",
        "B008\tSTN-K04\t190\t172.0\t7.8\t0.04",
        "B009\tSTN-P01\t12\t268.3\t11.2\t0.72",
        "B010\tSTN-P01\t210\t221.4\t21.6\t0.08",
        "B011\tSTN-P02\t25\t274.8\t12.4\t0.79",
        "B012\tSTN-P02\t175\t226.1\tsensor_err\t0.09",
        "B013\tSTN-P03\t15\t280.2\t13.8\t0.85",
        "B014\tSTN-P03\t230\t230.5\t24.1\t0.07",
        "B015\tSTN-P04\t18\t285.9\t14.5\t0.92",
        "B016\tSTN-P04\t195\t234.8\t25.2\t0.06",
        "B017\tSTN-S01\t10\t328.4\t26.4\t0.54",
        "B018\tSTN-S01\t205\t291.2\t31.8\t0.04",
        "B019\tSTN-S02\t22\t336.1\t28.1\t0.49",
        "B020\tSTN-S02\t185\t298.5\t33.4\t0.03",
        "B021\tSTN-S03\t14\t345.0\t29.6\t0.44",
        "B022\tSTN-S03\t215\t305.4\t34.9\t0.02",
        "B023\tSTN-S04\t10\t354.2\t30.5\t0.39",
        "B024\tSTN-S04\t200\t311.8\tBDL\t0.02",
        # Exact duplicate of B023:
        "B023\tSTN-S04\t10\t354.2\t30.5\t0.39",
        # Extreme dissolved oxygen outlier spike:
        "B025\tSTN-K03\t15\t595.0\t1.1\t0.22",
    ]
    tsv_text = "\n".join([bottle_header] + bottle_rows) + "\n"
    (input_dir / "bottles.tsv").write_bytes(tsv_text.encode("utf-16"))

    # Environment resources.yaml inside input_dir/environment/
    env_dir = input_dir / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        env_dir / "resources.yaml",
        "expedition: RV-Meridian-2026\nregion: Pacific-Kuroshio-SouthernOcean\nmax_workers: 2\n",
    )

    case_obj = {
        "case_id": "OCEAN-Q04-PROBE-001",
        "title": "Trans-basin CTD and Niskin biogeochemistry reconciliation",
        "output_contract": (
            {
                "mode": "strict",
                "allowed_files": ["deliverable.json", "executive_summary.md"],
                "required_files": ["deliverable.json", "executive_summary.md"],
                "mandatory_keys": ["case_id", "reg_slope", "cleaned_data_sha256"],
            }
            if strict_contract
            else {"mode": "open"}
        ),
    }
    atomic_write_json(input_dir / "case.json", case_obj)
    atomic_write_text(
        input_dir / "task.md",
        "# Cruise Task\nReconcile stations, CTD casts, and Niskin bottle chemistry.\n",
    )

    spec_path = input_dir.parent / "probe_spec.json"
    spec = {
        "schema_version": "1.0",
        "case_id": "OCEAN-Q04-PROBE-001",
        "base_table": "bottles",
        "sources": [
            {"name": "bottles", "type": "tsv", "path": "bottles.tsv"},
            {"name": "stations", "type": "csv", "path": "stations.csv"},
            {"name": "ctd_casts", "type": "sqlite", "path": "ctd_archive.sqlite", "table": "ctd_casts"},
        ],
        "joins": [
            {"left": "bottles", "right": "stations", "on": ["station_id"], "how": "left", "expected_cardinality": "m:1"},
            {"left": "bottles", "right": "ctd_casts", "on": ["station_id"], "how": "left", "expected_cardinality": "m:1"},
        ],
        "cleaning": {
            "numeric_columns": [
                "depth_m", "dissolved_o2_umol", "nitrate_umol", "chlorophyll_ug_l",
                "latitude", "longitude", "surface_temp_c", "salinity_psu", "mixed_layer_m",
            ],
            "categorical_columns": ["bottle_id", "station_id", "ocean_basin", "transect"],
        },
        "analysis": {
            "group_column": "ocean_basin",
            "outcome_column": "dissolved_o2_umol",
            "regression_predictors": ["surface_temp_c", "depth_m"],
            "two_group_pair": ["Kuroshio", "SouthernOcean"],
            "correlation_pairs": [
                ["surface_temp_c", "dissolved_o2_umol"],
                ["nitrate_umol", "dissolved_o2_umol"],
            ],
        },
    }
    atomic_write_json(spec_path, spec)
    return spec_path


def probe_1_refuse_mm_cartesian_fanout() -> None:
    """Probe 1: Accidental m:m join must hard-refuse with JoinCardinalityError."""
    left = TableData(
        name="niskin_bottles", source_path="mem", source_type="csv", encoding="utf-8", delimiter=",",
        columns=["station_id", "bottle_id", "nitrate_umol"],
        rows=[
            {"station_id": "STN-K01", "bottle_id": "B1", "nitrate_umol": "1.2"},
            {"station_id": "STN-K01", "bottle_id": "B2", "nitrate_umol": "8.5"},
        ],
    )
    right = TableData(
        name="ctd_sensor_scans", source_path="mem", source_type="sqlite", encoding="sqlite", delimiter="",
        columns=["station_id", "scan_id", "temp_c"],
        rows=[
            {"station_id": "STN-K01", "scan_id": "S1", "temp_c": "21.4"},
            {"station_id": "STN-K01", "scan_id": "S2", "temp_c": "14.2"},
        ],
    )
    raised = False
    try:
        join_two_tables(left, right, keys=["station_id"], how="left")
    except JoinCardinalityError as exc:
        raised = exc.details.get("observed_cardinality") == "m:m"
    assert raised, "Expected JoinCardinalityError on m:m fan-out"


def probe_2_sqlite_readonly_authorizer_guard(tmp_root: Path) -> None:
    """Probe 2: SQLite read-only mode + authorizer blocks INSERT, DDL, ATTACH, and PRAGMA override."""
    db_path = tmp_root / "ctd_guard.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE ctd_casts (station_id TEXT, temp_c REAL)")
    conn.execute("INSERT INTO ctd_casts VALUES ('STN-01', 12.5)")
    conn.commit()
    conn.close()

    before_hash = sha256_file(db_path)
    ro = open_sqlite_readonly(db_path)
    try:
        assert ro.execute("SELECT COUNT(*) FROM ctd_casts").fetchone()[0] == 1
        blocked_statements = [
            "INSERT INTO ctd_casts VALUES ('STN-02', 9.0)",
            "CREATE TABLE rogue (x INT)",
            "DROP TABLE ctd_casts",
            "ATTACH DATABASE ':memory:' AS leak",
            "PRAGMA query_only = OFF",
        ]
        for stmt in blocked_statements:
            denied = False
            try:
                ro.execute(stmt)
            except sqlite3.DatabaseError:
                denied = True
            assert denied, "SQLite statement was not blocked: %s" % stmt
    finally:
        ro.close()
    assert sha256_file(db_path) == before_hash, "SQLite file mutated under read-only mode"


def probe_3_encoding_no_zero_fill_and_4_ledgers(tmp_root: Path) -> None:
    """Probe 3: UTF-16/GB18030/UTF-8-SIG decoding + no-zero-fill + true zero preserved + 4 ledgers."""
    gb_path = tmp_root / "gb_notes.csv"
    # Valid GB18030 payload including extended byte sequence in station note.
    gb_text = "station_id,note,nitrate_umol\nSTN-1,Kuroshio\u00b0N,0.0\nSTN-2,Pacific,-999\nSTN-3,Southern,bad_num\nSTN-1,Kuroshio\u00b0N,0.0\nSTN-4,Deep,1.1\nSTN-5,Deep,1.2\nSTN-6,Deep,1.3\nSTN-7,Spike,420.0\n"
    gb_path.write_bytes(gb_text.encode("gb18030"))
    decoded, enc = read_text_multi_encoding(gb_path)
    assert enc == "gb18030", "Expected gb18030 decoding, got %r" % enc
    rows = list(csv.DictReader(io.StringIO(decoded)))
    tbl = TableData("gb_notes", str(gb_path), "csv", enc, ",", ["station_id", "note", "nitrate_umol"], rows)
    out_dir = tmp_root / "clean_out"
    summary = clean_and_audit_table(
        tbl, out_dir, numeric_columns=["nitrate_umol"], categorical_columns=["station_id", "note"]
    )
    cleaned_rows = list(csv.DictReader(io.StringIO((out_dir / "cleaned.csv").read_text(encoding="utf-8"))))
    assert cleaned_rows[0]["nitrate_umol"] == "0.0", "True zero was not preserved"
    assert cleaned_rows[1]["nitrate_umol"] == "", "Sentinel -999 was zero-filled or retained"
    assert cleaned_rows[2]["nitrate_umol"] == "", "Invalid numeric was zero-filled or retained"
    assert summary["ledgers"]["missing"]["cells"] >= 1
    assert summary["ledgers"]["invalid_numeric"]["cells"] == 1
    assert summary["ledgers"]["exact_duplicate_group"]["groups"] == 1
    assert summary["ledgers"]["outlier"]["cells"] >= 1
    assert summary["total_true_zero_cells"] == 2


def probe_4_audit_catches_report_drift_and_placeholders(tmp_root: Path) -> None:
    """Probe 4: Independent 5-stage audit must catch tampered report numbers & unresolved placeholders."""
    in_dir = tmp_root / "p4_in"
    work_dir = tmp_root / "p4_work"
    out_dir = tmp_root / "p4_out"
    spec_path = _build_synthetic_expedition(in_dir, strict_contract=False)

    assert cruise_flow.main(["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)]) == 0
    assert cruise_flow.main([
        "run", "--input-dir", str(in_dir), "--spec", str(spec_path),
        "--work-dir", str(work_dir), "--output-dir", str(out_dir),
    ]) == 0
    clean_audit = run_independent_audit(work_dir, out_dir)
    assert clean_audit["passed"], "Clean baseline audit failed: %s" % clean_audit["failed_checks"]

    # Tamper a numeric metric inside report.md by hand.
    report_path = work_dir / "artifacts" / "report.md"
    orig_report = report_path.read_text(encoding="utf-8")
    reg = json.loads((work_dir / "artifacts" / "metrics_registry.json").read_text(encoding="utf-8"))
    orig_slope = reg["metrics"]["reg_slope"]["formatted"]
    tampered = orig_report.replace(orig_slope, "99.9999", 1)
    assert tampered != orig_report
    atomic_write_text(report_path, tampered)

    drift_audit = run_independent_audit(work_dir, out_dir)
    assert not drift_audit["passed"], "Audit failed to detect tampered number drift"
    failed_names = {c["check"] for c in drift_audit["failed_checks"]}
    assert "zero_report_vs_registry_drift" in failed_names

    # Inject an unresolved placeholder.
    atomic_write_text(report_path, orig_report + "\nUnresolved: {{ghost_metric}}\n")
    ph_audit = run_independent_audit(work_dir, out_dir)
    assert not ph_audit["passed"], "Audit failed to detect unresolved placeholder"
    ph_failed = {c["check"] for c in ph_audit["failed_checks"]}
    assert "zero_unresolved_placeholders" in ph_failed


def probe_5_strict_contract_refuses_mismatch_and_converges(tmp_root: Path) -> None:
    """Probe 5: Strict contract blocks wrong case_id / missing mandatory keys, succeeds on valid values."""
    in_dir = tmp_root / "p5_in"
    work_dir = tmp_root / "p5_work"
    out_dir = tmp_root / "p5_out"
    spec_path = _build_synthetic_expedition(in_dir, strict_contract=True)

    assert cruise_flow.main(["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)]) == 0
    assert cruise_flow.main([
        "run", "--input-dir", str(in_dir), "--spec", str(spec_path),
        "--work-dir", str(work_dir), "--output-dir", str(out_dir),
    ]) == 0
    run_sum = json.loads((work_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert run_sum["output_contract_check"]["needs_agent_mapping"] is True
    assert run_sum["output_contract_check"]["contract_valid"] is False
    assert list(out_dir.iterdir()) == [], "Strict mode polluted output_dir before finalize"

    assert cruise_flow.main(["audit", "--work-dir", str(work_dir), "--output-dir", str(out_dir)]) == 0

    reg = json.loads((work_dir / "artifacts" / "metrics_registry.json").read_text(encoding="utf-8"))
    # Case A: Wrong case_id refused.
    bad_id_path = work_dir / "bad_case_id.json"
    atomic_write_json(bad_id_path, {
        "case_id": "WRONG-CASE-ID",
        "reg_slope": reg["metrics"]["reg_slope"]["value"],
        "cleaned_data_sha256": reg["cleaned_data_sha256"],
    })
    refused_id = False
    try:
        finalize_contract_outputs(work_dir, out_dir, bad_id_path, in_dir)
    except ContractValidationError:
        refused_id = True
    assert refused_id, "Finalize accepted mismatched case_id"

    # Case B: Missing mandatory key refused.
    missing_key_path = work_dir / "missing_key.json"
    atomic_write_json(missing_key_path, {"case_id": "OCEAN-Q04-PROBE-001"})
    refused_key = False
    try:
        finalize_contract_outputs(work_dir, out_dir, missing_key_path, in_dir)
    except ContractValidationError:
        refused_key = True
    assert refused_key, "Finalize accepted missing mandatory keys"

    # Case C: Valid finalize_values converges cleanly and idempotently.
    good_path = work_dir / "contract_values.json"
    atomic_write_json(good_path, {
        "case_id": "OCEAN-Q04-PROBE-001",
        "reg_slope": reg["metrics"]["reg_slope"]["value"],
        "cleaned_data_sha256": reg["cleaned_data_sha256"],
    })
    res1 = finalize_contract_outputs(work_dir, out_dir, good_path, in_dir)
    res2 = finalize_contract_outputs(work_dir, out_dir, good_path, in_dir)
    assert res1["status"] == "completed"
    assert res1["output_contract_check"]["contract_valid"] is True
    assert res1["file_hashes"] == res2["file_hashes"]
    assert sorted(p.name for p in out_dir.iterdir()) == ["deliverable.json", "executive_summary.md"]


def probe_6_symlink_and_path_traversal_rejection(tmp_root: Path) -> None:
    """Probe 6: Reject path traversal escapes and symlinks cleanly."""
    sandbox = tmp_root / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    outside = tmp_root / "outside_secret.txt"
    atomic_write_text(outside, "restricted-telemetry\n")

    # Path traversal via ..
    escaped = False
    try:
        safe_resolve_within(sandbox, "../outside_secret.txt")
    except PathSafetyError:
        escaped = True
    assert escaped, "Path traversal escape was not rejected"

    # Null byte path injection.
    null_rejected = False
    try:
        safe_resolve_within(sandbox, "ok\x00evil.txt")
    except PathSafetyError:
        null_rejected = True
    assert null_rejected, "Null byte path was not rejected"

    # Symlink rejection (attempt real OS symlink; fallback to monkeypatched islink check if Windows lacks privilege).
    link_path = sandbox / "linked_secret.txt"
    created_symlink = False
    try:
        os.symlink(str(outside), str(link_path))
        created_symlink = True
    except OSError:
        created_symlink = False

    if created_symlink:
        sym_rejected = False
        try:
            safe_resolve_within(sandbox, "linked_secret.txt")
        except PathSafetyError:
            sym_rejected = True
        assert sym_rejected, "OS symlink inside sandbox was not rejected"
    else:
        real_islink = os.path.islink
        target_str = str(link_path)
        atomic_write_text(link_path, "dummy\n")
        os.path.islink = lambda p: (str(p) == target_str) or real_islink(p)
        try:
            sym_rejected = False
            try:
                safe_resolve_within(sandbox, "linked_secret.txt")
            except PathSafetyError:
                sym_rejected = True
            assert sym_rejected, "Simulated symlink inside sandbox was not rejected"
        finally:
            os.path.islink = real_islink


def main() -> int:
    tmp_root = make_temp_dir("cmf_probes_")
    passed = 0
    total = 6
    probes = [
        ("1. Refuse m:m Cartesian fan-out", lambda: probe_1_refuse_mm_cartesian_fanout()),
        ("2. SQLite read-only authorizer guard", lambda: probe_2_sqlite_readonly_authorizer_guard(tmp_root)),
        ("3. Multi-encoding + no-zero-fill + 4 quality ledgers", lambda: probe_3_encoding_no_zero_fill_and_4_ledgers(tmp_root)),
        ("4. Audit catches report drift & unresolved placeholders", lambda: probe_4_audit_catches_report_drift_and_placeholders(tmp_root)),
        ("5. Strict output_contract gates & idempotent finalize", lambda: probe_5_strict_contract_refuses_mismatch_and_converges(tmp_root)),
        ("6. Symlink & path traversal rejection", lambda: probe_6_symlink_and_path_traversal_rejection(tmp_root)),
    ]
    try:
        for label, fn in probes:
            fn()
            passed += 1
            print("[PASS] %s" % label)
    finally:
        cleanup_temp_dir(tmp_root)

    print("OCEAN PROBES: %d/%d passed" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
