import sys; sys.dont_write_bytecode = True
import hashlib
import json
import statistics
import subprocess
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

try:
    from PIL import Image, ImageStat
except ImportError as exc:
    raise RuntimeError("Pillow is required to inspect exported plots") from exc


TOOLS = Path(__file__).resolve().parents[1] / "scripts"


def save(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False) + "\n").encode())


class PublicationExports(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        folder = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [folder/s for s in ("source", "draft", "out")]
        self.src.mkdir()
        self.work.mkdir()
        save(self.src/"case.json", {"case_id": "film-31", "output_contract": {"vector": "string", "preview": "string"}})
        (self.src/"task.md").write_bytes(b"Compare independent film measurements with dispersion and points.")
        self.sample = {"Ni": [73.5, 76.1, 74.6, 75.4], "Cu": [82.2, 83.7, 84.3, 79.8, 81.5]}
        rows = [f"{metal},{value}\n" for metal, values in self.sample.items() for value in values]
        (self.src/"raw.csv").write_bytes(("catalyst,efficiency\n" + "".join(rows)).encode())
        self.plan = dict(source="raw.csv", goal="compare", kind="bar", x="catalyst", y="efficiency",
                         xlabel="Catalyst (type)", ylabel="Faradaic efficiency (%)", error="SD",
                         caption="Faradaic efficiency for nickel and copper films measured at fixed current.",
                         bind={"vector": "figure.svg", "preview": "figure.png"})

    def invoke(self, tool="draw", ok=True):
        save(self.work/"figure.json", self.plan)
        proc = subprocess.run([sys.executable, "-B", TOOLS/(tool+".py"), "-i", self.src, "-w", self.work,
                               "-o", self.out], capture_output=True)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        result = json.loads((self.out/"result.json").read_bytes())
        self.assertEqual(result["case_id"], "film-31")
        self.assertEqual(result["status"], "completed" if ok else "partial")
        self.assertTrue(self.plan["bind"].keys() <= result.keys())
        if ok:
            self.assertEqual({k: result[k] for k in self.plan["bind"]}, self.plan["bind"])

    def test_help(self):
        for tool in ("draw", "calibrate"):
            proc = subprocess.run([sys.executable, "-B", TOOLS/(tool+".py"), "--help"], capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(b"usage:", proc.stdout)

    def test_full_palette_including_default_svg_black(self):
        metals = ["Ni", "Cu", "Ag", "Fe", "Co", "Zn", "Pt", "Pd"]
        rows = [f"{metal},{70+i+j/2}\n" for i, metal in enumerate(metals) for j in range(3)]
        (self.src/"raw.csv").write_bytes(("catalyst,efficiency\n" + "".join(rows)).encode())
        self.plan.update(goal="distribution", kind="strip",
                         caption="Faradaic efficiency of eight metal films at fixed current.")
        self.plan.pop("error")
        self.invoke()
        self.invoke("calibrate")
        groups = json.loads((self.out/"plotted.json").read_bytes())["groups"]
        self.assertEqual([g["label"] for g in groups], metals)
        self.assertEqual(len({g["marker"] for g in groups}), 8)
        self.assertEqual(groups[6]["color"], "#000000")

    def test_native_svg_print_resolution_and_sample_statistics(self):
        self.invoke()
        self.invoke("calibrate")
        svg = ET.parse(self.out/"figure.svg")
        text = ["".join(node.itertext()) for node in svg.findall(".//{*}text")]
        for value in [self.plan["xlabel"], self.plan["ylabel"], *self.sample]:
            self.assertIn(value, text)
        with Image.open(self.out/"figure.png") as image:
            self.assertEqual(image.format, "PNG")
            self.assertGreaterEqual(min(image.info["dpi"]), 299.99)
            self.assertGreater(ImageStat.Stat(image.convert("L")).var[0], 1)
        report = json.loads((self.out/"plotted.json").read_bytes())
        self.assertEqual(report["n"], 9)
        self.assertEqual(report["raw_n"], report["n"] + len(report["excluded"]))
        self.assertEqual(report["error_definition"], "sample standard deviation")
        self.assertEqual(len(report["groups"]), 2)
        caption = (self.out/"caption.md").read_text(encoding="utf-8")
        self.assertIn("SD", caption)
        self.assertIn("sample standard deviation", caption)
        self.assertIn("N = 9", caption)
        pdf = (self.out/"figure.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertNotIn(b"/Subtype /Image", pdf)
        for item in report["groups"]:
            group = self.sample[item["label"]]
            self.assertEqual(item["n"], len(group))
            self.assertAlmostEqual(item["mean"], statistics.mean(group))
            self.assertAlmostEqual(item["error"], statistics.stdev(group))
            self.assertAlmostEqual(item["low"], statistics.mean(group)-statistics.stdev(group))
            self.assertAlmostEqual(item["high"], statistics.mean(group)+statistics.stdev(group))
            self.assertIn(str(len(group)), caption)

    def test_disk_changes_are_rejected(self):
        self.invoke()
        for name in ("plotted.json", "figure.svg", "figure.png", "figure.pdf", "caption.md"):
            with self.subTest(name=name):
                target = self.out/name
                original = target.read_bytes()
                if name == "plotted.json":
                    record = json.loads(original)
                    record["groups"][0]["mean"] += 2
                    save(target, record)
                elif name == "figure.svg":
                    target.write_bytes(original.replace(self.plan["ylabel"].encode(), b"Efficiency"))
                elif name == "figure.png":
                    with Image.open(target) as image:
                        white = Image.new("RGB", image.size, "white")
                    white.save(target, dpi=(300, 300))
                else:
                    target.write_bytes(b"Only averages are shown.\n")
                self.assertNotEqual(target.read_bytes(), original)
                self.invoke("calibrate", ok=False)
                target.write_bytes(original)

    def test_rehashed_edge_ink_and_invalid_pdf_are_rejected(self):
        self.invoke()
        for name in ("figure.png", "figure.pdf"):
            path = self.out/name
            previous = path.read_bytes()
            metadata = self.out/"plotted.json"
            record = json.loads(metadata.read_bytes())
            if name.endswith("png"):
                with Image.open(path) as image:
                    altered = image.copy()
                altered.putpixel((0, 4), (0, 0, 0, 255))
                altered.save(path, dpi=(320, 320))
            else:
                path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            record["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
            save(metadata, record)
            self.invoke("calibrate", ok=False)
            path.write_bytes(previous)
            record["files"][name] = hashlib.sha256(previous).hexdigest()
            save(metadata, record)

    def test_unusual_headings_aliases_constant_values_and_bilingual_caption(self):
        raw = "\u50ac\u5316\u5242 / \u7f16\u53f7,\u6548\u7387 (%)\nNi,77\nNi,77\nCu,81\nCu,81\n"
        (self.src/"raw.csv").write_bytes(raw.encode("utf-8-sig"))
        self.plan.update(aliases={"\u50ac\u5316\u5242 / \u7f16\u53f7":"catalyst", "\u6548\u7387 (%)":"efficiency"},
                         caption_zh="\u6052\u5b9a\u7535\u6d41\u4e0b\u7684\u91d1\u5c5e\u8584\u819c\u6cd5\u62c9\u7b2c\u6548\u7387。", ylabel_zh="\u6cd5\u62c9\u7b2c\u6548\u7387 (%)")
        self.plan["bind"]["vector"] = "figure.pdf"
        self.invoke()
        self.invoke("calibrate")
        self.assertIn("\u6052\u5b9a\u7535\u6d41\u4e0b", (self.out/"caption.md").read_text(encoding="utf-8"))
        data = json.loads((self.out/"plotted.json").read_bytes())
        self.assertEqual([g["error"] for g in data["groups"]], [0, 0])
        self.plan["aliases"]["\u6548\u7387 (%)"] = "catalyst"
        self.invoke(ok=False)

    def test_without_site_packages_keeps_checked_coordinates_and_caption(self):
        self.plan["error"] = "95% CI"
        save(self.work/"figure.json", self.plan)
        for tool in ("draw", "calibrate"):
            proc = subprocess.run([sys.executable, "-B", "-S", TOOLS/(tool+".py"), "-i", self.src,
                                   "-w", self.work, "-o", self.out], capture_output=True)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            result = json.loads((self.out/"result.json").read_bytes())
            self.assertEqual(result["status"], "partial")
            self.assertIsNone(result["vector"])
            self.assertFalse((self.out/"figure.svg").exists())
            report = json.loads((self.out/"plotted.json").read_bytes())
            self.assertEqual(report["n"], 9)
            self.assertAlmostEqual(report["groups"][0]["error"],
                                   statistics.stdev(self.sample["Ni"])*3.182446305284263/2)
            self.assertIn("mean", (self.out/"caption.md").read_text(encoding="utf-8"))

    def test_incompatible_encodings_and_missing_metadata(self):
        original = self.plan
        for change in ({"kind": "pie"}, {"goal": "trend"}, {"ylabel": "Faradaic efficiency"}, {"error": ""}):
            with self.subTest(change=change):
                self.plan = dict(original, **change)
                self.invoke(ok=False)
