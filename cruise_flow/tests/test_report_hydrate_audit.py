import sys; sys.dont_write_bytecode = True
"""Tests for Stage 4 figures, Stage 5 {{metric_key}} hydration, reproduce.py, and audit."""

import json
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core import report_hydrate as rh
from core.io_safety import atomic_write_text, cleanup_temp_dir, make_temp_dir
from selftest.ocean_probes import _build_synthetic_expedition
from tools import cruise_flow


class TestReportHydrateAndAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_temp_dir("cmf_test_rh_")
        self.in_dir = self.tmp / "in"
        self.work_dir = self.tmp / "work"
        self.out_dir = self.tmp / "out"
        self.spec_path = _build_synthetic_expedition(self.in_dir, strict_contract=False)

    def tearDown(self) -> None:
        cleanup_temp_dir(self.tmp)

    def _run_pipeline(self) -> None:
        rc = cruise_flow.main([
            "run", "--input-dir", str(self.in_dir), "--spec", str(self.spec_path),
            "--work-dir", str(self.work_dir), "--output-dir", str(self.out_dir),
        ])
        self.assertEqual(rc, 0)

    def test_01_svg_figures_embed_okabe_ito_zero_baseline_and_data_hash(self) -> None:
        self._run_pipeline()
        art = self.work_dir / "artifacts"
        cleaning = json.loads((art / "cleaning_summary.json").read_text(encoding="utf-8"))
        dhash = cleaning["cleaned_csv_sha256"]
        svg1 = (art / "figures" / "fig1_group_comparison.svg").read_text(encoding="utf-8")
        svg2 = (art / "figures" / "fig2_regression_scatter.svg").read_text(encoding="utf-8")
        self.assertIn(dhash, svg1)
        self.assertIn(dhash, svg2)
        self.assertIn("#0072B2", svg1)
        self.assertIn("95% Student-t CI", svg1)
        self.assertIn("Zero-baseline", svg1)

    def test_02_figures_graceful_fallback_without_matplotlib(self) -> None:
        self._run_pipeline()
        art = self.work_dir / "artifacts"
        cleaning = json.loads((art / "cleaning_summary.json").read_text(encoding="utf-8"))
        stats_sum = json.loads((art / "stats_summary.json").read_text(encoding="utf-8"))
        import csv, io
        cleaned_rows = list(csv.DictReader(io.StringIO((art / "cleaned.csv").read_text(encoding="utf-8"))))

        orig_has, orig_plt = rh.HAS_MATPLOTLIB, rh._plt
        try:
            rh.HAS_MATPLOTLIB = False
            rh._plt = None
            manifest, warns = rh.generate_stage4_figures(
                cleaned_rows, stats_sum, cleaning["cleaned_csv_sha256"], self.tmp / "nompl"
            )
        finally:
            rh.HAS_MATPLOTLIB, rh._plt = orig_has, orig_plt

        self.assertEqual(len(manifest["svg_files"]), 2)
        self.assertEqual(manifest["png_files"], [])
        self.assertTrue(any("matplotlib" in w.lower() for w in warns))

    def test_03_hydrate_report_emits_manifest_and_zero_placeholders(self) -> None:
        self._run_pipeline()
        art = self.work_dir / "artifacts"
        report_text = (art / "report.md").read_text(encoding="utf-8")
        manifest = json.loads((art / "hydration_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(rh.PLACEHOLDER_RE.findall(report_text), [])
        self.assertGreater(manifest["hydrated_count"], 50)
        self.assertIn("reg_slope", manifest["unique_keys_hydrated"])

    def test_04_hydrate_raises_on_missing_registry_key(self) -> None:
        reg = {"cleaned_data_sha256": "abc", "metrics": {"known_key": {"value": 1, "formatted": "1", "kind": "int"}}}
        with self.assertRaises(rh.HydrationError):
            rh.hydrate_report(reg, self.tmp / "bad_tpl", template_text="Value={{known_key}} Missing={{nope}}\n")

    def test_05_reproduce_script_has_bytecode_off_line1(self) -> None:
        self._run_pipeline()
        repro = (self.work_dir / "artifacts" / "reproduce.py").read_text(encoding="utf-8")
        self.assertEqual(repro.splitlines()[0], "import sys; sys.dont_write_bytecode = True")

    def test_06_independent_audit_passes_clean_run(self) -> None:
        self._run_pipeline()
        rep = rh.run_independent_audit(self.work_dir, self.out_dir)
        self.assertTrue(rep["passed"], rep["failed_checks"])
        self.assertEqual(rep["failed_checks"], [])

    def test_07_audit_detects_tampered_number_in_report(self) -> None:
        self._run_pipeline()
        art = self.work_dir / "artifacts"
        reg = json.loads((art / "metrics_registry.json").read_text(encoding="utf-8"))
        rpath = art / "report.md"
        orig = rpath.read_text(encoding="utf-8")
        slope_str = reg["metrics"]["reg_slope"]["formatted"]
        atomic_write_text(rpath, orig.replace(slope_str, "123.4567", 1))
        rep = rh.run_independent_audit(self.work_dir, self.out_dir)
        self.assertFalse(rep["passed"])
        self.assertIn("zero_report_vs_registry_drift", {c["check"] for c in rep["failed_checks"]})

    def test_08_audit_detects_unresolved_placeholder_in_report(self) -> None:
        self._run_pipeline()
        rpath = self.work_dir / "artifacts" / "report.md"
        atomic_write_text(rpath, rpath.read_text(encoding="utf-8") + "\nLeftover {{unfilled_metric}}\n")
        rep = rh.run_independent_audit(self.work_dir, self.out_dir)
        self.assertFalse(rep["passed"])
        self.assertIn("zero_unresolved_placeholders", {c["check"] for c in rep["failed_checks"]})

    def test_09_audit_detects_zero_fill_tampering_in_cleaned_csv(self) -> None:
        self._run_pipeline()
        cpath = self.work_dir / "artifacts" / "cleaned.csv"
        text = cpath.read_text(encoding="utf-8")
        # Replace a blank missing cell on row B006 (originally -999 -> blank) with 0.0.
        tampered = text.replace("181.2,,0.03", "181.2,0.0,0.03", 1)
        self.assertNotEqual(text, tampered)
        atomic_write_text(cpath, tampered)
        rep = rh.run_independent_audit(self.work_dir, self.out_dir)
        self.assertFalse(rep["passed"])
        failed = {c["check"] for c in rep["failed_checks"]}
        self.assertIn("no_zero_fill_on_missing_or_invalid", failed)
        self.assertIn("cleaned_sha256_consistent", failed)

    def test_10_audit_detects_svg_data_hash_mismatch(self) -> None:
        self._run_pipeline()
        svg_path = self.work_dir / "artifacts" / "figures" / "fig1_group_comparison.svg"
        cleaning = json.loads((self.work_dir / "artifacts" / "cleaning_summary.json").read_text(encoding="utf-8"))
        dhash = cleaning["cleaned_csv_sha256"]
        atomic_write_text(svg_path, svg_path.read_text(encoding="utf-8").replace(dhash, "0" * 64))
        rep = rh.run_independent_audit(self.work_dir, self.out_dir)
        self.assertFalse(rep["passed"])
        self.assertIn("figures_data_hash_and_format", {c["check"] for c in rep["failed_checks"]})

    def test_11_audit_detects_stats_summary_tampering(self) -> None:
        self._run_pipeline()
        spath = self.work_dir / "artifacts" / "stats_summary.json"
        stats = json.loads(spath.read_text(encoding="utf-8"))
        stats["regression"]["coefficients"][1]["se_hc3"] += 5.0
        atomic_write_text(spath, json.dumps(stats, indent=2) + "\n")
        rep = rh.run_independent_audit(self.work_dir, self.out_dir)
        self.assertFalse(rep["passed"])
        self.assertIn("dual_track_stats_recomputation", {c["check"] for c in rep["failed_checks"]})


if __name__ == "__main__":
    unittest.main()
