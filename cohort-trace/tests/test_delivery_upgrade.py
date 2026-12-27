"""End-to-end contract, source inventory, report and replay regressions."""
import csv
import hashlib
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
try:
    import evidence
    import figures_render
    import publish
    import roster
    import workflow
finally:
    sys.path.pop(0)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        scratch = workflow.scratch(dir=ROOT, prefix="long cohort fixture ")
        self.root = scratch.__enter__()
        self.addCleanup(scratch.__exit__, None, None, None)
        self.src, self.work, self.out = (self.root/p for p in ("input", "work", "output"))
        self.src.mkdir()
        self.work.mkdir()
        self.csv = self.src/"data.csv"
        self.csv.write_bytes(b"group,x,y\nA,1,10\nA,1,10\nB,2,13\nB,2,18\nC,3,20\nC,4,25\n")
        self.case = dict(case_id="offline", output_contract={})
        self.plan = dict(tables=[dict(file="data.csv", tag="data")],
                         analyses=[dict(analysis_id="avg", type="describe", outcome="y")])
        (self.src/"task.md").write_bytes(b"Report the recorded measurements by group.\n")
        self.save()

    def save(self):
        workflow.save(self.src/"case.json", self.case)
        workflow.save(self.work/"study.json", self.plan)

    def call(self, *options, tool="publish", code=0):
        proc = subprocess.run([sys.executable, "-B", ROOT/"scripts"/(tool+".py"), "-i", self.src,
                               "-w", self.work, "-o", self.out, *options], capture_output=True)
        self.assertNotIn(b"Traceback", proc.stderr)
        self.assertEqual(proc.returncode, code, (proc.stderr, proc.stdout))
        return json.loads(proc.stdout)

    def read(self, name):
        return workflow.read(self.out/name)

    def test_full_inventory_and_unpolluted_starter(self):
        self.csv.write_bytes(self.csv.read_bytes().replace(b"C,4,25", b"C,4,NA"))
        with closing(sqlite3.connect(self.src/"other.sqlite")) as conn:
            conn.executescript('CREATE TABLE "reading set"(sample_id TEXT, "height (mm)" REAL);'
                               'INSERT INTO "reading set" VALUES ("001", 1.2), ("002", 1.5);'
                               'CREATE TABLE blank(x REAL); CREATE VIEW ref AS SELECT * FROM blank;')
            conn.commit()
        (self.src/"signal.tsv").write_bytes("arm\treading\t单位\nA\t4.3\tmm\n".encode("utf-16"))
        (self.src/"broken.csv").write_bytes(b"x\n\xff\x80\n")
        sample = self.src/"uncommitted.db"
        sample.write_bytes((self.src/"other.sqlite").read_bytes())
        (self.src/"uncommitted.db-journal").write_bytes(b"pending")
        before = workflow.snapshot(self.src)
        original = (self.work/"study.json").read_bytes()
        self.call("--inspect")
        self.assertEqual(before, workflow.snapshot(self.src))
        self.assertEqual(original, (self.work/"study.json").read_bytes())
        starter = workflow.read(self.work/"study.starter.json")
        self.assertEqual(starter, dict(tables=[dict(file="data.csv", tag="data")], analysis_mode="exploratory"))
        for term in ("catalysts.csv", "metal", "rate", "mass", "specific_rate"):
            self.assertNotIn(term, json.dumps(starter))
        digest = (self.work/"study_digest.md").read_text(encoding="utf-8")
        for term in ("other.sqlite / reading set", "other.sqlite / blank", "height (mm)", "sample_id",
                     "| y | numeric | 1 | 4 |", "| 0 | 2 | yes |", "Exact duplicate rows = 1",
                     "| reading | numeric | 0 | 1 | no | mm |", "Empty table", "[blocked]", "WAL",
                     "broken.csv", "$analyses.", "{{analyses."):
            self.assertIn(term, digest)
        self.assertNotIn("other.sqlite / ref", digest)
        self.assertFalse(self.out.exists())

    def test_empty_then_reliable_key(self):
        self.csv.unlink()
        (self.work/"study.json").unlink()
        self.call("--inspect")
        self.assertEqual(workflow.read(self.work/"study.starter.json"), {})
        self.csv.write_bytes(b"id,energy\n001,0.3\n002,0.7\n")
        self.call("--inspect")
        self.assertEqual(workflow.read(self.work/"study.starter.json")["tables"][0]["key"], "id")

    def test_template_precision_neutrality_and_strict_parsing(self):
        self.csv.write_bytes(b"group,x,y\nA,1,0.0004\nB,2,0.0006\n")
        self.plan["report_template"] = "report_template.md"
        text = ("## 1. 清洗与统计（28 天，α=0.05）\n"
                "均值 {{analyses.avg.groups.All.mean:.2f}}，已对账 {{reconciliation.metrics_reconciled}}。\n")
        template = self.work/"report_template.md"
        template.write_bytes(text.encode())
        self.save()
        self.call()
        report = (self.out/"report.md").read_text(encoding="utf-8")
        self.assertIn("均值 0.0005，已对账 true。", report)
        self.assertTrue(report.startswith(text.splitlines()[0]))
        self.assertIn("机器审计附录", report)
        self.assertIn("SHA-256", report)
        self.assertIn("![avg]", report)
        self.assertIn("0.0005", publish.report(self.read("metrics.json")))
        graphic = (self.out/"figures/avg.svg").read_text(encoding="utf-8")
        for term in ("catalyst", "reactor"):
            self.assertNotIn(term, (report+graphic+publish.report(self.read("metrics.json"))).lower())
        for broken in ("{{unknown}}", "{{analyses.avg.n}", "a}}", "x{", "{{analyses.avg.n:999999f}}"):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                evidence.render_template(broken, self.read("metrics.json"))
        template.write_bytes((text + "\nAltered conclusion.\n").encode())
        self.call(tool="confirm", code=2)

    def test_binding_order_and_group_direction(self):
        self.case["output_contract"] = dict(actual="number", answer={"path":"findings.md", "type":"file"},
                                             allowed_files=["metrics.json", "findings.md", "figures/contrast.svg"])
        self.plan.update(analyses=[dict(analysis_id="contrast", type="Welch_t", levels=["Ni", "Cu"],
                                        group_col="group", value="y")],
                         delivery=dict(actual="$analyses.contrast.groups.Ni.mean", answer="findings.md"))
        self.save()
        rows = [["group","x","y"], ["Ni","1","6"], ["Ni","2","8"], ["Cu","3","1"], ["Cu","4","3"]]
        for data in (rows, [list(reversed(r)) for r in (rows[:1]+rows[:0:-1])]):
            self.csv.write_bytes("".join(",".join(r)+"\n" for r in data).encode())
            self.call()
            answer = self.read("metrics.json")["analyses"]["contrast"]
            self.assertEqual((self.read("result.json")["actual"], answer["difference"],
                              answer["contrast_direction"]), (7., 5., "Ni - Cu"))
            self.assertIn("Ni - Cu", (self.out/"findings.md").read_text(encoding="utf-8"))

    def test_dynamic_aliases_hashes_png_dpi_and_allowlist(self):
        raster = figures_render.available()
        contracts = [["report.md", "cleaned_table.csv"],
                     ["analysis-report.md", "processed_data.csv", "metrics.json",
                      "figures/comparison.png" if raster else "figures/comparison.svg"],
                     ["summary.json", "tables/cleaned.csv", "tables/excluded_rows.csv", "figure.svg",
                      "figures/avg.svg", "report.md"]]
        for names in contracts:
            self.case["output_contract"] = dict(required_files=names, allowed_files=names)
            self.save()
            status = self.call()
            reply = self.read("result.json")
            self.assertTrue(reply["contract_valid"] and reply["all_present"])
            self.assertEqual(status["status"], "completed")
            self.assertEqual(set(workflow.snapshot(self.out)), set(names) | {"result.json"})
            receipt = workflow.read(self.work/"delivery_check.json")
            self.assertEqual(set(receipt["artifacts"]), set(names) | {"result.json"})
            for row in reply["artifacts"]:
                name = row["path"]
                data = (self.out/name).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"])
                self.assertEqual(receipt["artifacts"][name], row["sha256"])
                if name.endswith(".png"):
                    self.check_dpi(data)
                if name.endswith(".svg"):
                    root = ET.fromstring(data)
                    self.assertEqual(root.get("data-analysis-id"), "avg")
                    dots = root.findall(".//{*}circle")
                    self.assertEqual(len(dots), 6)
                    self.assertTrue(all(c.get("data-member") and c.get("data-source-keys") for c in dots))
                if "cleaned" in name or name == "processed_data.csv":
                    self.assertEqual(len(list(csv.DictReader(io.StringIO(data.decode())))), 6)
            self.call(tool="confirm")
        self.case["output_contract"] = dict(allowed_files=["figures/*.svg", "figures/*.png"])
        self.save()
        self.call()
        self.assertEqual(set(workflow.snapshot(self.out)), {"figures/avg.svg", "result.json"} |
                         ({"figures/avg.png"} if raster else set()))
        if raster:
            self.check_dpi((self.out/"figures/avg.png").read_bytes())

    def check_dpi(self, data):
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        offset = data.index(b"pHYs")+4
        x, y, unit = struct.unpack(">IIB", data[offset:offset+9])
        self.assertEqual(unit, 1)
        self.assertGreaterEqual(min(x, y)*.0254, 300)
        self.assertAlmostEqual(x*.0254, 320, delta=.02)

    def test_optional_backend_and_safe_aliases(self):
        for name in ("../report.md", "tables/../../cleaned.csv", r"tables\cleaned.csv", "D:/plot.png",
                     "/etc/summary.json", "figures//avg.png"):
            with self.assertRaises(ValueError):
                workflow.filename(name)
        sample = dict(analysis_id="avg", type="describe", axes=["All", "y"], method="describe",
                      n=2, levels=["All"], member_keys=["a", "b"], groups={"All":dict(n=2, mean=2.)})
        run = dict(analysis_mode="prespecified", analyses={"avg":sample}, warnings=[], figures={"avg":"plot-avg.svg"})
        with patch.object(figures_render, "available", return_value=False):
            files = publish.draw(self.case, run, [], {"avg":[("a", 1, 1, ["a"]), ("b", 1, 3, ["b"])]}, set())
        self.assertIn("figures/avg.svg", files)
        self.assertFalse(any(n.endswith(".png") for n in files))
        self.assertTrue(any("Matplotlib" in w for w in run["warnings"]))

    def test_all_contract_roles_are_registered_and_safe(self):
        aliases = {"cleaned.csv": ("cleaned", "cleaned_data", "cleaned_table", "clean_data", "processed_data",
                                    "filtered_data", "tidy", "cohort"),
                   "report.md": ("report", "analysis-report", "analysis_report", "summary", "findings",
                                 "analysis", "interpretation"),
                   "analysis_evidence.json": ("metrics", "summary", "stats", "statistics", "results", "estimates",
                                              "analysis_summary", "analysis_results"),
                   "exclusions.csv": ("excluded", "exclusions", "excluded_rows", "exclusion_log"),
                   "comparison.svg": ("comparison", "figure", "plot"),
                   "comparison.png": ("comparison", "figure", "plot")}
        for canonical, names in aliases.items():
            for stem in names:
                path = "tables/" + stem + Path(canonical).suffix
                self.assertEqual(publish.alias_of(path), canonical)
        with self.assertRaises(ValueError):
            workflow.restrict(dict(output_contract={"allowed_files":["tables/*.csv"]}))
        for flag in ("metrics_reconciled", "reconciliation_checks"):
            self.assertIn(flag, workflow.AUTO)
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(ValueError):
            workflow._materialize_alias(self.out, "tables/cleaned.csv", None)

    def test_combined_template_values_and_verified_followup(self):
        self.case["output_contract"] = dict(note="string", required_files=["report.md"],
                                             allowed_files=["report.md", "study.json"])
        self.save()
        template = self.root/"provided.md"
        template.write_bytes("结论 {{analyses.avg.n}} 行。\n".encode())
        values = self.work/"values.json"
        workflow.save(values, {"note":"reviewed"})
        status = self.call("--plan", self.work/"study.json", "--report-template", template,
                           "--finalize-values", values)
        self.assertEqual((status["cleaned_rows"], status["analyses"]["avg"]["n"]), (6, 6))
        reply = self.read("result.json")
        self.assertEqual(reply["note"], "reviewed")
        self.assertTrue(reply["contract_valid"])
        locked = self.work/self.read("study.json")["report_template"]
        self.assertEqual(locked.read_bytes(), template.read_bytes())
        self.call(tool="confirm")
        self.assertEqual(self.read("result.json"), reply)
        workflow.save(values, {"metrics_reconciled":False})
        self.call("--finalize-values", values, code=2)
        self.assertEqual(self.read("result.json"), reply)

    def test_empty_destination_replay_including_short_path(self):
        self.csv.write_bytes(b"group,x,y\nA,1,1\nA,2,4\nB,3,9\nB,4,16\nC,5,25\nC,6,NA\n")
        with closing(sqlite3.connect(self.src/"mirror.sqlite")) as db:
            db.executescript("CREATE TABLE t(y REAL); INSERT INTO t VALUES (1),(4),(9),(16),(25),(NULL);")
            db.commit()
        self.plan.update(analyses=[*self.plan["analyses"], dict(id="xs", method="describe", metric="x"),
                                   dict(analysis_id="R", type="Spearman", x_col="x", y_col="y")],
                         cleaning_steps=[dict(type="filter", column="x", op=">", value=0),
                                         dict(type="bin", column="x", thresholds=[4], labels=["L", "H"], output="band")],
                         sql_checks=[dict(id="match", file="mirror.sqlite", sql="SELECT AVG(y) AS m FROM t",
                                          column="m", target="$analyses.avg.groups.All.mean")],
                         report_template="author/template.md")
        workflow.save(self.work/"author/template.md", "均值 {{analyses.avg.groups.All.mean}}。\n".encode())
        self.save()
        dest = self.root/"new destination"
        dest.mkdir()
        original = self.src
        if os.name == "nt":
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            self.assertTrue(ctypes.windll.kernel32.GetShortPathNameW(str(original), buf, len(buf)))
            self.src = Path(buf.value)
            self.assertEqual(self.src.resolve(), original.resolve())
        status = self.call()
        self.assertTrue(status["metrics_reconciled"] and status["contract_valid"])
        self.assertEqual([status["analyses"][k]["n"] for k in ("xs","avg","R")], [6, 5, 5])
        self.assertEqual(status["analyses"]["R"]["p_value"], 2/120)
        proc = subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "-i", self.src, "-o", dest],
                              cwd=dest, capture_output=True)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(workflow.snapshot(dest), workflow.snapshot(self.out))
        self.csv.write_bytes(self.csv.read_bytes().replace(b"A,1,1", b"A,1,9"))
        bad = self.root/"changed"
        proc = subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "-i", self.src, "-o", bad],
                              cwd=dest, capture_output=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"SHA-256 mismatch", proc.stderr)
        self.assertFalse(bad.exists())
