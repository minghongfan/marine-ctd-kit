import sys; sys.dont_write_bytecode = True
import csv
import hashlib
import json
import sqlite3
import statistics
import subprocess
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)


TOOLS = Path(__file__).resolve().parents[1] / "scripts"


def save(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode())


def digests(folder):
    return {f.name: hashlib.sha256(f.read_bytes()).digest() for f in folder.iterdir() if f.is_file()}


class PermeationStudy(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [temp/p for p in ("raw", "scratch", "delivery")]
        self.src.mkdir()
        self.work.mkdir()
        self.db = self.src/"bench.db"
        self.flux = self.src/"flux.tsv"
        self.materials = [(f"{i:03}", "PES" if i <= 5 else "PAN", "ok") for i in range(1, 11)]
        self.materials += [("011", "PAN", "leak"), ("012", "PES", "ok")]
        films = ["id,material,qc"] + [",".join(r) for r in self.materials]
        (self.src/"films.csv").write_bytes(("\n".join(films)+"\n").encode())
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE films(id TEXT, material TEXT, qc TEXT)")
            db.executemany("INSERT INTO films VALUES (?,?,?)", reversed(self.materials))
            db.commit()
        self.first, self.second = [30, 31, 32, 33, 75], [24, 25, 26, 27, 28]
        readings = [f"{i:03}\t{v}" for i, v in enumerate(self.first+self.second, 1)]
        # The unpadded sample is a distinct specimen, present only on the instrument.
        self.flux.write_bytes(("sample\tvalue\n1\t44\n011\t170\n"+"\n".join(reversed(readings))+"\n").encode())
        self.contract = dict(count="integer", delta="number", summary="object", graph="string", report="string")
        save(self.src/"case.json", dict(case_id="membrane-004", output_contract=self.contract))
        (self.src/"task.md").write_bytes(b"Compare water flux for PES and PAN membranes. Exclude failed leak tests.")
        self.plan = dict(tables=[
            dict(tag="film", file="films.csv", key="id", mirrors=[dict(file="bench.db", table="films")]),
            dict(tag="flux", file="flux.tsv", key="sample")],
            group="film.material", outcome="flux.value", unit="LMH", levels=["PES", "PAN"],
            qc=[dict(column="film.qc", accept=["ok"])], fence=1.5,
            delivery=dict(count="$primary.n", delta="$sensitivity.difference",
                          summary=dict(pes="$primary.groups.0.mean", omitted="$excluded"),
                          graph="comparison.svg", report="analysis.md"))

    def read(self, name):
        return json.loads((self.out/name).read_bytes())

    def invoke(self, tool="publish", ok=True):
        if tool == "publish":
            save(self.work/"study.json", self.plan)
        before = digests(self.src)
        run = subprocess.run([sys.executable, "-B", TOOLS/(tool+".py"), "-i", self.src, "-w", self.work,
                              "-o", self.out], capture_output=True)
        self.assertEqual(digests(self.src), before)
        self.assertEqual(run.returncode == 0, ok, run.stdout + run.stderr)
        result = self.read("result.json")
        self.assertEqual(result["case_id"], "membrane-004")
        self.assertTrue(self.contract.keys() <= result.keys())
        self.assertEqual(result["status"], "completed" if ok else "partial")
        self.assertIs(self.read("delivery_check.json")["ok"], ok)
        return result

    def test_cli_help(self):
        for name in ("publish", "confirm"):
            proc = subprocess.run([sys.executable, "-B", TOOLS/(name+".py"), "--help"], capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(b"usage:", proc.stdout)

    def test_joined_cohort_and_sensitivity(self):
        result = self.invoke()
        metrics = self.read("metrics.json")
        self.assertEqual(result["count"], 10)
        self.assertAlmostEqual(result["delta"], 5.5)
        self.assertEqual(result["summary"], {"pes": 40.2, "omitted": 3})
        self.assertEqual(metrics["flagged"], ["005"])
        for stage, sample in (("primary", self.first), ("sensitivity", self.first[:-1])):
            run = metrics[stage]
            self.assertEqual(run["n"], len(sample) + 5)
            self.assertAlmostEqual(run["difference"], statistics.mean(sample)-statistics.mean(self.second))
            self.assertEqual([g["label"] for g in run["groups"]], ["PES", "PAN"])
            for group, values in zip(run["groups"], [sample, self.second]):
                self.assertEqual(group["n"], len(values))
                self.assertAlmostEqual(group["mean"], statistics.mean(values))
                self.assertAlmostEqual(group["sd"], statistics.stdev(values))
                self.assertEqual(group["median"], statistics.median(values))
            self.assertCountEqual(run["groups"][0]["ids"], [f"{i:03}" for i in range(1, len(sample)+1)])
        report = (self.out/result["report"]).read_text(encoding="utf-8")
        figure = ET.parse(self.out/result["graph"])
        self.assertIn("LMH", report)
        self.assertIn("LMH", "".join(figure.getroot().itertext()))
        self.assertEqual(self.invoke("confirm"), result)

    def test_exclusions_cover_both_sides_of_join_and_qc(self):
        self.invoke()
        with (self.out/"exclusions.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertCountEqual([(r["id"], r["stage"], r["reason"]) for r in rows], [
            ("1", "primary", "unmatched"), ("012", "primary", "unmatched"),
            ("011", "primary", "qc_fail"), ("005", "sensitivity", "outlier")])
        self.assertTrue(all(r["detail"].strip() for r in rows))
        with (self.out/"cohort.csv").open(encoding="utf-8", newline="") as f:
            self.assertCountEqual([r["id"] for r in csv.DictReader(f)], [f"{i:03}" for i in range(1, 11)])

    def test_equal_to_upper_fence_is_retained(self):
        self.flux.write_bytes(self.flux.read_bytes().replace(b"005\t75", b"005\t36"))
        self.invoke()
        summary = self.read("metrics.json")
        self.assertEqual(summary["flagged"], [])
        self.assertEqual(summary["primary"], summary["sensitivity"])

    def test_database_as_primary_and_csv_as_mirror(self):
        self.plan["tables"][0].update(file="bench.db", table="films", mirrors=[dict(file="films.csv")])
        self.assertEqual(self.invoke()["count"], 10)
        self.assertEqual(self.invoke("confirm")["delta"], 5.5)

    def test_disagreeing_and_duplicate_mirror_rows_block_delivery(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE films SET qc='leak' WHERE id='001'")
            db.commit()
        self.invoke(ok=False)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE films SET qc='ok' WHERE id='001'")
            db.execute("INSERT INTO films VALUES (?,?,?)", self.materials[0])
            db.commit()
        self.invoke(ok=False)

    def test_conflicting_repeated_measurement_is_not_averaged(self):
        self.flux.write_bytes(self.flux.read_bytes()+b"001\t39\n")
        self.invoke(ok=False)

    def test_composite_keys_and_outcome_exclusions(self):
        films = "batch,id,material,qc\n" + "".join(
            f"{lot},{i:02},{group},ok\n" for lot, group in (("Q", "PES"), ("T", "PAN")) for i in range(5))
        (self.src/"films.csv").write_bytes(films.encode())
        readings = [f"{i:02}\t{lot}\t{value}\n" for lot in ("Q", "T")
                    for i, value in enumerate(["0", "16", "-999", "<LOQ", "unreadable"])]
        self.flux.write_bytes(("sample\tlot\tvalue\n"+"".join(readings)).encode())
        films, flux = self.plan["tables"]
        films.update(key=["batch", "id"], mirrors=[])
        flux.update(key=["lot", "sample"])
        self.plan["missing"] = ["-999"]
        result = self.invoke()
        self.assertEqual(result["count"], 4)
        self.assertEqual(result["summary"], {"pes": 8, "omitted": 6})
        with (self.out/"exclusions.csv").open(encoding="utf-8", newline="") as f:
            drops = {tuple(json.loads(r["id"])): r["reason"] for r in csv.DictReader(f)}
        self.assertEqual(drops, {(lot, ident): "invalid_outcome" if ident == "04" else "missing_outcome"
                                 for lot in ("Q", "T") for ident in ("02", "03", "04")})
        self.assertEqual(self.invoke("confirm"), result)

    def test_design_and_verification_record_are_checked(self):
        self.invoke()
        report = self.read("delivery_check.json")
        report["artifacts"]["comparison.svg"] = "wrong"
        save(self.out/"delivery_check.json", report)
        self.invoke("confirm", False)
        self.invoke()
        save(self.work/"study.json", dict(self.plan, fence=3))
        self.invoke("confirm", False)

    def test_empty_cohort_keeps_every_exclusion(self):
        self.plan["qc"][0]["accept"] = ["unobserved"]
        self.invoke(ok=False)
        with (self.out/"exclusions.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 13)
        self.assertEqual({r["id"] for r in rows}, {r[0] for r in self.materials} | {"1"})
        self.assertEqual(sum(r["reason"] == "qc_fail" for r in rows), 11)
        self.assertEqual(sum(r["reason"] == "unmatched" for r in rows), 2)

    def test_five_stages_replay_and_reject_changed_checkpoint(self):
        self.invoke()
        files = sorted((self.work/"checkpoints").glob("*/*.json"))
        self.assertEqual(len(files), 5)
        before = [p.read_bytes() for p in files]
        self.invoke("confirm")
        self.assertEqual(before, [p.read_bytes() for p in files])
        files[2].write_bytes(b"{}")
        self.invoke("confirm", False)
        self.assertEqual(files[2].read_bytes(), b"{}")

    def test_invalid_or_missing_delivery_reference(self):
        self.plan["delivery"].pop("count")
        self.invoke(ok=False)
        self.plan["delivery"]["count"] = "$primary.unavailable"
        self.invoke(ok=False)
        self.plan["delivery"].update(count="$primary.n", graph="made-up.svg")
        self.invoke(ok=False)

    def test_changed_source_invalidates_prior_delivery(self):
        self.invoke()
        self.flux.write_bytes(self.flux.read_bytes().replace(b"008\t26", b"008\t26.1"))
        self.invoke("confirm", False)

    def test_confirm_rejects_each_changed_artifact(self):
        for name in ("cohort.csv", "exclusions.csv", "analysis.md", "comparison.svg", "metrics.json", "result.json"):
            with self.subTest(file=name):
                self.invoke()
                path = self.out/name
                original = path.read_bytes()
                if name == "metrics.json":
                    metrics = self.read(name)
                    metrics["primary"]["groups"][0]["mean"] += .01
                    save(path, metrics)
                elif name == "result.json":
                    result = self.read(name)
                    result["delta"] += .1
                    save(path, result)
                elif name.endswith(".csv"):
                    path.write_bytes(original.replace(b"005", b"999"))
                else:
                    path.write_bytes(original.replace(b"LMH", b"mV"))
                self.assertNotEqual(original, path.read_bytes())
                self.invoke("confirm", False)
