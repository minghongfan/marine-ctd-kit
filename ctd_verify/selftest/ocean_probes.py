import sys; sys.dont_write_bytecode = True
"""Six offline adversarial fault-injection probes for ctd-stat-verify."""

import csv
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Dict, List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_sqlite import (
    PathSecurityError,
    SqliteSecurityError,
    atomic_write_json,
    atomic_write_text,
    ensure_safe_path,
    execute_readonly_sqlite_query,
    make_temp_dir,
)
from core.quality_ledgers import DeriveSecurityError, clean_and_build_ledgers
from tools.reverify_ctd import reverify_run

RUN_CLI = SKILL_ROOT / "tools" / "run_ctd_stats.py"
REVERIFY_CLI = SKILL_ROOT / "tools" / "reverify_ctd.py"


def _run_py(script: Path, argv: List[str]) -> Tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(script)] + argv,
        capture_output=True,
        text=True,
        cwd=str(SKILL_ROOT),
    )
    return proc.returncode, proc.stdout, proc.stderr


def _build_pacific_southern_rows() -> Tuple[List[str], List[Dict[str, str]]]:
    cols = [
        "cast_id",
        "basin_code",
        "basin_name",
        "depth_m",
        "oxygen_umol_kg",
        "oxygen_winkler_umol_kg",
        "salinity_psu",
        "theta_c",
        "chlorophyll_ug_l",
        "nitrate_umol_kg",
        "omega_arag",
        "hypoxia_flag",
        "upwelling_regime",
    ]
    rows: List[Dict[str, str]] = []
    # 3 ocean basins (integer coded 1, 2, 3), 18 casts per basin = 54 casts
    specs = [
        ("1", "North_Pacific", 188.0, 34.15, 7.2, 0.42, 24.5, 1.45),
        ("2", "Southern_Ocean", 252.0, 34.68, 1.8, 0.85, 29.0, 1.18),
        ("3", "Equatorial_Pacific", 132.0, 34.88, 12.6, 0.62, 18.2, 2.05),
    ]
    cast_num = 1
    for bcode, bname, o2_base, sal_base, t_base, chl_base, no3_base, om_base in specs:
        for i in range(18):
            depth = 50.0 + (i % 6) * 280.0
            wave = math.sin(cast_num * 0.73)
            wave2 = math.cos(cast_num * 1.17)
            o2 = o2_base - 0.032 * depth + 11.5 * wave + 3.0 * wave2
            winkler = o2 + 2.4 + 1.2 * math.sin(cast_num * 1.9)
            sal = sal_base + 0.00025 * depth + 0.09 * wave2
            theta = max(0.4, t_base - 0.0045 * depth + 0.85 * wave)
            # Skewed positive chlorophyll-a in surface vs deep
            chl = max(0.03, chl_base * math.exp(-depth / 450.0) * (1.0 + 0.55 * abs(wave)))
            no3 = max(1.0, no3_base + 0.011 * depth - 0.055 * (o2 - o2_base) + 1.4 * wave2)
            omega = max(0.55, om_base - 0.00048 * depth + 0.14 * wave)
            hyp = "hypoxic" if o2 < 155.0 else "oxic"
            upw = "upwelling" if (bcode == "3" or i % 4 == 0) else "stratified"
            rows.append(
                {
                    "cast_id": "CTD_%03d" % cast_num,
                    "basin_code": bcode,
                    "basin_name": bname,
                    "depth_m": "%.1f" % depth,
                    "oxygen_umol_kg": "%.3f" % o2,
                    "oxygen_winkler_umol_kg": "%.3f" % winkler,
                    "salinity_psu": "%.4f" % sal,
                    "theta_c": "%.3f" % theta,
                    "chlorophyll_ug_l": "%.4f" % chl,
                    "nitrate_umol_kg": "%.3f" % no3,
                    "omega_arag": "%.3f" % omega,
                    "hypoxia_flag": hyp,
                    "upwelling_regime": upw,
                }
            )
            cast_num += 1
    return cols, rows


def probe_1_sqlite_readonly_injection() -> None:
    """Probe 1: Block SQLite writes, DDL, ATTACH, forbidden PRAGMAs, stacked SQL while allowing SELECT/WITH/schema PRAGMA."""
    tmp = make_temp_dir("ctd_probe1_")
    try:
        db = tmp / "pacific_ctd.sqlite"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE bottle_casts (cast_id TEXT, oxygen_umol_kg REAL, basin TEXT)")
        conn.execute("INSERT INTO bottle_casts VALUES ('C1', 214.5, 'Southern_Ocean')")
        conn.execute("INSERT INTO bottle_casts VALUES ('C2', 142.8, 'North_Pacific')")
        conn.commit()
        conn.close()

        # Legitimate SELECT, WITH CTE, and allowlisted PRAGMA table_info must succeed
        cols, rows = execute_readonly_sqlite_query(db, "SELECT cast_id, oxygen_umol_kg FROM bottle_casts ORDER BY cast_id")
        assert cols == ["cast_id", "oxygen_umol_kg"] and len(rows) == 2
        cols_cte, rows_cte = execute_readonly_sqlite_query(
            db, "WITH high_o2 AS (SELECT * FROM bottle_casts WHERE oxygen_umol_kg > 180) SELECT cast_id FROM high_o2"
        )
        assert cols_cte == ["cast_id"] and len(rows_cte) == 1
        pcols, prows = execute_readonly_sqlite_query(db, "PRAGMA table_info(bottle_casts)")
        assert len(prows) == 3

        # Adversarial injection attempts must ALL be blocked
        attacks = [
            "INSERT INTO bottle_casts VALUES ('X', 0.0, 'Injected')",
            "UPDATE bottle_casts SET oxygen_umol_kg = 0.0",
            "DELETE FROM bottle_casts",
            "DROP TABLE bottle_casts",
            "CREATE TABLE evil (x INT)",
            "ATTACH DATABASE ':memory:' AS evil_db",
            "PRAGMA journal_mode = WAL",
            "PRAGMA writable_schema = ON",
            "PRAGMA user_version",
            "SELECT * FROM bottle_casts; DROP TABLE bottle_casts",
        ]
        for bad_sql in attacks:
            blocked = False
            try:
                execute_readonly_sqlite_query(db, bad_sql)
            except SqliteSecurityError:
                blocked = True
            assert blocked, "SQLite attack was NOT blocked: %s" % bad_sql

        # Verify database remains untouched (still exactly 2 rows)
        _, rows_after = execute_readonly_sqlite_query(db, "SELECT * FROM bottle_casts")
        assert len(rows_after) == 2
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probe_2_ast_derive_injection_block() -> None:
    """Probe 2: Block code-injection expressions in AST-safe derive while permitting marine biogeochemistry formulas."""
    cols = ["oxygen_umol_kg", "salinity_psu", "depth_m"]
    raw_rows = [
        {"oxygen_umol_kg": "240.0", "salinity_psu": "34.5", "depth_m": "80"},
        {"oxygen_umol_kg": "160.0", "salinity_psu": "34.8", "depth_m": "600"},
        {"oxygen_umol_kg": "120.0", "salinity_psu": "34.9", "depth_m": "1800"},
    ]
    # Valid marine derived metrics must succeed
    valid_derives = [
        {"name": "o2_per_psu", "kind": "expr", "expr": "oxygen_umol_kg / (salinity_psu + 0.001)"},
        {"name": "o2_sal_ratio", "kind": "ratio", "numerator": "oxygen_umol_kg", "denominator": "salinity_psu"},
        {"name": "depth_zone", "kind": "bins", "source": "depth_m", "edges": [0, 200, 1000, 5000], "labels": ["epipelagic", "mesopelagic", "bathypelagic"]},
    ]
    res = clean_and_build_ledgers(cols, raw_rows, derive_specs=valid_derives)
    assert res["typed_rows"][0]["depth_zone"] == "epipelagic"
    assert res["typed_rows"][1]["depth_zone"] == "mesopelagic"
    assert res["typed_rows"][2]["depth_zone"] == "bathypelagic"
    assert abs(res["typed_rows"][0]["o2_sal_ratio"] - (240.0 / 34.5)) < 1e-6

    # Adversarial code-injection payloads must ALL be rejected
    exploits = [
        "__import__('os').system('echo pwn')",
        "(lambda x: x)(1)",
        "[x for x in range(5)]",
        "open('LICENSE.txt').read()",
        "().__class__.__mro__",
        "oxygen_umol_kg ** 500",
        "getattr(oxygen_umol_kg, '__class__')",
    ]
    for bad_expr in exploits:
        blocked = False
        try:
            clean_and_build_ledgers(cols, raw_rows, derive_specs=[{"name": "bad", "kind": "expr", "expr": bad_expr}])
        except DeriveSecurityError:
            blocked = True
        assert blocked, "Derive exploit was NOT blocked: %s" % bad_expr


def probe_3_missing_duplicate_outlier_and_tamper_detection() -> None:
    """Probe 3: Verify 4 separate quality ledgers, blank preservation, duplicate retention, and reverify tamper traps."""
    tmp = make_temp_dir("ctd_probe3_")
    try:
        inp, work, out = tmp / "input", tmp / "work", tmp / "output"
        inp.mkdir(); work.mkdir(); out.mkdir()
        cols, rows = _build_pacific_southern_rows()
        # Inject missing blank, NA string, invalid_numeric string, exact duplicate row, and extreme outlier
        rows[2]["oxygen_umol_kg"] = ""
        rows[3]["chlorophyll_ug_l"] = "NA"
        rows[4]["salinity_psu"] = "sensor_err"
        rows[5]["chlorophyll_ug_l"] = "95.4000"  # extreme anomaly
        rows.append(dict(rows[0]))  # exact duplicate bottle cast

        csv_path = inp / "southern_casts.csv"
        with open(str(csv_path), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        atomic_write_json(inp / "case.json", {"case_id": "probe3_dirty_ctd", "data_file": "southern_casts.csv"})
        plan = {
            "case_id": "probe3_dirty_ctd",
            "column_roles": {"basin_code": "categorical"},
            "questions": [
                {"id": "q_o2", "title": "O2 by basin", "method": "welch_t", "outcome": "oxygen_umol_kg", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]},
            ],
        }
        plan_path = work / "plan.json"
        atomic_write_json(plan_path, plan)

        rc, _, err = _run_py(RUN_CLI, ["run", "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out), "--plan", str(plan_path)])
        assert rc == 0, "run failed: %s" % err

        # Check cleaned.csv keeps blanks "" (not zero-filled) and retains all 55 rows including exact duplicate
        with open(str(out / "cleaned.csv"), "r", encoding="utf-8", newline="") as h:
            crows = list(csv.DictReader(h))
        assert len(crows) == len(rows) == 55
        assert crows[2]["oxygen_umol_kg"] == "", "Missing value was zero-filled!"
        assert crows[3]["chlorophyll_ug_l"] == "", "NA value was not kept blank!"
        assert crows[4]["salinity_psu"] == "", "Invalid numeric was not coerced to blank!"

        # Check row_quality.csv contains all 4 separate ledger types
        with open(str(out / "row_quality.csv"), "r", encoding="utf-8", newline="") as h:
            rq = list(csv.DictReader(h))
        ledgers_seen = {r["ledger"] for r in rq}
        for req_ledger in ("missing", "invalid_numeric", "exact_duplicate_group", "outlier"):
            assert req_ledger in ledgers_seen, "Missing ledger %s in row_quality.csv" % req_ledger

        # Reverify must pass cleanly before tampering
        rev_ok = reverify_run(inp, out, work)
        assert rev_ok["status"] == "pass", "Expected reverify pass: %s" % rev_ok["failures"]

        # Fault Injection A: Zero-fill a blank cell in cleaned.csv -> reverify MUST catch it
        orig_clean = (out / "cleaned.csv").read_text(encoding="utf-8")
        crows_tampered = [dict(r) for r in crows]
        crows_tampered[2]["oxygen_umol_kg"] = "0"
        with open(str(out / "cleaned.csv"), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=list(crows[0].keys()), lineterminator="\n")
            w.writeheader()
            w.writerows(crows_tampered)
        rev_zf = reverify_run(inp, out, work)
        assert rev_zf["status"] == "fail" and any("zero_fill_suspected=1" in f for f in rev_zf["failures"])

        # Fault Injection B: Drop duplicate row from cleaned.csv -> reverify MUST catch it
        with open(str(out / "cleaned.csv"), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=list(crows[0].keys()), lineterminator="\n")
            w.writeheader()
            w.writerows(crows[:-1])
        rev_dup = reverify_run(inp, out, work)
        assert rev_dup["status"] == "fail" and any("row_count_ok=False" in f for f in rev_dup["failures"])
        atomic_write_text(out / "cleaned.csv", orig_clean)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probe_4_svg_hash_and_report_tamper() -> None:
    """Probe 4: Inject tampered report p-value, corrupted SVG data_hash, and deleted row_independence -> reverify catches all 3."""
    tmp = make_temp_dir("ctd_probe4_")
    try:
        inp, work, out = tmp / "input", tmp / "work", tmp / "output"
        inp.mkdir(); work.mkdir(); out.mkdir()
        cols, rows = _build_pacific_southern_rows()
        csv_path = inp / "casts.csv"
        with open(str(csv_path), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        atomic_write_json(inp / "case.json", {"case_id": "probe4_tamper", "data_file": "casts.csv"})
        plan_path = work / "plan.json"
        atomic_write_json(
            plan_path,
            {
                "case_id": "probe4_tamper",
                "questions": [
                    {"id": "q_t1", "title": "O2 North Pacific vs Southern Ocean", "method": "welch_t", "outcome": "oxygen_umol_kg", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]},
                ],
            },
        )
        rc, _, err = _run_py(RUN_CLI, ["run", "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out), "--plan", str(plan_path)])
        assert rc == 0, err
        assert reverify_run(inp, out, work)["status"] == "pass"

        # Tamper 1: report.md p-value
        rep_p = out / "report.md"
        orig_rep = rep_p.read_text(encoding="utf-8")
        tampered_rep = re.sub(r"(\|\s*`q_t1`\s*\|[^|]+\|[^|]+\|[^|]+\|\s*)([^|]+?)(\s*\|)", r"\g<1>0.987654\g<3>", orig_rep, count=1)
        atomic_write_text(rep_p, tampered_rep)
        rev1 = reverify_run(inp, out, work)
        assert rev1["status"] == "fail" and any("report_numerical_consistency" in f for f in rev1["failures"])
        atomic_write_text(rep_p, orig_rep)

        # Tamper 2: SVG data_hash
        svg_file = next((out / "figures").glob("*.svg"))
        orig_svg = svg_file.read_text(encoding="utf-8")
        atomic_write_text(svg_file, re.sub(r"[0-9a-f]{64}", "0" * 64, orig_svg))
        rev2 = reverify_run(inp, out, work)
        assert rev2["status"] == "fail" and any("svg_data_hashes" in f for f in rev2["failures"])
        atomic_write_text(svg_file, orig_svg)

        # Tamper 3: assumptions.json row_independence
        assump_p = out / "assumptions.json"
        orig_assump = json.loads(assump_p.read_text(encoding="utf-8"))
        bad_assump = dict(orig_assump)
        bad_assump["row_independence"] = "assumed_independent"
        atomic_write_json(assump_p, bad_assump)
        rev3 = reverify_run(inp, out, work)
        assert rev3["status"] == "fail" and any("assumptions_row_independence" in f for f in rev3["failures"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probe_5_harbor_contract_strict_finalize_and_path_escape() -> None:
    """Probe 5: Test strict allowed_files, unmapped custom keys, finalize refusal guards, idempotent rerun, and path escape."""
    tmp = make_temp_dir("ctd_probe5_")
    try:
        inp, work, out = tmp / "input", tmp / "work", tmp / "output"
        inp.mkdir(); work.mkdir(); out.mkdir()
        cols, rows = _build_pacific_southern_rows()
        with open(str(inp / "casts.csv"), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        atomic_write_json(
            inp / "case.json",
            {
                "case_id": "probe5_strict_harbor",
                "data_file": "casts.csv",
                "output_contract": {
                    "allowed_files": ["result.json", "report.md"],
                    "required_keys": ["case_id", "status", "basin_o2_diff_umol_kg", "primary_p_value"],
                },
            },
        )
        plan_path = work / "plan.json"
        atomic_write_json(
            plan_path,
            {"case_id": "probe5_strict_harbor", "questions": [{"id": "q1", "method": "welch_t", "outcome": "oxygen_umol_kg", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]}]},
        )

        # First run: strict allowed_files + unmapped required keys
        rc1, _, err1 = _run_py(RUN_CLI, ["run", "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out), "--plan", str(plan_path)])
        assert rc1 == 0, err1
        out_files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
        assert out_files == ["report.md", "result.json"], "Strict allowlist violated: %s" % out_files
        res1 = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert res1["output_contract_check"]["needs_agent_mapping"] is True
        assert res1["output_contract_check"]["contract_valid"] is False
        assert res1["status"] == "completed", "status must strictly obey official status_enum (never pending_finalization)"
        for canonical_k in ("statistical_results", "interpretations", "cleaning_rules", "uncertainty", "summary", "deliverables"):
            assert canonical_k in res1, "Missing canonical Q02 result.json key: " + canonical_k

        # Idempotent rerun over existing output dir must succeed cleanly
        rc_re, _, err_re = _run_py(RUN_CLI, ["run", "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out), "--plan", str(plan_path)])
        assert rc_re == 0, err_re

        # Finalize with mismatched case_id MUST be refused
        bad_id = work / "bad_id.json"
        atomic_write_json(bad_id, {"case_id": "wrong_case", "basin_o2_diff_umol_kg": -64.0, "primary_p_value": 0.0001})
        rc_bad_id, _, _ = _run_py(RUN_CLI, ["finalize", "--input-dir", str(inp), "--output-dir", str(out), "--finalize-values", str(bad_id)])
        assert rc_bad_id != 0, "Finalize failed to reject mismatched case_id!"

        # Finalize claiming completed with missing mandatory key MUST be refused
        incomplete = work / "incomplete.json"
        atomic_write_json(incomplete, {"case_id": "probe5_strict_harbor", "status": "completed", "basin_o2_diff_umol_kg": -64.0})
        rc_inc, _, _ = _run_py(RUN_CLI, ["finalize", "--input-dir", str(inp), "--output-dir", str(out), "--finalize-values", str(incomplete)])
        assert rc_inc != 0, "Finalize failed to reject missing mandatory key!"

        # Valid finalize MUST succeed and pass reverify
        ev = json.loads((work / "artifacts" / "analysis_evidence.json").read_text(encoding="utf-8"))
        q1 = ev["questions"][0]
        good_vals = work / "good_vals.json"
        atomic_write_json(
            good_vals,
            {
                "case_id": "probe5_strict_harbor",
                "status": "completed",
                "basin_o2_diff_umol_kg": q1["mean_diff"],
                "primary_p_value": q1["p_value"],
            },
        )
        rc_ok, _, err_ok = _run_py(RUN_CLI, ["finalize", "--input-dir", str(inp), "--output-dir", str(out), "--finalize-values", str(good_vals)])
        assert rc_ok == 0, err_ok
        res_fin = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert res_fin["status"] == "completed"
        assert res_fin["output_contract_check"]["contract_valid"] is True
        assert res_fin["output_contract_check"]["needs_agent_mapping"] is False
        assert reverify_run(inp, out, work)["status"] == "pass"

        # Path escape rejection check
        escaped = False
        try:
            ensure_safe_path(out / ".." / "escape.txt", allowed_root=out)
        except PathSecurityError:
            escaped = True
        assert escaped, "Path escape was not blocked!"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probe_6_full_15_method_suite_and_auto_no_phacking() -> None:
    """Probe 6: Exercise all 15 statistical methods, column_roles integer override, unsupported disclosure, and assumption-driven auto."""
    tmp = make_temp_dir("ctd_probe6_")
    try:
        inp, work, out = tmp / "input", tmp / "work", tmp / "output"
        inp.mkdir(); work.mkdir(); out.mkdir()
        cols, rows = _build_pacific_southern_rows()
        # Add one high-leverage influential row for Cook's D OLS refit sensitivity
        rows[-1]["nitrate_umol_kg"] = "62.0"
        rows[-1]["oxygen_umol_kg"] = "315.0"
        with open(str(inp / "ctd_full.csv"), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        atomic_write_json(inp / "case.json", {"case_id": "probe6_all_15_methods", "data_file": "ctd_full.csv"})
        plan = {
            "case_id": "probe6_all_15_methods",
            "column_roles": {"basin_code": "categorical"},
            "derive": [
                {"name": "depth_zone", "kind": "bins", "source": "depth_m", "edges": [0, 250, 900, 3000], "labels": ["epipelagic", "mesopelagic", "bathypelagic"]},
                {"name": "o2_to_sal", "kind": "ratio", "numerator": "oxygen_umol_kg", "denominator": "salinity_psu"},
            ],
            "questions": [
                {"id": "m01_desc", "title": "Describe O2 by basin_code", "method": "describe", "outcome": "oxygen_umol_kg", "group": "basin_code"},
                {"id": "m02_auto", "title": "Auto O2 comparison across 2 basins", "method": "auto", "outcome": "oxygen_umol_kg", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]},
                {"id": "m03_welch", "title": "Welch t O2", "method": "welch_t", "outcome": "oxygen_umol_kg", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]},
                {"id": "m04_student", "title": "Student t Salinity", "method": "student_t", "outcome": "salinity_psu", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]},
                {"id": "m05_mw", "title": "Mann-Whitney Chlorophyll-a", "method": "mann_whitney", "outcome": "chlorophyll_ug_l", "group": "basin_name", "group_order": ["North_Pacific", "Southern_Ocean"]},
                {"id": "m06_anova", "title": "ANOVA O2 across integer-coded basin_code", "method": "anova", "outcome": "oxygen_umol_kg", "group": "basin_code"},
                {"id": "m07_wanova", "title": "Welch ANOVA Theta across depth_zone", "method": "welch_anova", "outcome": "theta_c", "group": "depth_zone"},
                {"id": "m08_kruskal", "title": "Kruskal Chlorophyll-a across depth_zone", "method": "kruskal", "outcome": "chlorophyll_ug_l", "group": "depth_zone"},
                {"id": "m09_pt", "title": "Paired t Sensor vs Winkler O2", "method": "paired_t", "col_a": "oxygen_winkler_umol_kg", "col_b": "oxygen_umol_kg"},
                {"id": "m10_wilc", "title": "Wilcoxon Sensor vs Winkler O2", "method": "wilcoxon", "col_a": "oxygen_winkler_umol_kg", "col_b": "oxygen_umol_kg"},
                {"id": "m11_pear", "title": "Pearson multi-pair nutrient matrix", "method": "pearson", "pairs": [["oxygen_umol_kg", "nitrate_umol_kg"], ["theta_c", "omega_arag"], ["depth_m", "salinity_psu"]]},
                {"id": "m12_spear", "title": "Spearman multi-pair profile", "method": "spearman", "pairs": [["depth_m", "chlorophyll_ug_l"], ["depth_m", "omega_arag"]]},
                {"id": "m13_chi", "title": "Chi-square 3x2 basin_code vs hypoxia", "method": "chi_square", "row": "basin_code", "col": "hypoxia_flag"},
                {"id": "m14_fisher", "title": "Fisher 2x2 upwelling vs hypoxia", "method": "fisher", "row": "upwelling_regime", "col": "hypoxia_flag"},
                {"id": "m15_ols", "title": "OLS + HC3 O2 on nitrate, depth, basin_code", "method": "ols", "outcome": "oxygen_umol_kg", "predictors": ["nitrate_umol_kg", "depth_m", "basin_code"]},
                {"id": "m16_unsup", "title": "Unsupported mixed-effects request", "method": "mixed_effects", "outcome": "oxygen_umol_kg", "group": "basin_code"},
            ],
        }
        plan_path = work / "plan.json"
        atomic_write_json(plan_path, plan)

        rc, _, err = _run_py(RUN_CLI, ["run", "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out), "--plan", str(plan_path)])
        assert rc == 0, err

        ev = json.loads((out / "analysis_evidence.json").read_text(encoding="utf-8"))
        by_id = {q["id"]: q for q in ev["questions"]}
        assert by_id["m02_auto"]["selection_policy"] == "assumption_driven_never_p_value_driven"
        assert len(by_id["m02_auto"]["sensitivity"]) >= 1
        assert by_id["m06_anova"]["k"] == 3 and len(by_id["m06_anova"]["posthoc"]) == 3
        assert by_id["m08_kruskal"]["effect_size"]["eta_squared_h"] is not None
        assert by_id["m14_fisher"]["newcombe_wilson_rd_ci_95"][0] < by_id["m14_fisher"]["newcombe_wilson_rd_ci_95"][1]
        assert by_id["m15_ols"]["influential_refit_sensitivity"]["triggered"] is True
        assert by_id["m15_ols"]["assumptions"]["ramsey_reset_2"]["status"] == "ok"
        assert by_id["m16_unsup"]["status"] == "unsupported"

        rev_rc, rev_out, rev_err = _run_py(REVERIFY_CLI, ["--input-dir", str(inp), "--output-dir", str(out), "--work-dir", str(work)])
        assert rev_rc == 0, "reverify failed: %s %s" % (rev_out, rev_err)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    probes = [
        ("sqlite_readonly_injection", probe_1_sqlite_readonly_injection),
        ("ast_derive_injection_block", probe_2_ast_derive_injection_block),
        ("missing_duplicate_outlier_and_tamper", probe_3_missing_duplicate_outlier_and_tamper_detection),
        ("svg_hash_and_report_tamper", probe_4_svg_hash_and_report_tamper),
        ("harbor_contract_strict_finalize_escape", probe_5_harbor_contract_strict_finalize_and_path_escape),
        ("full_15_method_suite_and_auto", probe_6_full_15_method_suite_and_auto_no_phacking),
    ]
    passed = 0
    for name, fn in probes:
        try:
            fn()
            passed += 1
            print("[PASS] %s" % name)
        except Exception as exc:
            print("[FAIL] %s: %s" % (name, exc), file=sys.stderr)
    print("OCEAN PROBES: %d/%d passed" % (passed, len(probes)))
    return 0 if passed == len(probes) else 1


if __name__ == "__main__":
    sys.exit(main())
