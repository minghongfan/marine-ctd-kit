import sys; sys.dont_write_bytecode = True
"""Integration tests for CLI inspect/run/finalize, 5 CSVs, SVG hashes, Harbor contracts, and reverify_ctd.py."""

import csv
import json
import re
import shutil
import sqlite3
import subprocess
import unittest
from pathlib import Path
from typing import List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_sqlite import atomic_write_json, atomic_write_text, make_temp_dir
from tools.reverify_ctd import reverify_run

RUN_CLI = SKILL_ROOT / "tools" / "run_ctd_stats.py"
REVERIFY_CLI = SKILL_ROOT / "tools" / "reverify_ctd.py"


def _cli(script: Path, argv: List[str]) -> Tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(script)] + argv,
        capture_output=True,
        text=True,
        cwd=str(SKILL_ROOT),
    )
    return proc.returncode, proc.stdout, proc.stderr


class TestPipelineAndContract(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("ctd_test_pipe_")
        self.app_dir = self.tmp / "app"
        self.inp = self.tmp / "input"
        self.work = self.app_dir / "work"
        self.out = self.app_dir / "output"
        for d in (self.app_dir / "environment", self.inp / "environment", self.work, self.out):
            d.mkdir(parents=True, exist_ok=True)
        self._write_sample_ctd_csv()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_sample_ctd_csv(self) -> Path:
        rows = []
        for idx in range(24):
            bcode = str((idx % 3) + 1)
            bname = ("North_Pacific", "Southern_Ocean", "South_Pacific")[idx % 3]
            base_o2 = (182.0, 255.0, 212.0)[idx % 3]
            o2 = base_o2 + ((idx % 5) - 2) * 4.5
            no3 = 28.0 - 0.06 * (o2 - 180.0) + (idx % 3) * 1.1
            rows.append(
                {
                    "cast_id": "C%02d" % (idx + 1),
                    "basin_code": bcode,
                    "basin": bname,
                    "oxygen_umol_kg": "" if idx == 2 else ("%.2f" % o2),
                    "winkler_o2": "%.2f" % (o2 + 2.1),
                    "nitrate_umol_kg": "%.2f" % no3,
                    "hypoxic": "yes" if o2 < 195.0 else "no",
                }
            )
        rows.append(dict(rows[0]))  # exact duplicate
        csv_p = self.inp / "ctd_casts.csv"
        with open(str(csv_p), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=list(rows[0].keys()), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        atomic_write_json(self.inp / "case.json", {"case_id": "test_ctd_case", "data_file": "ctd_casts.csv"})
        atomic_write_text(self.inp / "task.md", "# CTD Task\nVerify basin oxygen differences.\n")
        return csv_p

    def test_cli_help_runs_cleanly(self) -> None:
        rc1, out1, _ = _cli(RUN_CLI, ["--help"])
        rc2, out2, _ = _cli(REVERIFY_CLI, ["--help"])
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertIn("inspect", out1)
        self.assertIn("reverify_ctd.py", out2)

    def test_inspect_always_exits_0_and_writes_digest_and_starter(self) -> None:
        atomic_write_text(self.app_dir / "environment" / "resources.yaml", "ship: RV_Investigator\n")
        rc, out_txt, err = _cli(
            RUN_CLI,
            ["inspect", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--app-dir", str(self.app_dir)],
        )
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.work / "ctd_digest.md").exists())
        self.assertTrue((self.work / "plan.starter.json").exists())
        payload = json.loads(out_txt)
        self.assertEqual(payload["status"], "inspected")
        self.assertGreaterEqual(payload["resources_yaml_found"], 1)

    def test_inspect_on_empty_input_still_exits_0(self) -> None:
        empty_in = self.tmp / "empty_input"
        empty_in.mkdir()
        rc, _, _ = _cli(RUN_CLI, ["inspect", "--input-dir", str(empty_in), "--work-dir", str(self.work)])
        self.assertEqual(rc, 0)

    def test_run_without_plan_triggers_disclosed_exploratory_screen(self) -> None:
        rc, out_txt, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)],
        )
        self.assertEqual(rc, 0, err)
        res = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(res["exploratory_screen"])
        self.assertEqual(res["status"], "completed")
        self.assertTrue(any("exploratory screen" in w.lower() for w in res["warnings"]))
        rep = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Exploratory Screen Disclosure", rep)
        self.assertEqual(reverify_run(self.inp, self.out, self.work)["status"], "pass")

    def test_open_mode_produces_all_5_csvs_jsons_svgs_report_and_reproduce(self) -> None:
        plan_p = self.work / "plan.json"
        atomic_write_json(
            plan_p,
            {
                "case_id": "test_ctd_case",
                "column_roles": {"basin_code": "categorical"},
                "questions": [
                    {"id": "q_anova", "title": "O2 by basin_code", "method": "anova", "outcome": "oxygen_umol_kg", "group": "basin_code"},
                    {"id": "q_ols", "title": "O2 on nitrate", "method": "ols", "outcome": "oxygen_umol_kg", "predictors": ["nitrate_umol_kg"]},
                ],
            },
        )
        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--plan", str(plan_p)],
        )
        self.assertEqual(rc, 0, err)
        for fname in (
            "raw_snapshot.csv",
            "cleaned.csv",
            "row_quality.csv",
            "descriptives.csv",
            "posthoc.csv",
            "assumptions.json",
            "analysis_evidence.json",
            "report.md",
            "reproduce.py",
            "result.json",
        ):
            self.assertTrue((self.out / fname).exists(), "Missing expected output: %s" % fname)
        svgs = list((self.out / "figures").glob("*.svg"))
        self.assertGreaterEqual(len(svgs), 2)
        assump = json.loads((self.out / "assumptions.json").read_text(encoding="utf-8"))
        self.assertEqual(assump["row_independence"], "unverified_from_table_alone")

    def test_reproduce_script_executes_and_passes(self) -> None:
        plan_p = self.work / "plan.json"
        atomic_write_json(
            plan_p,
            {"case_id": "test_ctd_case", "questions": [{"id": "q1", "method": "welch_t", "outcome": "oxygen_umol_kg", "group": "basin", "group_order": ["North_Pacific", "Southern_Ocean"]}]},
        )
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--plan", str(plan_p)])
        self.assertEqual(rc, 0, err)
        repro = self.out / "reproduce.py"
        first_line = repro.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(first_line, "import sys; sys.dont_write_bytecode = True")
        rc2, out2, err2 = _cli(repro, [])
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(json.loads(out2)["status"], "pass")

    def test_idempotent_rerun_over_populated_output_dir(self) -> None:
        plan_p = self.work / "plan.json"
        atomic_write_json(plan_p, {"case_id": "test_ctd_case", "questions": [{"id": "q1", "method": "describe", "outcome": "oxygen_umol_kg", "group": "basin"}]})
        for _ in range(2):
            rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--plan", str(plan_p)])
            self.assertEqual(rc, 0, err)
        self.assertEqual(reverify_run(self.inp, self.out, self.work)["status"], "pass")

    def test_strict_allowlist_mode_routes_auxiliary_artifacts_to_work(self) -> None:
        atomic_write_json(
            self.inp / "case.json",
            {
                "case_id": "strict_case",
                "data_file": "ctd_casts.csv",
                "output_contract": {"allowed_files": ["result.json", "report.md"]},
            },
        )
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)])
        self.assertEqual(rc, 0, err)
        out_files = sorted(p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file())
        self.assertEqual(out_files, ["report.md", "result.json"])
        self.assertTrue((self.work / "artifacts" / "cleaned.csv").exists())
        self.assertEqual(reverify_run(self.inp, self.out, self.work)["status"], "pass")

    def test_unmapped_custom_required_keys_flag_needs_agent_mapping(self) -> None:
        atomic_write_json(
            self.inp / "case.json",
            {
                "case_id": "custom_keys_case",
                "data_file": "ctd_casts.csv",
                "output_contract": {"required_keys": ["case_id", "status", "oxygen_slope"]},
            },
        )
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)])
        self.assertEqual(rc, 0, err)
        res = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(res["output_contract_check"]["needs_agent_mapping"])
        self.assertFalse(res["output_contract_check"]["contract_valid"])
        self.assertIn("oxygen_slope", res["output_contract_check"]["missing_required_keys"])

    def test_finalize_overlays_values_and_refuses_bad_case_id_or_missing_keys(self) -> None:
        atomic_write_json(
            self.inp / "case.json",
            {
                "case_id": "fin_case_99",
                "data_file": "ctd_casts.csv",
                "output_contract": {"required_keys": ["case_id", "status", "primary_stat", "verdict_note"]},
            },
        )
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)])
        self.assertEqual(rc, 0, err)

        # Mismatched case_id -> refused
        bad_id = self.work / "bad_id.json"
        atomic_write_json(bad_id, {"case_id": "wrong_id", "primary_stat": 1.2, "verdict_note": "ok"})
        rc_b1, _, _ = _cli(RUN_CLI, ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out), "--finalize-values", str(bad_id)])
        self.assertNotEqual(rc_b1, 0)

        # Open mode missing custom required key: CLI exits 2 with OPEN_CONTRACT_MAPPING_REQUIRED while disk safety net stays completed
        miss_k = self.work / "miss.json"
        atomic_write_json(miss_k, {"case_id": "fin_case_99", "status": "completed", "primary_stat": 1.2})
        rc_b2, out_b2, _ = _cli(RUN_CLI, ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out), "--finalize-values", str(miss_k)])
        self.assertEqual(rc_b2, 2)
        self.assertIn("OPEN_CONTRACT_MAPPING_REQUIRED", json.loads(out_b2).get("action_required", ""))
        res_open_miss = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res_open_miss["status"], "completed")
        self.assertFalse(res_open_miss["contract_valid"])
        self.assertTrue(res_open_miss["output_contract_check"]["needs_agent_mapping"])
        for ck in ("statistical_results", "interpretations", "cleaning_rules", "uncertainty", "summary", "deliverables", "sources", "change_record", "artifact_sha256"):
            self.assertIn(ck, res_open_miss)
        self.assertIsInstance(res_open_miss["uncertainty"], str)
        self.assertTrue(len(res_open_miss["uncertainty"]) > 10)
        self.assertIn("ctd_casts.csv", res_open_miss["sources"])
        self.assertTrue(any(c["path"] == "report.md" and c["operation"] == "publish" for c in res_open_miss["change_record"]))

        # --best-effort exits 0 when open-mode keys remain unmapped
        rc_be, _, _ = _cli(RUN_CLI, ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out), "--finalize-values", str(miss_k), "--best-effort"])
        self.assertEqual(rc_be, 0)

        # Valid nested + flat overlay -> succeeds with exit 0 and contract_valid=True
        good = self.work / "good.json"
        atomic_write_json(good, {"case_id": "fin_case_99", "status": "completed", "primary_stat": 1.2, "values": {"verdict_note": "verified"}})
        rc_ok, _, err_ok = _cli(RUN_CLI, ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out), "--finalize-values", str(good)])
        self.assertEqual(rc_ok, 0, err_ok)
        res = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["output_contract_check"]["contract_valid"])
        self.assertEqual(res["primary_stat"], 1.2)
        self.assertEqual(res["verdict_note"], "verified")

    def test_run_with_inline_finalize_values(self) -> None:
        atomic_write_json(
            self.inp / "case.json",
            {
                "case_id": "inline_fin",
                "data_file": "ctd_casts.csv",
                "output_contract": {"required_keys": ["case_id", "status", "station_count"]},
            },
        )
        vals = self.work / "vals.json"
        atomic_write_json(vals, {"case_id": "inline_fin", "station_count": 25})
        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--finalize-values", str(vals)],
        )
        self.assertEqual(rc, 0, err)
        res = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["station_count"], 25)

    def test_sqlite_end_to_end_pipeline_and_reverify(self) -> None:
        db = self.inp / "cruise.sqlite"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE casts (id TEXT, basin TEXT, o2 REAL)")
        for i in range(12):
            conn.execute("INSERT INTO casts VALUES (?, ?, ?)", ("S%d" % i, "Pacific" if i < 6 else "Southern", 180.0 + i * 2.0 if i < 6 else 245.0 + i * 2.0))
        conn.commit()
        conn.close()
        plan_p = self.work / "sqlite_plan.json"
        atomic_write_json(
            plan_p,
            {
                "case_id": "sqlite_e2e",
                "source": str(db),
                "sql_query": "SELECT * FROM casts ORDER BY id",
                "questions": [{"id": "q_sql", "method": "welch_t", "outcome": "o2", "group": "basin"}],
            },
        )
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--plan", str(plan_p)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(reverify_run(self.inp, self.out, self.work)["status"], "pass")

    def test_reverify_detects_classic_dataset_contamination_in_report(self) -> None:
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)])
        self.assertEqual(rc, 0, err)
        rep = self.out / "report.md"
        atomic_write_text(rep, rep.read_text(encoding="utf-8") + "\nConcrete Compressive Strength reference = 35.8 MPa.\n")
        rev = reverify_run(self.inp, self.out, self.work)
        self.assertEqual(rev["status"], "fail")
        self.assertTrue(any("Concrete" in f or "Classic memorized" in f for f in rev["failures"]))

    def test_force_stdlib_cli_flag_end_to_end(self) -> None:
        plan_p = self.work / "stdlib_plan.json"
        atomic_write_json(
            plan_p,
            {
                "case_id": "stdlib_case",
                "column_roles": {"basin_code": "categorical"},
                "questions": [
                    {"id": "q1", "method": "welch_t", "outcome": "oxygen_umol_kg", "group": "basin", "group_order": ["North_Pacific", "Southern_Ocean"]},
                    {"id": "q2", "method": "kruskal", "outcome": "oxygen_umol_kg", "group": "basin_code"},
                    {"id": "q3", "method": "ols", "outcome": "oxygen_umol_kg", "predictors": ["nitrate_umol_kg"]},
                ],
            },
        )
        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--plan", str(plan_p), "--force-stdlib"],
        )
        self.assertEqual(rc, 0, err)
        rc_rev, _, err_rev = _cli(
            REVERIFY_CLI,
            ["--input-dir", str(self.inp), "--output-dir", str(self.out), "--work-dir", str(self.work), "--force-stdlib"],
        )
        self.assertEqual(rc_rev, 0, err_rev)

    def test_svg_hash_embedded_in_both_attr_and_metadata(self) -> None:
        rc, _, err = _cli(RUN_CLI, ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)])
        self.assertEqual(rc, 0, err)
        ev = json.loads((self.out / "analysis_evidence.json").read_text(encoding="utf-8"))
        self.assertGreater(len(ev["figures"]), 0)
        fig0 = ev["figures"][0]
        svg_txt = (self.out / fig0["relative_path"]).read_text(encoding="utf-8")
        self.assertIn('data-hash="%s"' % fig0["data_hash"], svg_txt)
        self.assertIn("<data_hash>%s</data_hash>" % fig0["data_hash"], svg_txt)

    def test_exploratory_screen_covers_up_to_15_numerics_holm_and_top_6_correlations(self) -> None:
        # Build wide 17-numeric-column marine CTD table with 2 usable categoricals
        wide_in = self.tmp / "wide_in"
        wide_work = self.tmp / "wide_work"
        wide_out = self.tmp / "wide_out"
        for d in (wide_in, wide_work, wide_out):
            d.mkdir(parents=True, exist_ok=True)
        num_cols = ["sensor_%02d" % i for i in range(1, 18)]
        fieldnames = ["cast_id", "basin", "season"] + num_cols
        rows = []
        for idx in range(24):
            basin = ("Pacific", "Southern", "Atlantic")[idx % 3]
            season = ("Winter", "Summer")[idx % 2]
            row = {"cast_id": "W%02d" % (idx + 1), "basin": basin, "season": season}
            base = float(idx + 1)
            for ci, cname in enumerate(num_cols, start=1):
                # Make sensor_01..sensor_04 strongly correlated with each other and shifted by basin
                if ci <= 4:
                    val = 10.0 * ci + 2.5 * base + (15.0 if basin == "Southern" else 0.0) + ((idx % 4) * 0.2)
                else:
                    val = 50.0 + ci + ((idx * (ci + 3)) % 11) * 0.9 + (3.0 if basin == "Atlantic" else 0.0)
                row[cname] = "%.3f" % val
            rows.append(row)
        with open(str(wide_in / "wide_ctd.csv"), "w", encoding="utf-8", newline="") as h:
            w = csv.DictWriter(h, fieldnames=fieldnames, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        atomic_write_json(wide_in / "case.json", {"case_id": "wide_exp_case", "data_file": "wide_ctd.csv"})

        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(wide_in), "--work-dir", str(wide_work), "--output-dir", str(wide_out)],
        )
        self.assertEqual(rc, 0, err)
        ev = json.loads((wide_out / "analysis_evidence.json").read_text(encoding="utf-8"))
        qs = ev["questions"]
        desc_qs = [q for q in qs if q.get("method") == "describe"]
        grp_qs = [q for q in qs if (q.get("spec") or {}).get("group") == "basin"]
        corr_qs = [q for q in qs if (q.get("spec") or {}).get("holm_family") == "exploratory_correlations"]
        cont_qs = [q for q in qs if (q.get("spec") or {}).get("row") and (q.get("spec") or {}).get("col")]

        self.assertEqual(len(desc_qs), 15)
        self.assertEqual(len(grp_qs), 15)
        self.assertEqual(len(corr_qs), 6)
        self.assertEqual(len(cont_qs), 1)
        # Holm family adjustment populated on group comparisons and correlation family
        for gq in grp_qs:
            self.assertEqual(gq.get("holm_family_size"), 15)
            self.assertIsNotNone(gq.get("p_holm_family"))
        for cq in corr_qs:
            self.assertEqual(cq.get("holm_family_size"), 6)
            self.assertIsNotNone(cq.get("p_holm_family"))
        self.assertEqual(reverify_run(wide_in, wide_out, wide_work)["status"], "pass")

    def test_run_autoloads_embedded_case_json_analysis_plan_and_derive(self) -> None:
        atomic_write_json(
            self.inp / "case.json",
            {
                "case_id": "case_embedded_plan",
                "data_file": "ctd_casts.csv",
                "analysis_plan": {
                    "column_roles": {"basin_code": "categorical"},
                    "derive": [
                        {
                            "name": "o2_to_no3_ratio",
                            "kind": "ratio",
                            "numerator": "oxygen_umol_kg",
                            "denominator": "nitrate_umol_kg",
                        }
                    ],
                    "questions": [
                        {
                            "id": "emb_q1",
                            "title": "O2/NO3 ratio by basin_code",
                            "method": "kruskal",
                            "outcome": "o2_to_no3_ratio",
                            "group": "basin_code",
                        },
                        {
                            "title": "O2 on nitrate OLS",
                            "test": "ols",
                            "outcome": "oxygen_umol_kg",
                            "predictors": ["nitrate_umol_kg"],
                        },
                    ],
                },
            },
        )
        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)],
        )
        self.assertEqual(rc, 0, err)
        res = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertFalse(res["exploratory_screen"])
        self.assertEqual(res["n_questions"], 2)
        ev = json.loads((self.out / "analysis_evidence.json").read_text(encoding="utf-8"))
        q_ids = [q["id"] for q in ev["questions"]]
        self.assertEqual(q_ids, ["emb_q1", "case_q02"])
        self.assertIn("o2_to_no3_ratio", ev["quality_summary"]["column_roles"])
        self.assertTrue(any(d["name"] == "o2_to_no3_ratio" for d in ev["quality_summary"]["derived_columns"]))
        self.assertEqual(reverify_run(self.inp, self.out, self.work)["status"], "pass")

    def test_finalize_open_mode_without_finalize_values_and_neutral_report(self) -> None:
        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out)],
        )
        self.assertEqual(rc, 0, err)
        rep = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertNotIn("Marine Biogeochemistry Statistical Verification Report", rep)
        assump = json.loads((self.out / "assumptions.json").read_text(encoding="utf-8"))
        self.assertNotIn("CTD bottle", assump.get("independence_note", ""))
        # Omitted --finalize-values and absent path both succeed in open mode with 0 missing mandatory keys
        rc_omit, out_omit, err_omit = _cli(
            RUN_CLI,
            ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out)],
        )
        self.assertEqual(rc_omit, 0, err_omit)
        self.assertEqual(json.loads(out_omit)["status"], "completed")
        rc_abs, out_abs, err_abs = _cli(
            RUN_CLI,
            ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out), "--finalize-values", str(self.work / "does_not_exist.json")],
        )
        self.assertEqual(rc_abs, 0, err_abs)
        self.assertEqual(json.loads(out_abs)["status"], "completed")

    def test_required_fields_dict_paths_and_per_question_error_isolation(self) -> None:
        atomic_write_json(
            self.inp / "case.json",
            {
                "case_id": "q02_rf_iso",
                "data_file": "ctd_casts.csv",
                "output_contract": {
                    "figure": {"type": "path", "required": True, "value": "figures/q_valid_group_boxplot.svg"},
                    "required_fields": ["headline_conclusion"],
                },
            },
        )
        plan_p = self.work / "iso_plan.json"
        atomic_write_json(
            plan_p,
            {
                "case_id": "q02_rf_iso",
                "questions": [
                    {
                        "id": "q_broken",
                        "title": "Invalid missing column test",
                        "method": "welch_t",
                        "outcome": "nonexistent_sensor_xyz",
                        "group": "basin",
                    },
                    {
                        "id": "q_valid",
                        "title": "Valid O2 by basin",
                        "method": "welch_t",
                        "outcome": "oxygen_umol_kg",
                        "group": "basin",
                        "group_order": ["North_Pacific", "Southern_Ocean"],
                    },
                ],
            },
        )
        rc, _, err = _cli(
            RUN_CLI,
            ["run", "--input-dir", str(self.inp), "--work-dir", str(self.work), "--output-dir", str(self.out), "--plan", str(plan_p)],
        )
        self.assertEqual(rc, 0, err)
        ev = json.loads((self.out / "analysis_evidence.json").read_text(encoding="utf-8"))
        by_id = {q["id"]: q for q in ev["questions"]}
        self.assertEqual(by_id["q_broken"]["status"], "estimation_stopped")
        self.assertIn("nonexistent_sensor_xyz", by_id["q_broken"].get("error", ""))
        self.assertEqual(by_id["q_valid"]["status"], "ok")
        self.assertIsNotNone(by_id["q_valid"]["p_value"])

        # Top-level contract_valid=False & needs_agent_mapping=True before finalize overlays required_fields
        res_pre = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertFalse(res_pre["contract_valid"])
        self.assertTrue(res_pre["output_contract_check"]["needs_agent_mapping"])
        self.assertIn("headline_conclusion", res_pre["output_contract_check"]["missing_required_keys"])
        self.assertEqual(res_pre["output_contract_check"]["contracted_paths"].get("figure"), "figures/q_valid_group_boxplot.svg")

        # Supply required_fields via finalize -> contract_valid=True & reverify passes cleanly
        fv_p = self.work / "fv_rf.json"
        atomic_write_json(fv_p, {"case_id": "q02_rf_iso", "headline_conclusion": "Southern Ocean O2 exceeds North Pacific"})
        rc_fin, _, err_fin = _cli(
            RUN_CLI,
            ["finalize", "--input-dir", str(self.inp), "--output-dir", str(self.out), "--finalize-values", str(fv_p)],
        )
        self.assertEqual(rc_fin, 0, err_fin)
        res_post = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(res_post["contract_valid"])
        self.assertFalse(res_post["output_contract_check"]["needs_agent_mapping"])
        self.assertEqual(res_post["headline_conclusion"], "Southern Ocean O2 exceeds North Pacific")
        self.assertEqual(reverify_run(self.inp, self.out, self.work)["status"], "pass")


if __name__ == "__main__":
    unittest.main()
