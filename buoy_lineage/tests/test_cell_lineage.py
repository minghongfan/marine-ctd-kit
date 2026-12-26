import sys; sys.dont_write_bytecode = True
"""Unit tests for core.cell_lineage (Decimal units, true zero, dedup, outliers, replay)."""

import csv
import secrets
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.cell_lineage import (
    LEDGER_FILENAMES,
    UnitConversionError,
    convert_decimal_unit,
    format_decimal,
    run_scrub_pipeline,
    verify_scrub_outputs,
)


class TestCellLineage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.gettempdir()).resolve() / ("buoy_ut_lin_" + secrets.token_hex(6))
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def _read_dicts(self, path: Path):
        with open(str(path), "r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def test_decimal_pressure_conversions_exact(self) -> None:
        self.assertEqual(format_decimal(convert_decimal_unit("100.3", "dbar", "MPa")), "1.003")
        self.assertEqual(format_decimal(convert_decimal_unit("1.003", "MPa", "dbar")), "100.3")
        self.assertEqual(format_decimal(convert_decimal_unit("10", "dbar", "kPa")), "100")
        self.assertEqual(format_decimal(convert_decimal_unit("1013.25", "hPa", "Pa")), "101325")
        self.assertEqual(format_decimal(convert_decimal_unit("25", "bar", "MPa")), "2.5")

    def test_decimal_temperature_conversions_exact(self) -> None:
        self.assertEqual(format_decimal(convert_decimal_unit("2.3", "degC", "K")), "275.45")
        self.assertEqual(format_decimal(convert_decimal_unit("273.15", "K", "\u00b0C")), "0")
        self.assertEqual(format_decimal(convert_decimal_unit("0", "degC", "degF")), "32")
        self.assertEqual(format_decimal(convert_decimal_unit("68", "degF", "degC")), "20")
        self.assertEqual(format_decimal(convert_decimal_unit("32", "degF", "K")), "273.15")

    def test_decimal_mass_and_oxygen_conversions_exact(self) -> None:
        self.assertEqual(format_decimal(convert_decimal_unit("0.0001", "mg/L", "\u00b5g/L")), "0.1")
        self.assertEqual(format_decimal(convert_decimal_unit("1.5", "g/L", "mg/L")), "1500")
        self.assertEqual(format_decimal(convert_decimal_unit("5.125", "mL/L", "\u00b5mol/L")), "228.88045")
        self.assertEqual(format_decimal(convert_decimal_unit("44.6596", "umol/L", "mL/L")), "1")
        self.assertEqual(format_decimal(convert_decimal_unit("215.4", "mmol/m3", "umol/L")), "215.4")
        self.assertEqual(format_decimal(convert_decimal_unit("100", "umol/L", "mg/L")), "3.19988")

    def test_decimal_velocity_length_conductivity_exact(self) -> None:
        self.assertEqual(format_decimal(convert_decimal_unit("12.5", "cm/s", "m/s")), "0.125")
        self.assertEqual(format_decimal(convert_decimal_unit("1.234", "km", "m")), "1234")
        self.assertEqual(format_decimal(convert_decimal_unit("50", "mS/cm", "S/m")), "5")
        self.assertEqual(format_decimal(convert_decimal_unit("3.6", "kn", "m/s")), "1.852")

    def test_decimal_custom_linear_and_quantize(self) -> None:
        res = convert_decimal_unit("100", linear={"scale": "0.0121", "offset": "-0.5808"}, quantize="0.001")
        self.assertEqual(format_decimal(res), "0.629")

    def test_decimal_incompatible_unit_raises(self) -> None:
        with self.assertRaises(UnitConversionError):
            convert_decimal_unit("10", "dbar", "degC")
        with self.assertRaises(UnitConversionError):
            convert_decimal_unit("10", "furlong", "m")

    def test_format_decimal_no_scientific_and_negative_zero(self) -> None:
        self.assertEqual(format_decimal(Decimal("100.00")), "100")
        self.assertEqual(format_decimal(Decimal("-0.000")), "0")
        self.assertEqual(format_decimal(Decimal("0.000100")), "0.0001")

    def test_true_zero_protected_and_never_classified_missing(self) -> None:
        src = self.tmp / "zeros.csv"
        src.write_text("cast_id,pressure_dbar,o2_umol_l\nZ1,0,0.00\nZ2,-0.0,0.0\n", encoding="utf-8")
        out = self.tmp / "out_z"
        rep = run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"]}, run_double_check=False)
        cleaned = self._read_dicts(out / "cleaned.csv")
        rq = self._read_dicts(out / "row_quality.csv")
        self.assertEqual(cleaned[0]["pressure_dbar"], "0")
        self.assertEqual(cleaned[0]["o2_umol_l"], "0")
        self.assertEqual(cleaned[1]["pressure_dbar"], "0")
        self.assertEqual(rq[0]["missing_cols"], "")
        self.assertEqual(rq[0]["invalid_or_sentinel_cols"], "")
        self.assertEqual(rep["metrics"]["true_zero_cells_preserved"], 4)

    def test_missing_and_sentinels_never_zero_filled(self) -> None:
        src = self.tmp / "sentinels.csv"
        src.write_text(
            "cast_id,temp_degc,salinity_psu,o2_umol_l\n"
            "S1,,NA,-999\n"
            "S2,   ,N/A,-9999\n"
            "S3,NaN,null,9999\n"
            "S4,None,.,-99.9\n"
            "S5,--,99999,missing\n",
            encoding="utf-8",
        )
        out = self.tmp / "out_s"
        run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"], "numeric_columns": ["temp_degc", "salinity_psu", "o2_umol_l"]}, run_double_check=False)
        cleaned = self._read_dicts(out / "cleaned.csv")
        for row in cleaned:
            for col in ("temp_degc", "salinity_psu", "o2_umol_l"):
                self.assertEqual(row[col], "", "Cell must stay blank, never zero-filled: " + repr(row))

    def test_custom_column_sentinel_and_zero_sentinel_guard(self) -> None:
        src = self.tmp / "custom_sent.csv"
        src.write_text("cast_id,chl_ug_l\nC1,0.0\nC2,-777\nC3,1.25\n", encoding="utf-8")
        out = self.tmp / "out_cs"
        rep = run_scrub_pipeline(
            src,
            out,
            spec={"primary_key": ["cast_id"], "column_sentinels": {"chl_ug_l": ["-777", "0"]}},
            run_double_check=False,
        )
        cleaned = self._read_dicts(out / "cleaned.csv")
        self.assertEqual(cleaned[0]["chl_ug_l"], "0")
        self.assertEqual(cleaned[1]["chl_ug_l"], "")
        self.assertTrue(any("true zero is protected" in w for w in rep["warnings"]))

    def test_non_numeric_invalid_cell_logged_and_blanked(self) -> None:
        src = self.tmp / "badnum.csv"
        src.write_text("cast_id,salinity_psu\nN1,34.5\nN2,ERR_PROBE\nN3,inf\n", encoding="utf-8")
        out = self.tmp / "out_bn"
        run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"], "numeric_columns": ["salinity_psu"]}, run_double_check=False)
        cleaned = self._read_dicts(out / "cleaned.csv")
        cl = self._read_dicts(out / "cell_changelog.csv")
        self.assertEqual(cleaned[1]["salinity_psu"], "")
        self.assertEqual(cleaned[2]["salinity_psu"], "")
        acts = [r["action"] for r in cl if r["column"] == "salinity_psu"]
        self.assertEqual(acts.count("invalid_to_blank"), 2)

    def test_pk_dedup_retain_with_flag_exact_vs_conflict(self) -> None:
        src = self.tmp / "dup.csv"
        src.write_text(
            "cast_id,salinity_psu\nD1,34.5\nD1,34.5\nD2,34.6\nD2,35.1\nD3,34.7\n",
            encoding="utf-8",
        )
        out = self.tmp / "out_ret"
        rep = run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"], "dedup_policy": "retain_with_flag"}, run_double_check=False)
        self.assertEqual(rep["rows_cleaned"], 5)
        rq = self._read_dicts(out / "row_quality.csv")
        self.assertEqual(rq[0]["duplicate_status"], "exact_duplicate_flagged")
        self.assertEqual(rq[2]["duplicate_status"], "pk_conflict_flagged")
        self.assertEqual(rq[4]["duplicate_status"], "unique")

    def test_pk_dedup_keep_first(self) -> None:
        src = self.tmp / "dup1.csv"
        src.write_text("cast_id,salinity_psu\nK1,34.1\nK1,34.9\nK2,35.0\n", encoding="utf-8")
        out = self.tmp / "out_kf"
        run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"], "dedup_policy": "keep_first"}, run_double_check=False)
        cleaned = self._read_dicts(out / "cleaned.csv")
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(cleaned[0]["salinity_psu"], "34.1")

    def test_pk_dedup_keep_last(self) -> None:
        src = self.tmp / "dup2.csv"
        src.write_text("cast_id,salinity_psu\nK1,34.1\nK1,34.9\nK2,35.0\n", encoding="utf-8")
        out = self.tmp / "out_kl"
        run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"], "dedup_policy": "keep_last"}, run_double_check=False)
        cleaned = self._read_dicts(out / "cleaned.csv")
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(cleaned[0]["salinity_psu"], "34.9")

    def test_pk_dedup_keep_most_complete_with_tiebreak(self) -> None:
        src = self.tmp / "dup3.csv"
        src.write_text(
            "cast_id,salinity_psu,o2_umol_l\n"
            "M1,34.1,\n"
            "M1,34.2,205.0\n"
            "M2,34.8,210.0\n"
            "M2,34.9,211.0\n",
            encoding="utf-8",
        )
        out = self.tmp / "out_kmc"
        run_scrub_pipeline(src, out, spec={"primary_key": ["cast_id"], "dedup_policy": "keep_most_complete"}, run_double_check=False)
        cleaned = {r["cast_id"]: r for r in self._read_dicts(out / "cleaned.csv")}
        self.assertEqual(cleaned["M1"]["o2_umol_l"], "205")
        self.assertEqual(cleaned["M2"]["salinity_psu"], "34.8")  # earliest row wins completeness tie

    def test_composite_primary_key_and_missing_pk_warning(self) -> None:
        src = self.tmp / "comp.csv"
        src.write_text(
            "buoy_id,depth_m,temp_degc\n"
            "B1,10,18.2\n"
            "B1,10,18.2\n"
            ",20,17.5\n",
            encoding="utf-8",
        )
        out = self.tmp / "out_comp"
        rep = run_scrub_pipeline(
            src,
            out,
            spec={"primary_key": ["buoy_id", "depth_m"], "dedup_policy": "keep_first"},
            run_double_check=False,
        )
        rq = self._read_dicts(out / "row_quality.csv")
        self.assertEqual(rq[2]["duplicate_status"], "pk_missing")
        self.assertEqual(rq[2]["kept_in_cleaned"], "true")
        self.assertTrue(any("missing primary key" in w.lower() for w in rep["warnings"]))

    def test_outliers_tukey_mod_z_and_range_bounds(self) -> None:
        src = self.tmp / "outl.csv"
        src.write_text(
            "cast_id,salinity_psu\n"
            "O1,34.50\nO2,34.52\nO3,34.55\nO4,34.53\nO5,34.51\nO6,34.54\nO7,55.00\n",
            encoding="utf-8",
        )
        out = self.tmp / "out_o"
        run_scrub_pipeline(
            src,
            out,
            spec={"primary_key": ["cast_id"], "bounds": {"salinity_psu": {"min": "30", "max": "42"}}},
            run_double_check=False,
        )
        rq = self._read_dicts(out / "row_quality.csv")
        flags = rq[6]["outlier_cols"]
        self.assertIn("range_high", flags)
        self.assertIn("tukey_high", flags)
        self.assertIn("mod_z_high", flags)
        # Outlier value preserved intact in cleaned.csv
        cleaned = self._read_dicts(out / "cleaned.csv")
        self.assertEqual(cleaned[6]["salinity_psu"], "55")

    def test_double_run_replay_zero_drift_and_tamper_detection(self) -> None:
        src = self.tmp / "rep.csv"
        src.write_text("cast_id,pressure_dbar\nR1,0.0\nR2,100.3\nR3,-999\n", encoding="utf-8")
        out = self.tmp / "out_rep"
        rep = run_scrub_pipeline(
            src,
            out,
            spec={
                "primary_key": ["cast_id"],
                "unit_conversions": {"pressure_dbar": {"from": "dbar", "to": "MPa", "target_column": "pressure_mpa"}},
            },
            emit_reproduce=True,
            run_double_check=True,
        )
        self.assertTrue(rep["double_run_replay"]["zero_drift"])
        for fname in LEDGER_FILENAMES:
            self.assertEqual(
                rep["double_run_replay"]["primary_sha256"][fname],
                rep["double_run_replay"]["replay_sha256"][fname],
            )
        # Tamper with row_quality.csv (preserve LF to isolate SHA-256 drift check)
        rq_path = out / "row_quality.csv"
        rq_path.write_bytes(rq_path.read_bytes() + b"99,FAKE,true,,,,,,\n")
        ver = verify_scrub_outputs(out)
        self.assertFalse(ver["zero_drift"])
        self.assertIn("row_quality.csv", ver["mismatched_files"])

    def test_streaming_bom_and_cross_chunk_crlf_detection(self) -> None:
        from core.encoding_sniff import stream_audit_utf8_lf_sha256

        # Place \r at exact 65535 byte index and \n at byte 65536 (across 64KB chunk boundary)
        boundary_file = self.tmp / "boundary_crlf.csv"
        boundary_file.write_bytes((b"a" * 65535) + b"\r\n" + b"b\n")
        scan = stream_audit_utf8_lf_sha256(boundary_file, chunk_size=65536)
        self.assertFalse(scan["has_bom"])
        self.assertTrue(scan["has_crlf"])

        bom_file = self.tmp / "bom.csv"
        bom_file.write_bytes(b"\xef\xbb\xbfa,b\n1,2\n")
        scan_bom = stream_audit_utf8_lf_sha256(bom_file, chunk_size=2)
        self.assertTrue(scan_bom["has_bom"])
        self.assertFalse(scan_bom["has_crlf"])

        clean_file = self.tmp / "clean.csv"
        clean_file.write_bytes(b"a,b\n1,2\n")
        scan_ok = stream_audit_utf8_lf_sha256(clean_file)
        self.assertFalse(scan_ok["has_bom"])
        self.assertFalse(scan_ok["has_crlf"])


if __name__ == "__main__":
    unittest.main()
