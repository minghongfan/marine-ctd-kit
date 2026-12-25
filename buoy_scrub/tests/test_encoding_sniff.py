import sys; sys.dont_write_bytecode = True
"""Unit tests for core.encoding_sniff (multi-encoding, delimiters, JSON, SQLite, security)."""

import json
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.encoding_sniff import (
    PathSecurityError,
    detect_delimiter,
    ensure_safe_path,
    load_table,
    open_readonly_sqlite,
    profile_table,
    sha256_file,
    sniff_encoding,
)


class TestEncodingSniff(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.gettempdir()).resolve() / ("buoy_ut_enc_" + secrets.token_hex(6))
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def test_sniff_utf8_bom(self) -> None:
        raw = b"\xef\xbb\xbfcast_id,salinity_psu\nA1,34.5\n"
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "utf-8-sig")
        self.assertTrue(text.startswith("cast_id,"))

    def test_sniff_utf16_le_with_bom(self) -> None:
        raw = "cast_id\tpressure_dbar\nC1\t100.5\n".encode("utf-16")
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "utf-16")
        self.assertIn("pressure_dbar", text)

    def test_sniff_utf16_be_with_bom(self) -> None:
        raw = b"\xfe\xff" + "cast_id,temp_degc\nC2,1.8\n".encode("utf-16-be")
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "utf-16")
        self.assertIn("temp_degc", text)

    def test_sniff_bomless_utf16_le(self) -> None:
        raw = "cast_id,o2_umol_l\nC3,210.2\n".encode("utf-16-le")
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "utf-16-le")
        self.assertIn("210.2", text)

    def test_sniff_bomless_utf16_be(self) -> None:
        raw = "cast_id,o2_umol_l\nC4,199.1\n".encode("utf-16-be")
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "utf-16-be")
        self.assertIn("199.1", text)

    def test_sniff_gb18030_multibyte(self) -> None:
        label = "Mooring-\u5357\u6d77\u6f5c\u6807"
        raw = ("cast_id,remark\nG1," + label + "\n").encode("gb18030")
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "gb18030")
        self.assertIn(label, text)

    def test_sniff_plain_utf8(self) -> None:
        raw = "cast_id,temp_degc\nU1,3.14\n".encode("utf-8")
        enc, text, _ = sniff_encoding(raw)
        self.assertEqual(enc, "utf-8")
        self.assertIn("3.14", text)

    def test_detect_delimiters_comma_tab_semicolon_pipe(self) -> None:
        for delim in (",", "\t", ";", "|"):
            sample = delim.join(["cast_id", "pressure_dbar", "salinity_psu"]) + "\n"
            sample += delim.join(["X1", "10.0", "35.1"]) + "\n"
            sample += delim.join(["X2", "20.0", "35.2"]) + "\n"
            detected, _ = detect_delimiter(sample)
            self.assertEqual(detected, delim)

    def test_load_ragged_csv_emits_warning(self) -> None:
        p = self.tmp / "ragged.csv"
        p.write_text("cast_id,pressure_dbar,salinity_psu\nR1,10.0\nR2,20.0,34.8,EXTRA\n", encoding="utf-8")
        tbl = load_table(p, allowed_root=self.tmp)
        self.assertEqual(len(tbl["rows"]), 2)
        self.assertEqual(tbl["rows"][0], ["R1", "10.0", ""])
        self.assertTrue(any("ragged" in w.lower() for w in tbl["warnings"]))

    def test_load_json_array_and_float_string_precision(self) -> None:
        p = self.tmp / "casts.json"
        p.write_text('[{"cast_id":"J1","pressure_dbar":100.30,"o2_umol_l":0.0}]\n', encoding="utf-8")
        tbl = load_table(p, allowed_root=self.tmp)
        self.assertEqual(tbl["format"], "json_array")
        self.assertEqual(tbl["rows"][0], ["J1", "100.30", "0.0"])

    def test_load_json_nested_envelope_and_null_vs_absent(self) -> None:
        p = self.tmp / "nested.json"
        p.write_text(
            json.dumps(
                {
                    "station": "HOT-ALOHA",
                    "records": [
                        {"cast_id": "H1", "salinity_psu": 35.1, "o2_umol_l": None},
                        {"cast_id": "H2", "salinity_psu": 35.2},
                    ],
                }
            ),
            encoding="utf-8",
        )
        tbl = load_table(p, allowed_root=self.tmp)
        self.assertEqual(tbl["format"], "json_nested:records")
        self.assertEqual(tbl["rows"][0][2], "null")
        self.assertEqual(tbl["rows"][1][2], "")

    def test_load_ndjson_in_json(self) -> None:
        p = self.tmp / "stream.json"
        p.write_text(
            '{"cast_id":"N1","depth_m":500}\n{"cast_id":"N2","depth_m":1000}\n',
            encoding="utf-8",
        )
        tbl = load_table(p, allowed_root=self.tmp)
        self.assertEqual(tbl["format"], "ndjson")
        self.assertEqual(len(tbl["rows"]), 2)

    def test_load_sqlite_readonly_and_authorizer_blocks_writes(self) -> None:
        db = self.tmp / "buoy_ro.sqlite"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE mooring_obs (cast_id TEXT, pressure_dbar REAL)")
        conn.execute("INSERT INTO mooring_obs VALUES ('M1', 120.5)")
        conn.execute("INSERT INTO mooring_obs VALUES ('M2', NULL)")
        conn.commit()
        conn.close()

        h_before = sha256_file(db)
        ro = open_readonly_sqlite(db, allowed_root=self.tmp)
        try:
            for sql in (
                "INSERT INTO mooring_obs VALUES ('M3', 1.0)",
                "UPDATE mooring_obs SET pressure_dbar = 0",
                "DELETE FROM mooring_obs",
                "DROP TABLE mooring_obs",
                "CREATE TABLE evil (x INT)",
                "ATTACH DATABASE ':memory:' AS mem",
            ):
                with self.assertRaises(sqlite3.DatabaseError):
                    ro.execute(sql)
        finally:
            ro.close()

        tbl = load_table(db, allowed_root=self.tmp)
        self.assertEqual(tbl["table_name"], "mooring_obs")
        self.assertEqual(tbl["rows"][1], ["M2", ""])
        self.assertEqual(sha256_file(db), h_before)

    def test_load_sqlite_multiple_tables_default_and_explicit(self) -> None:
        db = self.tmp / "multi.sqlite"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE zeta_casts (id TEXT, v REAL)")
        conn.execute("CREATE TABLE alpha_casts (id TEXT, v REAL)")
        conn.execute("INSERT INTO alpha_casts VALUES ('A1', 1.5)")
        conn.execute("INSERT INTO zeta_casts VALUES ('Z1', 9.5)")
        conn.commit()
        conn.close()

        t_def = load_table(db, allowed_root=self.tmp)
        self.assertEqual(t_def["table_name"], "alpha_casts")
        self.assertEqual(t_def["available_tables"], ["alpha_casts", "zeta_casts"])
        self.assertTrue(len(t_def["warnings"]) >= 1)

        t_exp = load_table(db, table_name="zeta_casts", allowed_root=self.tmp)
        self.assertEqual(t_exp["table_name"], "zeta_casts")
        self.assertEqual(t_exp["rows"][0][0], "Z1")

    def test_ensure_safe_path_rejects_escape_and_nul(self) -> None:
        with self.assertRaises(PathSecurityError):
            ensure_safe_path("../escape.csv", allowed_root=self.tmp)
        with self.assertRaises(PathSecurityError):
            ensure_safe_path("bad\x00name.csv", allowed_root=self.tmp)
        with self.assertRaises(PathSecurityError):
            ensure_safe_path("", allowed_root=self.tmp)

    def test_profile_table_detects_sentinels_true_zeros_and_candidate_pk(self) -> None:
        p = self.tmp / "prof.csv"
        p.write_text(
            "cast_id,pressure_dbar,o2_umol_l\n"
            "P1,0.0,0.00\n"
            "P2,10.0,-999\n"
            "P3,20.0,NA\n"
            "P4,30.0,205.5\n",
            encoding="utf-8",
        )
        tbl = load_table(p, allowed_root=self.tmp)
        prof = profile_table(tbl)
        self.assertEqual(prof["row_count"], 4)
        self.assertIn("o2_umol_l", prof["detected_sentinels"])
        self.assertEqual(prof["candidate_primary_keys"][0]["columns"], ["cast_id"])
        p_col = [c for c in prof["columns"] if c["column"] == "pressure_dbar"][0]
        self.assertEqual(p_col["true_zero_count"], 1)
        self.assertEqual(p_col["unit_hint"], "dbar")


if __name__ == "__main__":
    unittest.main()
