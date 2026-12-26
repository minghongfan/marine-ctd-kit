import sys; sys.dont_write_bytecode = True
import hashlib
import json
import math
import re
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

TOOLS = Path(__file__).resolve().parents[1]/"scripts"


def write(file, data):
    file.write_bytes((json.dumps(data, ensure_ascii=False)+"\n").encode())


def fingerprint(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


class Coordinates(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        tmp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = (tmp/v for v in ("data", "work", "results"))
        self.src.mkdir()
        self.work.mkdir()
        self.db = self.src/"aging.sqlite"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE exposure(film TEXT, hours REAL, flux REAL)")
            db.executemany("INSERT INTO exposure VALUES(?,?,?)",
                           [(g, h, rate - h*.75) for g, rate in (("PES", 38), ("PVDF", 42))
                            for h in (3, 0, 1, 2)] + [("PES", 4, None)])
            db.commit()
        write(self.src/"case.json", dict(case_id="permeance-A", output_contract={"count": "integer"}))
        (self.src/"task.md").write_bytes(b"Show the flux response to immersion time for two polymer films.")
        self.plan = dict(source=self.db.name, table="exposure", x="hours", y="flux", series="film",
                         xlabel="Immersion time (h)", ylabel="Flux (LMH)", goal="trend", dpi=300,
                         caption="Water flux during immersion of PES and PVDF membranes under constant pressure.",
                         bind={"count": "$n"})

    def call(self, name="draw", ok=True):
        write(self.work/"figure.json", self.plan)
        before = fingerprint(self.db)
        run = subprocess.run([sys.executable, "-B", TOOLS/(name+".py"), "-i", self.src, "-w", self.work,
                              "-o", self.out], capture_output=True)
        self.assertEqual(before, fingerprint(self.db))
        self.assertEqual(run.returncode == 0, ok, run.stderr)
        result = json.loads((self.out/"result.json").read_bytes())
        self.assertEqual(result["status"], "completed" if ok else "partial")
        if ok:
            self.assertEqual(result["count"], 8)
            return json.loads((self.out/"plotted.json").read_bytes())
        return result["uncertainty"][0]

    def test_time_order_group_markers_and_database_lock(self):
        data = self.call()
        self.assertEqual(data["kind"], "line")
        self.assertEqual(data["excluded"], [9])
        self.assertEqual(len({g["marker"] for g in data["groups"]}), 2)
        for group in data["groups"]:
            self.assertEqual([x for _, x, _ in group["points"]], [0, 1, 2, 3])
        self.assertEqual(data, self.call("calibrate"))
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE exposure SET flux=40 WHERE hours=0")
            db.commit()
        self.assertIn("Source", self.call("calibrate", False))

    def test_scatter_and_invalid_time_encodings(self):
        self.plan.update(goal="association")
        self.assertEqual(self.call()["kind"], "scatter")
        self.plan.update(goal="compare", kind="bar", error="SEM")
        self.plan.pop("series")
        self.call(ok=False)
        self.plan.update(goal="trend", kind="line")
        self.plan.pop("error")
        self.assertIn("distinct ordered", self.call(ok=False))
        self.plan.update(table="exposure;DROP TABLE exposure")
        self.call(ok=False)

    def test_distribution_and_error_formulas(self):
        self.plan.pop("series")
        self.plan.update(x="film", xlabel="Membrane (polymer)", goal="distribution")
        self.assertEqual(self.call()["kind"], "strip")
        for mode, factor in (("SEM", 1), ("95% CI", 3.182446305284263)):
            self.plan.update(goal="compare", error=mode)
            result = self.call()
            self.assertEqual(result["kind"], "dot")
            self.assertAlmostEqual(result["groups"][0]["error"], math.sqrt(.9375)*factor/2)

    def test_rehashed_svg_still_requires_correct_positions(self):
        report = self.call()
        path = self.out/"figure.svg"
        svg = path.read_text(encoding="utf-8")
        start = svg.index('id="readings-0"')
        tail, changes = re.subn(r'(<use\b[^>]*?\sx=")[\d.]+(")', r'\g<1>20\2', svg[start:], count=1)
        self.assertEqual(changes, 1)
        path.write_bytes((svg[:start]+tail).encode())
        report["files"]["figure.svg"] = fingerprint(path)
        write(self.out/"plotted.json", report)
        self.assertIn("position", self.call("calibrate", False))

    def test_reject_low_resolution(self):
        self.plan.update(dpi=200)
        self.assertIn("DPI", self.call(ok=False))
