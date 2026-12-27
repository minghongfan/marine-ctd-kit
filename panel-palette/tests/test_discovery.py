import sys; sys.dont_write_bytecode = True
import io
import json
import struct
import subprocess
import unittest
import xml.etree.ElementTree as ET
import zlib
from types import SimpleNamespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import assets
    import audit
    import release
    import style_panels as svg
finally:
    sys.path.pop(0)

PANEL = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 180">
<style>:root {--ink:hsl(210,80%,40%)} .old text {fill:var(--ink);font-style:italic}
 .card {fill:#eee;stroke:var(--ink, #fff)} .old {opacity:.9} </style>
<rect class="card" x="10" y="10" width="340" height="160" rx="12"/>
<g class="old">
  <text x="25" y="35" font-size="22">Kinetic response</text>
  <g><circle cx="42" cy="75" r="14"/><g><text x="68" y="78">Ni <tspan>foam</tspan></text></g></g>
  <text x="30" y="130" font-size="12">CO<tspan baseline-shift="sub">2</tspan> at 320 K</text>
</g></svg>"""
ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" fill="#CE8811">
 <defs><linearGradient id="coat"><stop offset="0" stop-color="#121255"/></linearGradient></defs>
 <rect width="10" height="10"/><circle cx="5" cy="5" r="2" fill="url(#coat)"/></svg>"""


def png():
    def block(tag, data):
        return struct.pack(">I", len(data))+tag+data+struct.pack(">I", zlib.crc32(tag+data))
    body = b"\0\x01\xf5\0\x20\xca"
    return (b"\x89PNG\r\n\x1a\n"+block(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
            + block(b"IDAT", zlib.compress(body))+block(b"IEND", b""))


class DiscoveredSeries(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [temp/n for n in ("input", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()
        self.case = dict(case_id="Ni-foam", output_contract={"figures": "array", "total": "integer"})
        self.write("case.json", self.case)
        self.write("task.md", "Preserve the catalyst condition and both symbols.")
        self.write("kinetics.svg", PANEL)
        self.write("mesh.svg", ICON)
        self.write("icon-spare.svg", ICON)
        self.write("terms.csv", "from,to\nNi foam,nickel mesh\n")
        self.write("style.json", {"colors": {"background": "#fff", "text": "hsl(0,0%,0%)"},
                                  "font_family": "Arial", "font_size": 16, "title_size": 21,
                                  "stroke_width": 2, "corner_radius": 4})
        self.write("assets_map.json", {"assets": [{"id": "mesh", "file": "mesh.svg", "label": "Ni foam"}],
                                       "required_counts": {"kinetics.svg": {"mesh": 1}}})

    def write(self, name, data):
        if not isinstance(data, str):
            data = json.dumps(data)
        (self.src/name).write_bytes(data.encode())

    def launch(self, script="style_panels", code=0):
        result = subprocess.run([sys.executable, "-B", SCRIPTS/(script+".py"), "-i", self.src,
                                 "-o", self.out, "-w", self.work], capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        state = self.read("result.json")
        self.assertEqual(state["status"], "completed" if code == 0 else "partial")
        return state

    def read(self, name):
        return json.loads((self.out/name).read_bytes())

    def test_discovery_css_and_label_ancestor(self):
        state = self.launch()
        self.assertEqual(state["figures"], ["kinetics.svg"])
        root = ET.parse(self.out/"kinetics.svg").getroot()
        self.assertEqual(root[0].get("data-panel-canvas"), "true")
        self.assertEqual(root.findall(".//{*}style"), [])
        self.assertNotIn("var(", (self.out/"kinetics.svg").read_text(encoding="utf-8"))
        card = root.find(".//{*}rect[@class='card']")
        self.assertEqual([card.get(k) for k in ("stroke-width", "rx", "ry")], ["2", "4", "4"])
        labels = root.findall(".//{*}text")
        self.assertEqual([n.get("font-size") for n in labels], ["21", "16", "16"])
        self.assertEqual(labels[1].get("font-style"), "italic")
        self.assertEqual(labels[2][0].get("font-size"), "12")
        self.assertEqual("".join(labels[1].itertext()), "nickel mesh")
        icon = root.find(".//{*}use")
        self.assertEqual([icon.get(k) for k in ("x", "y", "width", "height")], ["28", "61", "28", "28"])
        self.assertEqual(root.find(".//{*}symbol").get("fill"), "#CE8811")
        self.assertIn("palette-", root.find(".//{*}linearGradient").get("id"))
        self.assertEqual(self.read("inspection.json")["panels"][0]["assets"], {"mesh": 1})
        self.assertEqual(self.launch("audit"), state)

    def test_map_shapes_aliases_and_exact_counts(self):
        self.assertEqual(assets.config({"Ni foam": "mesh.svg"})["Ni foam"]["file"], "mesh.svg")
        self.write("terms.csv", "source_term,target_term,comment\nNi foam,Ni support,reviewed\n")
        self.write("assets_map.json", {"icons": {"mesh": {"svg": "mesh.svg", "match": {"label": "Ni foam"},
                                                        "required_counts": {"kinetics": 2}}}})
        state = self.launch(code=2)
        self.assertIn("required 2, found 1", str(state["uncertainty"]))
        self.write("assets_map.json", {"Ni foam": "mesh.svg", "required_counts": {"Ni foam": 1}})
        self.launch()
        self.assertEqual(self.read("terminology.json"), {"Ni foam": "Ni support"})

    def test_missing_contract_figure_then_reviewed_backfill(self):
        self.case["output_contract"]["extra"] = {"type": "file", "value": "/app/output/selectivity.svg"}
        self.write("case.json", self.case)
        self.launch(code=2)
        request = self.read("image_model_requests.json")[0]
        self.assertEqual(request["output"], "selectivity.svg")
        self.assertEqual(request["style"]["text"], "#000000")
        self.assertEqual(request["terminology"]["Ni foam"], "nickel mesh")
        (self.work/"approved.svg").write_bytes(PANEL.encode())
        svg.save(self.work/"series.json", {"generated_svg": {"selectivity.svg": "approved.svg"}})
        state = self.launch()
        self.assertEqual(state["total"], 2)
        self.assertEqual(state["extra"], "selectivity.svg")
        self.assertFalse((self.out/"image_model_requests.json").exists())
        self.launch("audit")
        (self.work/"approved.svg").write_bytes(PANEL.replace("320 K", "340 K").encode())
        self.launch("audit", code=2)

    def test_generated_png_and_no_raster_disguised_as_svg(self):
        (self.work/"approved.png").write_bytes(png())
        self.case["output_contract"]["required_figures"] = ["rate.png"]
        self.write("case.json", self.case)
        svg.save(self.work/"series.json", {"generated_image": {"rate.png": "approved.png"}})
        state = self.launch()
        self.assertIn("rate.png", state["figures"])
        self.assertTrue(state["warnings"])
        self.assertEqual((self.out/"rate.png").read_bytes(), png())
        self.launch("audit")
        self.case["output_contract"]["required_figures"] = ["rate.svg"]
        self.write("case.json", self.case)
        svg.save(self.work/"series.json", {"generated_image": {"rate.svg": "approved.png"}})
        self.launch(code=2)
        self.assertFalse((self.out/"rate.svg").exists())

    def test_full_evidence_and_standalone_replay(self):
        self.launch()
        names = {p.name for p in self.out.iterdir()}
        self.assertTrue({"style_config.json", "assets_map_resolved.json", "terminology.json",
                         "inspection.json", "audit.csv", "report.md", "reproduce.py"} <= names)
        report = (self.out/"report.md").read_text(encoding="utf-8")
        self.assertIn("| Figure |", report)
        self.assertNotIn("{'", report)
        replay = self.work.parent/"replayed"
        subprocess.run([sys.executable, "-B", self.out/"reproduce.py", "--input", self.src, "--output", replay],
                       check=True, capture_output=True, cwd=self.work)
        self.assertEqual((replay/"kinetics.svg").read_bytes(), (self.out/"kinetics.svg").read_bytes())
        (self.out/"audit.csv").write_bytes(b"bad")
        self.launch("audit", code=2)

    def test_allowed_files_and_optional_render(self):
        self.case["output_contract"]["allowed_files"] = ["result.json", "/app/output/kinetics.svg"]
        self.write("case.json", self.case)
        argv = ["style_panels.py", "-i", str(self.src), "-w", str(self.work), "-o", str(self.out)]
        with patch.object(audit, "raster_review", return_value={"mode": "geometry", "note": "Preview unavailable"}), \
                patch.object(sys, "argv", argv):
            self.assertEqual(svg.entry(True), 0)
            state = self.read("result.json")
            self.assertIn("Preview unavailable", str(state["warnings"]))
            self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json", "kinetics.svg"})
            self.assertEqual(svg.entry(False), 0)
            self.case["output_contract"]["required_files"] = ["kinetics.png"]
            self.write("case.json", self.case)
            with patch.object(sys, "stderr", io.StringIO()):
                self.assertEqual(svg.entry(True), 2)
            self.assertIn("Required PNG", str(self.read("result.json")["uncertainty"]))

    def test_required_preview_can_use_verified_raster_without_renderer(self):
        self.case["output_contract"]["required_files"] = ["kinetics.svg", "kinetics.png"]
        self.write("case.json", self.case)
        (self.work/"approved.png").write_bytes(png())
        svg.save(self.work/"series.json", {"generated_image": {"kinetics.png": "approved.png"}})
        argv = ["style_panels.py", "-i", str(self.src), "-w", str(self.work), "-o", str(self.out)]
        with patch.object(audit, "raster_review", return_value={"mode": "geometry", "note": "Preview unavailable"}), \
                patch.object(sys, "argv", argv):
            self.assertEqual(svg.entry(True), 0)
            self.assertEqual((self.out/"kinetics.png").read_bytes(), png())
            self.assertEqual(self.read("result.json")["figures"], ["kinetics.svg"])
            self.assertEqual(svg.entry(False), 0)

    def test_nested_allowed_contract_with_renamed_style(self):
        self.case["output_contract"].update({
            "style": {"type": "file", "path": "/app/output/recipe.json"},
            "allowed_files": ["result.json", "recipe.json", "panels/kinetics.svg"],
            "required_files": ["panels/kinetics.svg"]})
        self.write("case.json", self.case)
        result = self.launch()
        self.assertEqual(result["figures"], ["panels/kinetics.svg"])
        self.assertEqual(result["style"], "recipe.json")
        self.assertEqual({n.name for n in self.out.iterdir()}, {"result.json", "recipe.json", "panels"})
        self.launch("audit")

    def test_unmapped_small_icon_and_partial_reusable_style(self):
        self.write("droplet.svg", ICON)
        self.write("style.json", {"palette": ["hsl(120, 100%, 50%)"], "font_size": 14})
        result = self.launch()
        self.assertEqual(result["total"], 1)
        self.assertEqual(self.read("style_config.json")["palette"], ["#00FF00"])
        self.assertEqual(release.normalize_style(self.read("style_config.json")), self.read("scheme.json"))

    def test_only_optional_renderer_changes_across_reaudit(self):
        self.launch()
        argv = ["audit.py", "-i", str(self.src), "-w", str(self.work), "-o", str(self.out)]
        with patch.object(audit, "raster_review", return_value={"mode": "geometry", "note": "Preview unavailable"}), \
                patch.object(sys, "argv", argv):
            self.assertEqual(svg.entry(False), 0)

    def test_cycles_and_external_asset_targets_do_not_pass(self):
        self.write("kinetics.svg", PANEL.replace("hsl(210,80%,40%)", "var(--ink)"))
        self.assertIn("cyclic", str(self.launch(code=2)["uncertainty"]))
        self.write("assets_map.json", {"mesh": "../mesh.svg"})
        self.assertIn("input-relative", str(self.launch(code=2)["uncertainty"]))

    def inspect(self):
        before = {p.name:p.read_bytes() for p in self.src.iterdir() if p.is_file()}
        output = {p.name:p.read_bytes() for p in self.out.iterdir()} if self.out.exists() else None
        result = subprocess.run([sys.executable, "-B", SCRIPTS/"style_panels.py", "--inspect",
                                 "-i", self.src, "-w", self.work, "-o", self.out], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({p.name:p.read_bytes() for p in self.src.iterdir() if p.is_file()}, before)
        self.assertEqual({p.name:p.read_bytes() for p in self.out.iterdir()} if self.out.exists() else None, output)
        return (self.work/"series_digest.md").read_text(encoding="utf-8"), json.loads((self.work/"starter.json").read_bytes())

    def test_read_only_discovery_and_current_plan_preservation(self):
        digest, starter = self.inspect()
        self.assertIn("kinetics.svg", digest)
        self.assertIn("mesh", digest)
        self.assertEqual([p["source"] for p in starter["panels"]], ["kinetics.svg"])
        self.out.mkdir()
        (self.out/"result.json").write_bytes(b'{"status":"completed"}')
        spec = dict(panels=[{"source":"kinetics.svg", "output":"custom.svg"}],
                    scheme={"palette":["navy"]}, assets_map={}, terms={"Ni foam":"Ni support"})
        svg.save(self.work/"series.json", spec)
        saved = (self.work/"series.json").read_bytes()
        digest, starter = self.inspect()
        self.assertEqual(starter, spec)
        self.assertEqual((self.work/"series.json").read_bytes(), saved)
        self.assertIn("custom.svg", digest)

    def test_explicit_maps_override_even_malformed_automatic_files(self):
        self.write("terms.csv", "unusable,headers\nbad,bad\n")
        self.write("style.json", "{bad")
        self.write("assets_map.json", "{bad")
        self.write("unrelated.svg", PANEL)
        spec = dict(panels=[{"source":"kinetics.svg", "output":"reviewed.svg"}],
                    scheme={"palette":["RebeccaPurple"]}, assets_map={}, terms={"Ni foam":"Ni support"})
        svg.save(self.work/"series.json", spec)
        state = self.launch()
        self.assertEqual(state["figures"], ["reviewed.svg"])
        self.assertEqual(self.read("terminology.json"), spec["terms"])
        self.assertEqual(self.read("style_config.json")["palette"], ["#663399"])
        self.assertEqual(self.read("assets_map_resolved.json"), {"assets":{}})
        self.assertIn("Ni support", (self.out/"reviewed.svg").read_text(encoding="utf-8"))
        self.assertEqual(self.launch("audit"), state)

    def test_explicit_paths_counts_and_panel_locations_take_precedence(self):
        self.write("palette.json", {"palette":["lavender"]})
        self.write("reviewed.csv", "old,new\nNi foam,Nickel mesh\n")
        self.write("symbols.json", {"assets":{"mesh":{"file":"mesh.svg", "label":"Ni foam"}}})
        plan = dict(style_file="palette.json", terms_csv="reviewed.csv", assets_file="symbols.json",
                    required_counts={"mesh":1}, panels=[dict(source="kinetics.svg", output="custom/kinetics.svg",
                                                              preview="custom/preview.png")])
        svg.save(self.work/"series.json", plan)
        self.case["output_contract"]["required_files"] = ["other/kinetics.svg"]
        args = SimpleNamespace(i=self.src.resolve(), w=self.work.resolve())
        explicit, scheme, icons, panels, _, _ = release.discover(args, self.case)
        self.assertEqual(explicit, plan)
        self.assertEqual(scheme["palette"], ["#E6E6FA"])
        self.assertEqual(icons["mesh"]["required_counts"], {"total":1})
        self.assertEqual(panels[0], plan["panels"][0])
        self.assertEqual(panels[1]["output"], "other/kinetics.svg")
        self.assertEqual(release.terminology(args, plan)[1], {"Ni foam":"Nickel mesh"})

    def test_prefix_safe_terms_apply_once_across_multiple_spans(self):
        doc = svg.parse(('<svg xmlns="http://www.w3.org/2000/svg"><text>Ni<tspan> fo</tspan>am, '
                         'NiO, Ni, nickel, CO₂, CO<tspan>2</tspan>, CO</text></svg>').encode())
        node = doc.getElementsByTagName("text")[0]
        svg.substitute(node, svg.term_pattern({"Ni":"nickel", "Ni foam":"Ni support", "nickel":"metal", "CO":"carbon monoxide"}))
        self.assertEqual(assets.text(node), "Ni support, NiO, nickel, metal, CO₂, CO2, carbon monoxide")

    def test_nested_intrinsic_and_presentation_alpha_are_multiplied_once(self):
        self.assertEqual(svg.composite("rgba(0,0,0,.5)", "white", "50%", ".5"), "#DFDFDF")
        self.assertEqual(svg.composite("hsl(120 100% 50% / 20%)", "white", ".5"), "#E6FFE6")
        self.assertEqual(svg.composite("#0008", "white", ".5"), "#BBBBBB")
        self.assertEqual(svg.composite("transparent", "navy", ".4"), "#000080")
        source = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 100">'
                  '<g opacity=".5" fill="rgba(0,0,0,.5)" fill-opacity="50%">'
                  '<circle cx="40" cy="40" r="20" opacity=".5"/></g></svg>').encode()
        scheme = release.normalize_style({"palette":["black"]})
        saved = svg.harmony(svg.scoped_styles(source), scheme, (None, {}), {})
        self.assertEqual(audit.appearance(saved, scheme)["#EFEFEF"], 1)
        for name, value in svg.COLORS.items():
            self.assertEqual(svg.rgb(name.upper()), "#"+value.upper())
