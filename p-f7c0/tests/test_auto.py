import sys; sys.dont_write_bytecode = True
"""Synthetic catalyst cases for direct selection, override precedence and recalibration."""
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(TOOLS))
try:
    from selection import resolve
    from workflow import read, save, scratch, snapshot
finally:
    sys.path.pop(0)


class AutomaticFigure(unittest.TestCase):
    def setUp(self):
        context = scratch()
        self.root = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.src, self.work, self.out = [self.root/p for p in ("raw", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()
        self.case = {"case_id":"screen-27", "output_contract":{"vector":"file", "count":"integer",
                                                            "excluded":"array", "ledger":"file"}}
        save(self.src/"case.json", self.case)
        self.task = "Compare catalyst conversion with individual observations and sample SD."
        save(self.src/"task.md", self.task.encode())
        self.csv = self.src/"screen.csv"
        save(self.csv, b"run_id,catalyst_code,conversion_pct\n1,12,0\n2,12,48\n3,30,65\n4,30,71\n5,30,ND\n")

    def invoke(self, *options, tool="draw.py", expected=0):
        cmd = [sys.executable, "-B", TOOLS/tool, "-i", self.src, "-w", self.work, "-o", self.out, *options]
        run = subprocess.run(cmd, capture_output=True, timeout=120)
        self.assertEqual(run.returncode, expected, (cmd,run.stdout,run.stderr))

    def select(self, **fields):
        return resolve(self.src, self.case, self.task, fields)

    def test_one_command_observations_counts_inspection_and_replay(self):
        before = snapshot(self.src)
        self.invoke("--inspect")
        self.assertFalse(self.out.exists())
        starter = read(self.work/"figure.starter.json")
        self.assertEqual((starter["x"],starter["y"]), ("catalyst_code","conversion_pct"))
        self.invoke("--auto")
        plan = read(self.out/"figure.json")
        self.assertEqual(plan, read(self.work/"figure.auto.json"))
        self.assertFalse((self.work/"figure.json").exists())
        self.assertEqual((plan["kind"],plan["goal"],plan["error"]), ("dot","compare","SD"))
        self.assertEqual(plan["ylabel"], "Conversion (%)")
        result = read(self.out/"result.json")
        self.assertEqual((result["status"],result["count"],result["excluded"]), ("completed",4,[5]))
        self.assertEqual((result["vector"],result["ledger"]), ("figure.svg","audit.csv"))
        self.assertEqual(read(self.out/"plotted.json")["groups"][0]["mean"],24)
        self.assertEqual(snapshot(self.src), before)
        self.invoke(tool="calibrate.py")
        replay = self.root/"replayed"
        subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "--input", self.src, "--output", replay],
                       capture_output=True, check=True, timeout=120)
        self.assertEqual((replay/"audit.csv").read_bytes(), (self.out/"audit.csv").read_bytes())
        self.assertEqual(read(replay/"figure.json"), plan)

    def test_partial_override_and_changed_override_rejected_on_calibration(self):
        custom = self.work/"choice.json"
        overrides = dict(kind="bar", alias_description="run at constant feed", error="SEM", dpi=300,
                         caption="Conversion over supported metals.", ylabel="Measured conversion (%)",
                         bind={"vector":"figure.pdf"})
        save(custom, overrides)
        save(self.work/"figure.json", {"kind":"strip"})
        prior = custom.read_bytes()
        self.invoke("--auto", "--plan", "choice.json")
        plan = read(self.out/"figure.json")
        for key, value in overrides.items():
            if key != "bind":
                self.assertEqual(plan[key], value)
        self.assertEqual(plan["bind"]["vector"], "figure.pdf")
        self.assertEqual(custom.read_bytes(), prior)
        self.assertEqual(read(self.work/"figure.json"), {"kind":"strip"})
        self.invoke(tool="calibrate.py")
        save(custom, dict(overrides, error="SD"))
        self.invoke(tool="calibrate.py", expected=2)
        self.assertEqual(read(self.out/"result.json")["status"], "partial")

    def test_restricted_files_manual_plan_and_unmapped_field(self):
        self.case["output_contract"] = {"allowed_files":["figure.png","result.json"],
                                       "preview":"file", "count":"integer", "operator_note":"string"}
        save(self.src/"case.json", self.case)
        save(self.work/"figure.json", {"goal":"distribution", "caption":"Observed conversion."})
        before = (self.work/"figure.json").read_bytes()
        self.invoke("--auto", expected=2)
        self.assertEqual(read(self.out/"result.json")["needs_agent_mapping"], ["operator_note"])
        self.assertEqual(set(snapshot(self.out)), {"figure.png", "result.json"})
        self.assertEqual(read(self.work/"private-evidence/figure.json")["kind"], "strip")
        self.assertEqual((self.work/"figure.json").read_bytes(), before)
        save(self.work/"values.json", {"operator_note":"Two catalyst codes, four measurements."})
        self.invoke("--finalize-values", self.work/"values.json")
        self.invoke(tool="calibrate.py")
        self.assertTrue(read(self.out/"result.json")["all_present"])
        self.assertEqual(set(snapshot(self.out)), {"figure.png","result.json"})

    def test_numeric_association_and_unstated_units(self):
        save(self.csv, b"run_id,loading_wtpct,activity\n1,0.5,12\n2,1,35\n3,2,41\n")
        self.task = "Plot activity against catalyst loading."
        plan = self.select()
        self.assertEqual((plan["kind"], plan["x"], plan["y"]), ("scatter","loading_wtpct","activity"))
        self.assertEqual(plan["xlabel"], "Loading (wt%)")
        self.assertIn("unspecified", plan["ylabel"])
        self.assertIn("activity", str(plan["auto_selection"]["warnings"]))
        self.case["units"] = {"activity":"mmol/g/h"}
        self.assertEqual(self.select()["ylabel"], "Activity (mmol/g/h)")

    def test_grouped_sqlite_time_series_immutable_and_repeated_times(self):
        self.csv.unlink()
        database = self.src/"stability.db"
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE aging (film TEXT,time_h REAL,conversion_pct REAL)")
            db.executemany("INSERT INTO aging VALUES (?,?,?)", [(film,t,80-t) for film in ("Ni","Cu") for t in (2,0,1)])
            db.commit()
        self.task = "Compare conversion over time for both films."
        save(self.src/"task.md", self.task.encode())
        before = snapshot(self.src)
        self.invoke("--auto")
        plan = read(self.out/"figure.json")
        self.assertEqual((plan["table"],plan["kind"],plan["x"],plan["series"]), ("aging","line","time_h","film"))
        self.assertEqual(snapshot(self.src), before)
        self.assertEqual([p[1] for p in read(self.out/"plotted.json")["groups"][0]["points"]], [0,1,2])
        with closing(sqlite3.connect(database)) as db:
            db.execute("INSERT INTO aging VALUES ('Cu',2,81)")
            db.commit()
        self.assertEqual(self.select()["kind"], "scatter")
        with self.assertRaisesRegex(ValueError, "distinct ordered"):
            self.select(kind="line")

    def test_singleton_strip_and_explicit_conflicts(self):
        save(self.csv, b"catalyst,yield_pct\nCu,0\nNi,23\nNi,31\n")
        self.assertEqual(self.select()["kind"], "strip")
        with self.assertRaisesRegex(ValueError, "at least two"):
            self.select(kind="dot")
        with self.assertRaisesRegex(ValueError, "incompatible"):
            self.select(goal="compare", kind="strip")
        with self.assertRaisesRegex(ValueError, "DPI"):
            self.select(dpi=150)

    def test_ambiguous_input_selection_and_plan_path_isolation(self):
        save(self.src/"other.tsv", b"temperature_K\tyield_pct\n310\t0\n320\t30\n")
        with self.assertRaisesRegex(ValueError, "Specify source"):
            self.select()
        explicit = self.select(source="other.tsv")
        self.assertEqual(explicit["xlabel"], "Temperature (K)")
        self.task = "Plot yield from other.tsv against temperature."
        self.assertEqual(self.select()["source"], "other.tsv")
        with self.assertRaisesRegex(ValueError, "relative input"):
            self.select(source="../raw/other.tsv")
        self.invoke("--auto", "--plan", "../raw/case.json", expected=2)
        self.assertFalse((self.out/"figure.png").exists())

    def test_alias_precedence_and_confidence_level(self):
        self.task = "Compare catalyst codes with 95% confidence intervals."
        plan = self.select(aliases={"conversion_pct":"conversion"}, x="catalyst_code", y="conversion")
        self.assertEqual(plan["error"], "95% CI")
        self.assertEqual(plan["ylabel"], "Conversion (%)")
        self.assertEqual(plan["x"], "catalyst_code")

    def test_fixed_temperature_is_not_an_axis_and_compound_rates_keep_units(self):
        self.task = "Show measured rates."
        save(self.csv, b"catalyst,temperature_K,rate_mmol_g_h\nNi,360,2\nNi,360,3\nCu,360,4\nCu,360,5\n")
        plan = self.select()
        self.assertEqual((plan["x"], plan["y"], plan["kind"]), ("catalyst","rate_mmol_g_h","dot"))
        self.assertEqual(plan["ylabel"], "Rate (mmol/g/h)")

    def test_explicit_spec_and_long_options_across_release(self):
        self.case["output_contract"]["feed"] = "string"
        save(self.src/"case.json", self.case)
        original = snapshot(self.src)
        options = ["--input", self.src, "--work", self.work, "--output", self.out]
        def run(script, *flags, expected=0):
            proc = subprocess.run([sys.executable, "-B", TOOLS/script, *options, *flags],
                                  capture_output=True, timeout=120)
            self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
        run("draw.py", "--inspect")
        self.assertFalse(self.out.exists())
        choice = self.work/"figure_spec.json"
        spec = read(self.work/"figure.starter.json")
        spec.update(goal="compare", kind="bar", error="SEM", caption="Measurements by catalyst code.")
        save(choice, spec)
        save(self.work/"figure.json", {"kind":"strip"})
        run("draw.py", "--inspect")
        self.assertEqual(read(self.work/"figure.starter.json"), spec)
        run("draw.py", "--spec", choice, expected=2)
        self.assertEqual(read(self.out/"figure.json"), spec)
        self.assertEqual(read(self.out/"plotted.json")["kind"], "bar")
        self.assertEqual(read(self.out/"result.json")["needs_agent_mapping"], ["feed"])
        values = self.work/"verified.json"
        save(values, {"feed":"Not specified in this source"})
        run("draw.py", "--finalize-values", values)
        run("calibrate.py")
        run("calibrate.py", "--spec=figure_spec.json")
        record = read(self.out/"result.json")
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["feed"], read(values)["feed"])
        self.assertEqual(snapshot(self.src), original)
        save(choice, dict(spec, error="SD"))
        run("draw.py", "--finalize-values", values, expected=2)
        self.assertEqual(read(self.out/"result.json"), record)
        run("calibrate.py", expected=2)

    def test_spec_path_and_mixed_root_aliases_preserve_isolation(self):
        before = snapshot(self.src)
        for script in ("draw.py", "calibrate.py"):
            help_text = subprocess.run([sys.executable, "-B", TOOLS/script, "--help"],
                                       capture_output=True, check=True).stdout
            for flag in (b"--input", b"--work", b"--output", b"--spec", b"--plan"):
                self.assertIn(flag, help_text)
        cmd = [sys.executable, "-B", TOOLS/"draw.py", "--input", self.src, "-w", self.work,
               "--output", self.out, "--spec", self.src/"case.json"]
        bad = subprocess.run(cmd, capture_output=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn(b"ordinary plan under work", bad.stderr)
        self.assertEqual(snapshot(self.src), before)
        self.assertFalse((self.out/"figure.svg").exists())
