import sys; sys.dont_write_bytecode = True
"""Tests for Stage 1 multi-source intake, read-only SQLite, join guard, and Stage 2 ledgers."""

import csv
import io
import sqlite3
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.ingest_join import (
    JoinCardinalityError,
    TableData,
    analyze_join_cardinality,
    build_sqlite_readonly_uri,
    clean_and_audit_table,
    discover_candidate_joins,
    execute_join_plan,
    join_two_tables,
    list_sqlite_tables,
    open_sqlite_readonly,
    read_delimited_table,
    read_json_table,
    read_sqlite_table,
)
from core.io_safety import atomic_write_json, atomic_write_text, cleanup_temp_dir, make_temp_dir


class TestIngestJoinAndClean(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("cmf_test_ij_")

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def _make_table(self, name, cols, rows):
        return TableData(name, "mem", "csv", "utf-8", ",", cols, rows)

    def test_01_read_utf8_sig_csv(self) -> None:
        p = self.tmp / "stations_bom.csv"
        p.write_bytes("\ufeffstation_id,basin\nSTN-1,Kuroshio\nSTN-2,Pacific\n".encode("utf-8"))
        td = read_delimited_table(p, alias="stations")
        self.assertEqual(td.encoding, "utf-8-sig")
        self.assertEqual(td.columns, ["station_id", "basin"])
        self.assertEqual(len(td.rows), 2)
        self.assertEqual(td.rows[0]["station_id"], "STN-1")

    def test_02_read_utf16_tsv(self) -> None:
        p = self.tmp / "bottles_u16.tsv"
        p.write_bytes("bottle_id\tnitrate\nB1\t0.0\nB2\t14.5\n".encode("utf-16"))
        td = read_delimited_table(p, alias="bottles")
        self.assertEqual(td.encoding, "utf-16")
        self.assertEqual(td.delimiter, "\t")
        self.assertEqual(td.rows[0]["nitrate"], "0.0")

    def test_03_read_gb18030_csv(self) -> None:
        p = self.tmp / "notes_gb.csv"
        p.write_bytes("station_id,comment\nSTN-1,31.5\u00b0N\n".encode("gb18030"))
        td = read_delimited_table(p, alias="notes")
        self.assertEqual(td.encoding, "gb18030")
        self.assertIn("31.5", td.rows[0]["comment"])

    def test_04_read_json_tabular(self) -> None:
        p = self.tmp / "moorings.json"
        atomic_write_json(p, {"records": [{"station_id": "M1", "depth_m": 1200}, {"station_id": "M2", "depth_m": 0.0}]})
        td = read_json_table(p, alias="moorings")
        self.assertEqual(len(td.rows), 2)
        self.assertEqual(td.rows[1]["depth_m"], "0.0")

    def test_05_sqlite_readonly_uri_and_read(self) -> None:
        db = self.tmp / "ctd #cast 1.sqlite"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE ctd_casts (station_id TEXT, temp_c REAL)")
        conn.execute("INSERT INTO ctd_casts VALUES ('S1', 15.2)")
        conn.commit()
        conn.close()

        uri = build_sqlite_readonly_uri(db)
        self.assertIn("mode=ro&immutable=1", uri)
        self.assertIn("%23", uri)
        self.assertEqual(list_sqlite_tables(db), ["ctd_casts"])
        td = read_sqlite_table(db, "ctd_casts")
        self.assertEqual(len(td.rows), 1)
        self.assertEqual(td.rows[0]["temp_c"], "15.2")

    def test_06_sqlite_authorizer_blocks_write_ddl_attach_and_pragma(self) -> None:
        db = self.tmp / "lock.sqlite"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE casts (id TEXT, sal REAL)")
        conn.execute("INSERT INTO casts VALUES ('C1', 34.5)")
        conn.commit()
        conn.close()

        ro = open_sqlite_readonly(db)
        try:
            for stmt in (
                "INSERT INTO casts VALUES ('C2', 35.0)",
                "UPDATE casts SET sal = 30.0",
                "DELETE FROM casts",
                "CREATE TABLE evil (x INT)",
                "ATTACH DATABASE ':memory:' AS mem2",
                "PRAGMA query_only = OFF",
            ):
                with self.assertRaises(sqlite3.DatabaseError):
                    ro.execute(stmt)
        finally:
            ro.close()

    def test_07_join_cardinality_1_to_1_allowed(self) -> None:
        left = self._make_table("a", ["station_id", "lat"], [{"station_id": "S1", "lat": "30"}, {"station_id": "S2", "lat": "40"}])
        right = self._make_table("b", ["station_id", "temp"], [{"station_id": "S1", "temp": "20"}, {"station_id": "S2", "temp": "10"}])
        merged, audit = join_two_tables(left, right, ["station_id"], how="left", expected_cardinality="1:1")
        self.assertEqual(audit["observed_cardinality"], "1:1")
        self.assertEqual(len(merged.rows), 2)
        self.assertEqual(audit["unmatched_left_count"], 0)

    def test_08_join_cardinality_1_to_m_allowed(self) -> None:
        left = self._make_table("stations", ["station_id", "basin"], [{"station_id": "S1", "basin": "Kuroshio"}])
        right = self._make_table("bottles", ["station_id", "depth"], [{"station_id": "S1", "depth": "10"}, {"station_id": "S1", "depth": "200"}])
        merged, audit = join_two_tables(left, right, ["station_id"], how="left", expected_cardinality="1:m")
        self.assertEqual(audit["observed_cardinality"], "1:m")
        self.assertEqual(len(merged.rows), 2)

    def test_09_join_cardinality_m_to_1_allowed_with_unmatched_audit(self) -> None:
        left = self._make_table("bottles", ["station_id", "o2"], [
            {"station_id": "S1", "o2": "210"},
            {"station_id": "S1", "o2": "190"},
            {"station_id": "S9", "o2": "250"},
        ])
        right = self._make_table("stations", ["station_id", "basin"], [
            {"station_id": "S1", "basin": "Kuroshio"},
            {"station_id": "S8", "basin": "SouthernOcean"},
        ])
        merged, audit = join_two_tables(left, right, ["station_id"], how="left", expected_cardinality="m:1")
        self.assertEqual(audit["observed_cardinality"], "m:1")
        self.assertEqual(audit["unmatched_left_count"], 1)
        self.assertEqual(audit["unmatched_right_count"], 1)
        self.assertEqual(len(merged.rows), 3)
        self.assertEqual(merged.rows[2]["basin"], "")

    def test_10_join_cardinality_mm_strictly_refused(self) -> None:
        left = self._make_table("b1", ["station_id", "x"], [{"station_id": "S1", "x": "1"}, {"station_id": "S1", "x": "2"}])
        right = self._make_table("b2", ["station_id", "y"], [{"station_id": "S1", "y": "3"}, {"station_id": "S1", "y": "4"}])
        with self.assertRaises(JoinCardinalityError) as ctx:
            join_two_tables(left, right, ["station_id"])
        self.assertEqual(ctx.exception.details["observed_cardinality"], "m:m")

    def test_11_expected_cardinality_mismatch_refused(self) -> None:
        left = self._make_table("a", ["station_id"], [{"station_id": "S1"}, {"station_id": "S1"}])
        right = self._make_table("b", ["station_id", "v"], [{"station_id": "S1", "v": "5"}])
        with self.assertRaises(JoinCardinalityError):
            join_two_tables(left, right, ["station_id"], expected_cardinality="1:1")

    def test_12_discover_candidate_joins_flags_unsafe_mm(self) -> None:
        t1 = self._make_table("left_tbl", ["station_id", "a"], [{"station_id": "S1", "a": "1"}, {"station_id": "S1", "a": "2"}])
        t2 = self._make_table("right_tbl", ["station_id", "b"], [{"station_id": "S1", "b": "3"}, {"station_id": "S1", "b": "4"}])
        cands = discover_candidate_joins({"left_tbl": t1, "right_tbl": t2})
        self.assertEqual(len(cands), 1)
        self.assertFalse(cands[0]["safe"])
        self.assertIn("UNSAFE", cands[0]["alert"])

    def test_13_execute_multi_step_join_plan(self) -> None:
        bottles = self._make_table("bottles", ["bottle_id", "station_id", "o2"], [
            {"bottle_id": "B1", "station_id": "S1", "o2": "200"},
            {"bottle_id": "B2", "station_id": "S1", "o2": "180"},
        ])
        stations = self._make_table("stations", ["station_id", "basin"], [{"station_id": "S1", "basin": "Kuroshio"}])
        ctd = self._make_table("ctd", ["station_id", "temp_c"], [{"station_id": "S1", "temp_c": "21.0"}])
        merged, audit = execute_join_plan(
            {"bottles": bottles, "stations": stations, "ctd": ctd},
            [
                {"left": "bottles", "right": "stations", "on": ["station_id"], "expected_cardinality": "m:1"},
                {"left": "previous", "right": "ctd", "on": ["station_id"], "expected_cardinality": "m:1"},
            ],
            base_table="bottles",
        )
        self.assertTrue(audit["all_guards_passed"])
        self.assertEqual(len(merged.rows), 2)
        self.assertEqual(merged.rows[0]["temp_c"], "21.0")

    def test_14_cleaning_never_zero_fills_and_preserves_true_zero(self) -> None:
        rows = [
            {"station_id": "S1", "nitrate": "0.0"},
            {"station_id": "S2", "nitrate": ""},
            {"station_id": "S3", "nitrate": "-999"},
            {"station_id": "S4", "nitrate": "BDL"},
            {"station_id": "S5", "nitrate": "sensor_fault"},
            {"station_id": "S6", "nitrate": "12.4"},
        ]
        tbl = self._make_table("chem", ["station_id", "nitrate"], rows)
        summary = clean_and_audit_table(tbl, self.tmp / "s2", numeric_columns=["nitrate"], categorical_columns=["station_id"])
        cleaned = list(csv.DictReader(io.StringIO((self.tmp / "s2" / "cleaned.csv").read_text(encoding="utf-8"))))
        self.assertEqual(cleaned[0]["nitrate"], "0.0")
        for idx in (1, 2, 3, 4):
            self.assertEqual(cleaned[idx]["nitrate"], "")
        self.assertEqual(summary["total_true_zero_cells"], 1)
        self.assertEqual(summary["ledgers"]["missing"]["cells"], 3)
        self.assertEqual(summary["ledgers"]["invalid_numeric"]["cells"], 1)

    def test_15_cleaning_retains_duplicates_and_flags_tukey_and_modz_outliers(self) -> None:
        rows = [
            {"station_id": "S1", "o2": "210.0"},
            {"station_id": "S1", "o2": "210.0"},
            {"station_id": "S2", "o2": "212.0"},
            {"station_id": "S3", "o2": "215.0"},
            {"station_id": "S4", "o2": "214.0"},
            {"station_id": "S5", "o2": "211.0"},
            {"station_id": "S6", "o2": "213.0"},
            {"station_id": "S7", "o2": "590.0"},
        ]
        tbl = self._make_table("o2_tbl", ["station_id", "o2"], rows)
        summary = clean_and_audit_table(tbl, self.tmp / "s2b", numeric_columns=["o2"], categorical_columns=["station_id"])
        qrows = list(csv.DictReader(io.StringIO((self.tmp / "s2b" / "row_quality.csv").read_text(encoding="utf-8"))))
        self.assertEqual(summary["row_count"], 8)
        self.assertEqual(summary["ledgers"]["exact_duplicate_group"]["groups"], 1)
        self.assertEqual(summary["ledgers"]["exact_duplicate_group"]["extra_rows"], 1)
        self.assertEqual(qrows[0]["exact_duplicate_group"], "DUP001")
        self.assertEqual(qrows[1]["is_duplicate_extra"], "true")
        self.assertEqual(qrows[7]["outlier_cols"], "o2")
        self.assertIn("tukey", qrows[7]["outlier_methods"])
        self.assertIn("modified_z", qrows[7]["outlier_methods"])

    def test_16_join_handles_duplicate_column_names_without_overwrite(self) -> None:
        left = self._make_table("a", ["station_id", "qc_flag"], [{"station_id": "S1", "qc_flag": "PASS"}])
        right = self._make_table("b", ["station_id", "qc_flag"], [{"station_id": "S1", "qc_flag": "GOOD"}])
        merged, _ = join_two_tables(left, right, ["station_id"])
        self.assertIn("qc_flag", merged.columns)
        self.assertIn("qc_flag__b", merged.columns)
        self.assertEqual(merged.rows[0]["qc_flag"], "PASS")
        self.assertEqual(merged.rows[0]["qc_flag__b"], "GOOD")


if __name__ == "__main__":
    unittest.main()
