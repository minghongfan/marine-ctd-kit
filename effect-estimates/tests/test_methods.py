import sys; sys.dont_write_bytecode = True
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    import estimate as engine
    import recheck as verifier
    import numpy as np
except ImportError as exc:
    raise RuntimeError("Install NumPy and SciPy to test inference") from exc
finally:
    sys.path.pop(0)


class Methods(unittest.TestCase):
    def test_holm_family_excludes_diagnostics(self):
        self.assertEqual(engine.adjust({"a": {"rank_p": .04, "welch_p": .01, "levene_p": .001},
                                        "b": {"p": .02, "reset_p": .009}}),
                         {"a.welch_p": .03, "b.p": .04, "a.rank_p": .04})

    def test_cook_sensitivity_is_an_actual_refit(self):
        x = np.arange(12, dtype=float)
        y = 41 + 2*x + np.array([0, .5, -.2, .7, .1, -.6, .3, -.9, .8, -.4, .1, 17])
        ids = list(range(101, 113))
        fit = engine.regression(x, y, ids)
        self.assertIn(112, fit["influential"])
        self.assertLess(fit["refit"]["slope"], fit["slope"])
        self.assertTrue(0 <= fit["reset_p"] <= 1)
        verifier.verify_regression(x, y, ids, fit)
        fit["refit"]["ci95"][1] += 1
        with self.assertRaises(ValueError):
            verifier.verify_regression(x, y, ids, fit)

    def test_unbounded_odds_and_risk_interval(self):
        result = engine.binary([np.ones(6), np.array([1, 0, 0, 0, 0, 0])])
        self.assertIsNone(result["odds_ratio"])
        self.assertIsNone(result["or_ci95"][1])
        self.assertLess(result["rd_ci95"][0], result["risk_difference"])
        self.assertLessEqual(result["rd_ci95"][1], 1)

    def test_exclusions_keep_source_indices(self):
        rows = [{"lot": "A", "flux": s} for s in ("0", "-999", "NA", "17.1")]
        rows += [{"lot": "B", "flux": s} for s in ("18", "19", "21")]
        task = dict(y="flux", group="lot", levels=["A", "B"], method="two", missing_y=["-999"])
        groups, report = engine.members(rows, task, [])
        self.assertEqual(report["included"], [1, 4, 5, 6, 7])
        self.assertEqual(list(groups[0]), [0., 17.1])
        with self.assertRaises(ValueError):
            engine.members(rows, dict(method="ols", x="lot", y="flux"), ["lot"])

    def test_ties_and_bootstrap_reproducibility(self):
        groups = [np.array([76., 83., 83., 87., 94.]), np.array([75., 77., 83., 84., 90.])]
        report = engine.compare(groups, True, 930)
        self.assertEqual(report, engine.compare(groups, True, 930))
        verifier.contrast(groups, report)
        self.assertTrue(all(0 <= g["shapiro_p"] <= 1 for g in report["groups"]))
        self.assertTrue(0 <= report["levene_p"] <= 1)
        self.assertGreater(report["rank_ci95"][1], report["rank_ci95"][0])
        with self.assertRaises(ValueError):
            engine.diagnostics([np.ones(7), groups[0]])

    def test_sqlite_identifier_is_not_a_query(self):
        with case_scratch() as folder:
            db = Path(folder)/"assay.sqlite"
            db.touch()
            with self.assertRaises(ValueError):
                engine.dataset(db.parent, db.name, "m; DELETE FROM m")
            self.assertEqual(db.read_bytes(), b"")
