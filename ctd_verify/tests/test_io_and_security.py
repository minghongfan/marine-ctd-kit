import sys; sys.dont_write_bytecode = True
"""Unit tests for file/path security, resources.yaml discovery, YAML fallback, and read-only SQLite."""

import os
import shutil
import sqlite3
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_sqlite import (
    PathSecurityError,
    SqliteSecurityError,
    atomic_write_csv,
    atomic_write_json,
    atomic_write_text,
    build_readonly_sqlite_uri,
    discover_resources_yaml,
    ensure_safe_path,
    execute_readonly_sqlite_query,
    inspect_sqlite_schema,
    load_tabular_source,
    make_temp_dir,
    parse_yaml_fallback,
    validate_readonly_sql,
)


class TestIoAndSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("ctd_test_io_")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_ctd_db(self, name: str = "hydro_casts.sqlite") -> Path:
        db = self.tmp / name
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE ctd_casts (cast_id TEXT PRIMARY KEY, basin TEXT, oxygen_umol_kg REAL, salinity_psu REAL)"
        )
        conn.execute("INSERT INTO ctd_casts VALUES ('P01', 'North_Pacific', 194.2, 34.21)")
        conn.execute("INSERT INTO ctd_casts VALUES ('S01', 'Southern_Ocean', 261.8, 34.72)")
        conn.execute("INSERT INTO ctd_casts VALUES ('E01', 'Equatorial_Pacific', 129.4, 34.91)")
        conn.commit()
        conn.close()
        return db

    def test_sqlite_uri_encodes_special_chars(self) -> None:
        db = self._make_ctd_db("ctd cast #1.sqlite")
        uri = build_readonly_sqlite_uri(db)
        self.assertIn("mode=ro&immutable=1", uri)
        self.assertIn("%23", uri)
        cols, rows = execute_readonly_sqlite_query(db, "SELECT cast_id FROM ctd_casts ORDER BY cast_id")
        self.assertEqual(cols, ["cast_id"])
        self.assertEqual(len(rows), 3)

    def test_sqlite_allows_select_with_and_schema_pragmas(self) -> None:
        db = self._make_ctd_db()
        _, r1 = execute_readonly_sqlite_query(db, "SELECT * FROM ctd_casts WHERE oxygen_umol_kg > 150")
        self.assertEqual(len(r1), 2)
        _, r2 = execute_readonly_sqlite_query(
            db,
            "WITH oxic AS (SELECT cast_id, oxygen_umol_kg FROM ctd_casts WHERE oxygen_umol_kg >= 180) SELECT * FROM oxic",
        )
        self.assertEqual(len(r2), 2)
        for pragma in ("PRAGMA table_info(ctd_casts)", "PRAGMA table_list", "PRAGMA index_list(ctd_casts)", "PRAGMA foreign_key_list(ctd_casts)"):
            _, pr = execute_readonly_sqlite_query(db, pragma)
            self.assertIsInstance(pr, list)

    def test_sqlite_blocks_dml_writes(self) -> None:
        db = self._make_ctd_db()
        for q in (
            "INSERT INTO ctd_casts VALUES ('X', 'Bad', 0.0, 0.0)",
            "UPDATE ctd_casts SET oxygen_umol_kg = 0.0",
            "DELETE FROM ctd_casts WHERE cast_id = 'P01'",
        ):
            with self.assertRaises(SqliteSecurityError):
                execute_readonly_sqlite_query(db, q)

    def test_sqlite_blocks_ddl_and_attach(self) -> None:
        db = self._make_ctd_db()
        for q in (
            "DROP TABLE ctd_casts",
            "CREATE TABLE forged (id INT)",
            "ALTER TABLE ctd_casts ADD COLUMN hacked TEXT",
            "ATTACH DATABASE ':memory:' AS aux",
            "DETACH DATABASE main",
        ):
            with self.assertRaises(SqliteSecurityError):
                execute_readonly_sqlite_query(db, q)

    def test_sqlite_blocks_non_allowlisted_pragmas_and_assignments(self) -> None:
        db = self._make_ctd_db()
        for q in (
            "PRAGMA journal_mode = WAL",
            "PRAGMA writable_schema = ON",
            "PRAGMA user_version = 9",
            "PRAGMA compile_options",
            "PRAGMA database_list",
        ):
            with self.assertRaises(SqliteSecurityError):
                execute_readonly_sqlite_query(db, q)

    def test_sqlite_blocks_stacked_multi_statement_injection(self) -> None:
        db = self._make_ctd_db()
        with self.assertRaises(SqliteSecurityError):
            execute_readonly_sqlite_query(db, "SELECT * FROM ctd_casts; DROP TABLE ctd_casts")
        with self.assertRaises(SqliteSecurityError):
            validate_readonly_sql("/* comment */ SELECT 1; INSERT INTO ctd_casts VALUES ('A','B',1,2)")

    def test_sqlite_comment_stripping_and_semicolon_inside_literal(self) -> None:
        db = self._make_ctd_db()
        cols, rows = execute_readonly_sqlite_query(
            db, "-- header comment\nSELECT ';' AS delim, cast_id FROM ctd_casts LIMIT 1;"
        )
        self.assertEqual(cols, ["delim", "cast_id"])
        self.assertEqual(rows[0]["delim"], ";")

    def test_inspect_sqlite_schema_reads_metadata(self) -> None:
        db = self._make_ctd_db()
        schema = inspect_sqlite_schema(db, allowed_root=self.tmp)
        self.assertEqual(len(schema["tables"]), 1)
        self.assertEqual(schema["tables"][0]["name"], "ctd_casts")
        self.assertEqual(schema["tables"][0]["row_count"], 3)

    def test_atomic_write_text_normalizes_lf_and_no_bom(self) -> None:
        target = self.tmp / "sub" / "notes.md"
        atomic_write_text(target, "line1\r\nline2\rline3\n", allowed_root=self.tmp)
        raw = target.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw.decode("utf-8"), "line1\nline2\nline3\n")

    def test_atomic_write_csv_preserves_blank_never_zero(self) -> None:
        target = self.tmp / "casts.csv"
        atomic_write_csv(
            target,
            ["cast_id", "oxygen_umol_kg"],
            [{"cast_id": "C1", "oxygen_umol_kg": None}, {"cast_id": "C2", "oxygen_umol_kg": ""}],
            allowed_root=self.tmp,
        )
        txt = target.read_text(encoding="utf-8")
        self.assertEqual(txt, "cast_id,oxygen_umol_kg\nC1,\nC2,\n")

    def test_path_escape_rejected(self) -> None:
        root = self.tmp / "sandbox"
        root.mkdir()
        with self.assertRaises(PathSecurityError):
            ensure_safe_path(root / ".." / "outside.txt", allowed_root=root)

    def test_symlink_rejected_when_supported(self) -> None:
        real_file = self.tmp / "real.txt"
        atomic_write_text(real_file, "ok\n", allowed_root=self.tmp)
        link_file = self.tmp / "link.txt"
        try:
            os.symlink(str(real_file), str(link_file))
        except (OSError, NotImplementedError):
            # Windows without SeCreateSymbolicLinkPrivilege: test path containment directly
            with self.assertRaises(PathSecurityError):
                ensure_safe_path(self.tmp / ".." / "escape.txt", allowed_root=self.tmp)
            return
        with self.assertRaises(PathSecurityError):
            ensure_safe_path(link_file, allowed_root=self.tmp)

    def test_discover_resources_yaml_all_three_paths(self) -> None:
        app_dir = self.tmp / "app"
        inp_dir = self.tmp / "input"
        cwd_dir = self.tmp / "cwd"
        for d in (app_dir / "environment", inp_dir / "environment", cwd_dir / "inbox" / "environment"):
            d.mkdir(parents=True)
        atomic_write_text(app_dir / "environment" / "resources.yaml", "vessel: Atlantis\n")
        atomic_write_text(inp_dir / "environment" / "resources.yaml", "transect: P16S\n")
        atomic_write_text(cwd_dir / "inbox" / "environment" / "resources.yaml", "buoy_count: 12\n")
        info = discover_resources_yaml(input_dir=inp_dir, app_dir=app_dir, cwd=cwd_dir)
        self.assertGreaterEqual(len(info["found"]), 3)
        checked_norm = [p.replace("\\", "/") for p in info["checked_paths"]]
        self.assertTrue(any("/app/environment/resources.yaml" in p for p in checked_norm))
        self.assertTrue(any("/input/environment/resources.yaml" in p for p in checked_norm))
        self.assertTrue(any("inbox/environment/resources.yaml" in p for p in checked_norm))

    def test_yaml_stdlib_fallback_parser(self) -> None:
        sample = "cruise: GO_SHIP_S04P\ndepth_max: 5200\nactive: true\nsensors:\n  - CTD\n  - O2_optode\n"
        parsed = parse_yaml_fallback(sample)
        self.assertEqual(parsed["cruise"], "GO_SHIP_S04P")
        self.assertEqual(parsed["depth_max"], 5200)
        self.assertIs(parsed["active"], True)
        self.assertEqual(parsed["sensors"], ["CTD", "O2_optode"])

    def test_load_tabular_source_tsv_and_json(self) -> None:
        tsv_p = self.tmp / "ctd.tsv"
        atomic_write_text(tsv_p, "cast\to2\nC1\t210.5\nC2\t\n")
        cols, rows, meta = load_tabular_source(tsv_p, allowed_root=self.tmp)
        self.assertEqual(cols, ["cast", "o2"])
        self.assertEqual(rows[1]["o2"], "")
        self.assertEqual(meta["source_format"], "tsv")

        js_p = self.tmp / "ctd.json"
        atomic_write_json(js_p, {"rows": [{"cast": "C1", "psu": 34.6}, {"cast": "C2", "psu": None}]})
        jcols, jrows, _ = load_tabular_source(js_p, allowed_root=self.tmp)
        self.assertEqual(jcols, ["cast", "psu"])
        self.assertEqual(jrows[1]["psu"], "")


if __name__ == "__main__":
    unittest.main()
