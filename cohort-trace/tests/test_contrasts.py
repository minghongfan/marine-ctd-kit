import sys; sys.dont_write_bytecode = True
import math
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from contrasts import summarize
except ImportError as exc:
    raise RuntimeError("The cohort analysis library must accompany the tests") from exc
finally:
    sys.path.pop(0)


def readings(coating, millivolts):
    return [dict(id=f"{coating}-{i:03d}", group=coating, value=x)
            for i, x in enumerate(millivolts, 1)]


class ElectrodeContrasts(unittest.TestCase):
    def test_groupwise_screen_preserves_primary_and_declared_direction(self):
        rows = readings("Cu", [97, 98, 99, 100, 126]) + readings("Ni", [300, 301, 302])
        report = summarize(rows[::-1], ["Ni", "Cu"], 1.5)
        self.assertEqual(report["flagged"], ["Cu-005"])
        self.assertEqual(report["fences"], [{"label": "Ni", "low": None, "high": None},
                                            {"label": "Cu", "low": 95, "high": 103}])
        a, b = report["primary"], report["sensitivity"]
        self.assertEqual((a["n"], b["n"]), (8, 7))
        self.assertEqual((a["difference"], b["difference"]), (197, 202.5))
        self.assertEqual(a["groups"][1]["median"], 99)
        self.assertAlmostEqual(b["groups"][1]["sd"], math.sqrt(5/3))
        self.assertEqual(b["groups"][1]["ids"], [r["id"] for r in rows[:4]])
        self.assertEqual(report, summarize(rows, ["Ni", "Cu"], 1.5))

    def test_inclusive_quartiles_and_observations_on_the_fences(self):
        rows = readings("Fe", [0, 4, 6, 10])
        result = summarize(rows, ["Fe"], .75)
        self.assertEqual(result["fences"], [{"label": "Fe", "low": 0, "high": 10}])
        self.assertEqual(result["primary"], result["sensitivity"])
        self.assertIsNone(result["primary"]["difference"])
        self.assertEqual(summarize(rows, ["Fe"], .5)["flagged"], ["Fe-001", "Fe-004"])

    def test_zero_iqr_singleton_and_multiple_groups(self):
        rows = readings("Co", [90, 90, 90, 90, 92]) + readings("Pt", [75]) + readings("Zn", [-5, 5])
        result = summarize(rows, ["Co", "Zn", "Pt"], 1.5)
        self.assertEqual(result["flagged"], ["Co-005"])
        self.assertIsNone(result["sensitivity"]["difference"])
        co, zn, pt = result["sensitivity"]["groups"]
        self.assertEqual((co["sd"], zn["median"], pt["mean"]), (0, 0, 75))
        self.assertIsNone(pt["sd"])

    def test_invalid_membership_measurements_and_fences(self):
        row = readings("Mo", [41])[0]
        for rows, levels in [([row, row], ["Mo"]), ([dict(row, id=" ")], ["Mo"]),
                             ([row], ["Mo", "Mo"]), ([row], ["Mo", "Pd"]), ([row], ["Pd"])]:
            with self.subTest(rows=rows, levels=levels), self.assertRaises(ValueError):
                summarize(rows, levels, 1.5)
        for bad in [None, True, "40", math.inf, -math.inf, math.nan]:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                summarize([dict(row, value=bad)], ["Mo"], 1.5)
        for bad in [0, -1, False, math.nan, math.inf]:
            with self.subTest(fence=bad), self.assertRaises(ValueError):
                summarize([row], ["Mo"], bad)
