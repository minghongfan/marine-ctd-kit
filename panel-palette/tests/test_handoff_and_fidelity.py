"""End-to-end scientific fidelity, clean handoff and offline rendering checks."""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import assets
    import audit
    import release
    import style_panels as svg
    import workflow
finally:
    sys.path.pop(0)

BLUE, ORANGE = "#0072B2", "#D55E00"
STYLE = dict(palette=[BLUE, ORANGE], font_family="Arial", font_sizes={"label":16},
             text_color="#142436", connector_color="#364456", stroke_width=1.5,
             connector_width=2.75, corner_radius=4)
TUBE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 40">'
        '<path id="glass" fill="#177595" d="M2 2 H18 V30 Q10 44 2 30 Z"/></svg>')
PLACE = '<rect x="18" y="55" width="24" height="48" fill="gray"/>'
PACK = ("style_config.json", "assets_map_resolved.json", "terminology.json")
PANEL = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 235">
<style>g > rect { stroke: #364456 } [data-role="node"] { opacity: 0.9 }
g > [data-slot]:first-child { stroke-linejoin: round } g > text:last-child { letter-spacing: 1px }</style>
<defs>
 <marker id="head" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
  <path d="M0 0 L8 4 L0 8 Z" fill="red"/></marker>
 <marker id="stop" markerWidth="8" markerHeight="8" refX="4" refY="4" orient="auto">
  <path d="M4 0 V8" fill="none" stroke="red"/></marker>
</defs>
<g><rect id="n" data-role="node" data-slot="0" x="150" y="30" width="80" height="35"
   fill="rgba(255,70,0,0.5)" fill-opacity="0.4" stroke="#364456"/>
   <text x="155" y="53">NiO</text></g>
<g class="tube">PLACEHOLDER<text x="18" y="130">Sample <tspan>tube</tspan></text>
  <g transform="translate(0,0)"><text x="18" y="160">5 mW</text></g></g>
<path id="go" data-role="connector" data-effect="activation" stroke="red"
 d="M240 45 H350" fill="none" marker-end="url(#head)" stroke-dasharray="5 3"/>
<line id="block" data-effect="inhibition" stroke="red" x1="240" y1="80" x2="350" y2="80"
 marker-start="url(#stop)"/>
<text x="150" y="119">CO 10 mg</text>
<text x="150" y="149">CO2 10 mg, CO₂ 10 mg, CO²⁺ 5 mg</text>
<text x="150" y="180">CO<tspan baseline-shift="sub">2</tspan> COD NiO</text>
</svg>'''.replace("PLACEHOLDER", PLACE)


def read(path):
    return json.loads(path.read_bytes())


def ids(root):
    return {n.get("id"): n for n in root.iter() if n.get("id")}


def labels(root):
    return ["".join(n.itertext()) for n in root.findall(".//{*}text")]


class SeriesHandoff(unittest.TestCase):
    def setUp(self):
        scope = workflow.scratch()
        self.base = scope.__enter__().resolve()
        self.addCleanup(scope.__exit__, None, None, None)
        self.src, self.work, self.out = self.folders("AB")
        self.names = ["series_a.svg", "series_b.svg"]
        self.required = ["figures/"+n for n in self.names] + ["result.json"]
        self.case = {"case_id":"AB", "required_files":self.required,
                     "output_contract":{"result_json":{"figures":"array", "total":"integer"}}}
        self.rules = {"assets":{"tube":{"file":"tube.svg"}},
                      "required_counts":{"tube":{"series_a":1, "series_b":1}}}
        self.put("case.json", self.case)
        self.put("style.json", STYLE)
        self.put("assets_map.json", self.rules)
        self.put("terms.csv", "variant,preferred\n\nSample tube,Vial\n , \nCO,Carbon monoxide\nNi,Nickel\n")
        self.put("tube.svg", TUBE)
        self.put(self.names[0], PANEL)
        self.put(self.names[1], PANEL.replace("255,70,0", "0,190,230"))

    def folders(self, name):
        src, work, out = (self.base/name/d for d in ("input", "work", "output"))
        src.mkdir(parents=True)
        work.mkdir()
        return src, work, out

    def put(self, name, data):
        workflow.save(self.src/name, data.encode() if isinstance(data, str) else data)

    def run_case(self, expected=0, *, review=False, folders=None, render=False):
        src, work, out = folders or (self.src, self.work, self.out)
        before = workflow.snapshot(src)
        command = [str(SCRIPTS/("audit.py" if review else "style_panels.py")),
                   "-i", str(src), "-w", str(work), "-o", str(out)]
        if render:
            proc = subprocess.run([sys.executable, "-B", *command], capture_output=True)
            code, errors = proc.returncode, proc.stderr
        else:
            capture = io.StringIO()
            with patch.object(sys, "argv", command), contextlib.redirect_stderr(capture), \
                    patch.object(audit, "raster_review", return_value={"mode":"geometry", "note":"Inspect SVG in a viewer."}):
                code = svg.entry(not review)
            errors = capture.getvalue()
        self.assertEqual(workflow.snapshot(src), before)
        self.assertEqual(code, expected, errors)
        result = read(out/"result.json")
        self.assertEqual(result["status"], "partial" if expected else "completed", result)
        self.assertEqual(result["all_present"], not expected)
        return result

    def check_icon(self, root):
        uses = root.findall(".//{*}use")
        self.assertEqual(len(uses), 1)
        href = uses[0].get("href")
        self.assertTrue(href.startswith("#palette-"))
        symbol = ids(root)[href[1:]]
        self.assertEqual(symbol.tag.split("}")[-1], "symbol")
        self.assertEqual(symbol.find("{*}path").get("d"), "M2 2 H18 V30 Q10 44 2 30 Z")
        self.assertEqual(len(ids(root)), sum("id" in n.attrib for n in root.iter()))
        return uses[0]

    def check_style(self, root):
        n = ids(root)["n"]
        self.assertEqual([n.get(k) for k in ("fill", "fill-opacity", "stroke", "stroke-width")],
                         [BLUE, "0.2", "#364456", "1.5"])
        self.assertEqual(ids(root)["go"].get("stroke-width"), "2.75")

    def test_two_panels_both_count_orientations_and_contract(self):
        for rules in (self.rules["required_counts"], {"series_a.svg":{"tube":1}, "series_b":{"tube":1}}):
            self.put("assets_map.json", dict(self.rules, required_counts=rules))
            state = self.run_case()
            self.assertEqual(state["figures"], self.required[:2])
            self.assertEqual(state["total"], 2)
            for filename in state["figures"]:
                root = ET.parse(self.out/filename).getroot()
                self.check_icon(root)
                self.check_style(root)
                for text in root.findall(".//{*}text"):
                    self.assertEqual((text.get("font-family"), text.get("font-size")), ("Arial", "16"))
                go, stop = ids(root)["go"], ids(root)["block"]
                self.assertEqual([go.get(k) for k in ("d", "stroke-dasharray", "marker-end")],
                                 ["M240 45 H350", "5 3", "url(#head)"])
                self.assertEqual([stop.get(k) for k in ("x1", "y1", "x2", "y2", "marker-start")],
                                 ["240", "80", "350", "80", "url(#stop)"])
        self.assertEqual(self.run_case(review=True), state)

    def test_compound_alpha_and_priority(self):
        for additions, slot in (({}, 0), ({"color_remapping":{"#ff4600":BLUE, "#00bee6":BLUE}}, 1),
                                ({"identity_colors":{"n":BLUE}, "color_map":{"#ff4600":ORANGE}}, 1)):
            with self.subTest(overrides=additions):
                self.put("style.json", dict(STYLE, **additions))
                for name in self.names:
                    source = (self.src/name).read_text(encoding="utf-8")
                    self.put(name, source.replace('data-slot="0"', f'data-slot="{slot}"'))
                for name in self.run_case()["figures"]:
                    self.check_style(ET.parse(self.out/name).getroot())
                scheme = read(self.out/"scheme.json")
                self.assertEqual(release.normalize_style(scheme), read(self.out/"style_config.json"))

    def test_identity_slots_survive_reordering_and_palette_roles(self):
        nodes = ['<circle id="Ni" r="4" cx="200" cy="20" fill="red"/>',
                 '<circle data-node="Cu" r="4" cx="220" cy="20" fill="blue"/>']
        for name in self.names:
            self.put(name, PANEL.replace("</svg>", "".join(nodes)+"</svg>"))
            nodes.reverse()
        self.put("style.json", dict(STYLE, palette={"catalyst":BLUE,"support":ORANGE}))
        pairs = []
        for name in self.run_case()["figures"]:
            root = ET.parse(self.out/name).getroot()
            pairs.append((ids(root)["Ni"].get("fill"), root.find('.//*[@data-node="Cu"]').get("fill")))
        self.assertEqual(pairs[0], pairs[1])
        self.assertEqual(set(pairs[0]), {BLUE, ORANGE})
        style = read(self.out/"style_config.json")
        self.assertEqual(style["palette_roles"], {"catalyst":BLUE, "support":ORANGE})
        self.assertEqual(release.normalize_style(style), style)

    def test_glossary_spans_charges_and_css(self):
        for name in self.run_case()["figures"]:
            root = ET.parse(self.out/name).getroot()
            text = labels(root)
            for expected in ("Vial", "Carbon monoxide 10 mg", "CO2 10 mg, CO₂ 10 mg, CO²⁺ 5 mg", "CO2 COD NiO"):
                self.assertIn(expected, text)
            self.assertIsNotNone(root.find('.//{*}tspan[@baseline-shift="sub"]'))
            self.assertEqual(ids(root)["n"].get("opacity"), "0.9")
            self.assertEqual(ids(root)["n"].get("stroke-linejoin"), "round")
            self.assertEqual(root.find(".//{*}g/{*}text").get("letter-spacing"), "1px")
        raw = svg.parse(svg.scoped_styles(PANEL.replace(' stroke="#364456"', '').encode()))
        self.assertEqual(raw.getElementsByTagName("rect")[0].getAttribute("stroke"), "#364456")

    def test_group_id_multi_shape_and_path_keep_nested_labels(self):
        cases = (('id="tube"', PLACE, ("18","55","24","48")),
                 ('class="multi-icon"', PLACE+'<path d="M14 52 h20 v12 h-20z"/>', ("14","52","28","51")),
                 ('class="tube"', '<path d="M18 55 h24 v48 h-24 Z"/>', ("18","55","24","48")))
        self.rules["assets"]["tube"]["selectors"] = ["tube", ".multi-icon"]
        self.put("assets_map.json", self.rules)
        for tag, shapes, box in cases:
            with self.subTest(group=tag, shapes=shapes):
                self.put(self.names[0], PANEL.replace('class="tube"', tag).replace(PLACE, shapes))
                self.run_case()
                root = ET.parse(self.out/self.required[0]).getroot()
                use = self.check_icon(root)
                self.assertEqual(tuple(use.get(k) for k in ("x","y","width","height")), box)
                self.assertIn("5 mW", labels(root))
                self.assertIn("Vial", labels(root))
                self.assertEqual(ids(root)["go"].get("d"), "M240 45 H350")

    def clean_handoff(self, mode, *, copy_source=False, plan=None):
        dirs = self.folders(mode)
        src, work, _ = dirs
        for file in PACK:
            shutil.copyfile(self.out/file, src/file)
        if copy_source:
            shutil.copyfile(self.src/"tube.svg", src/"tube.svg")
        workflow.save(src/"series_c.svg", PANEL.replace("10 mg", "14 mg").encode())
        workflow.save(src/"case.json", {"case_id":mode, "inherit":not bool(plan),
                       "required_outputs":["figures/series_c.svg", "result.json"]})
        if plan:
            workflow.save(work/"series.json", dict(plan, inherit=True))
        return dirs

    def test_clean_handoff_with_and_without_source_and_missing_dependency(self):
        self.run_case()
        original = read(self.out/PACK[1])["assets"]["tube"]
        self.assertTrue({"file","labels","selectors","required_counts","sha256","symbol","inline_svg","viewBox"}
                        <= original.keys())
        for mode in ("A","B","C"):
            with self.subTest(mode=mode):
                dirs = self.clean_handoff(mode, copy_source=mode=="B")
                src, _, out = dirs
                pack = read(src/PACK[1])
                if mode == "C":
                    del pack["assets"]["tube"]["inline_svg"]
                    workflow.save(src/PACK[1], pack)
                    state = self.run_case(2, folders=dirs)
                    self.assertIn("tube", str(state["uncertainty"]))
                    self.assertFalse((out/"figures/series_c.svg").exists())
                    continue
                if mode == "B":
                    pack["assets"]["tube"]["inline_svg"] = "deliberately stale snapshot"
                    workflow.save(src/PACK[1], pack)
                self.run_case(folders=dirs)
                root = ET.parse(out/"figures/series_c.svg").getroot()
                self.assertEqual(self.check_icon(root).get("href"), "#"+original["symbol"])
                self.check_style(root)
                self.assertIn("Carbon monoxide 14 mg", labels(root))
                self.assertIn("Vial", labels(root))
                self.run_case(review=True, folders=dirs)

    def test_inheritance_validates_snapshot_and_current_counts(self):
        self.run_case()
        dirs = self.clean_handoff("digest")
        data = read(dirs[0]/PACK[1])
        data["assets"]["tube"]["inline_svg"] = data["assets"]["tube"]["inline_svg"].replace("177595","FFFFFF")
        workflow.save(dirs[0]/PACK[1], data)
        self.assertIn("sha256", str(self.run_case(2, folders=dirs)["uncertainty"]).lower())
        for count in (0, 1, 2):
            dirs = self.clean_handoff("count"+str(count), plan={"required_counts":{"series_c":{"tube":count}}})
            state = self.run_case(0 if count == 1 else 2, folders=dirs)
            if count != 1:
                self.assertIn(f"required {count}, found 1", str(state["uncertainty"]))

    def test_task_requests_and_reviewed_return(self):
        self.put("task.md", "新增 \x60figures/panel_c.svg\x60，不要新增 \x60ignore_me.png\x60。\n"
                 "Never generate ghost.svg. Do not add forbidden.png. 补绘 tube.svg。无需生成 old.png。\n"
                 "Create \x60figures/panel_c.svg\x60 using \x60/input/tube.svg\x60 and do not add invalid.png.")
        self.run_case(2)
        requests = read(self.work/"image_model_requests.json")
        self.assertEqual([row["output"] for row in requests], ["figures/panel_c.svg"])
        workflow.save(self.work/"reviewed.svg", PANEL.replace("10 mg", "12 mg").encode())
        workflow.save(self.work/"series.json", {"generated_svg":{"figures/panel_c.svg":"reviewed.svg"}})
        self.run_case()
        self.assertIn("Carbon monoxide 12 mg", labels(ET.parse(self.out/"figures/panel_c.svg").getroot()))
        self.assertFalse((self.work/"image_model_requests.json").exists())
        self.run_case(review=True)

    def test_independent_effect_markers_and_shared_marker_rejection(self):
        colors = {"activation":"#228855", "inhibition":"#BA3322"}
        for field in ("effect_colors", "palette_roles"):
            self.put("style.json", dict(STYLE, **{field:colors}))
            for name in self.run_case()["figures"]:
                objects = ids(ET.parse(self.out/name).getroot())
                for edge, marker, prop, effect in (("go","head","fill","activation"),
                                                    ("block","stop","stroke","inhibition")):
                    self.assertEqual(objects[edge].get("stroke"), colors[effect])
                    self.assertEqual(objects[marker][0].get(prop), colors[effect])
        self.put(self.names[1], PANEL.replace("url(#stop)", "url(#head)"))
        self.assertIn("marker", str(self.run_case(2)["uncertainty"]).lower())

    def test_real_previews_and_restricted_delivery(self):
        self.case["output_contract"]["allowed_files"] = self.required
        self.put("case.json", self.case)
        self.run_case(render=True)
        self.assertEqual(set(workflow.snapshot(self.out)), set(self.required))
        report = read(self.work/"private-evidence/inspection.json")
        if all(row["render"]["mode"] == "geometry" for row in report["panels"]):
            # The optional renderer may be absent on a standard-library-only installation.
            self.assertNotIn("contact_sheet", report)
            self.assertTrue(report["warnings"])
            self.run_case(review=True, render=True)
            return
        self.assertEqual(report["contact_sheet"], "previews/contact_sheet.png")
        data = (self.work/report["contact_sheet"]).read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        from PIL import Image
        with Image.open(io.BytesIO(data)) as sheet:
            self.assertGreater(sheet.width, 2*480)
            self.assertGreater(sheet.height, 235)
            sheet.load()
        for record in report["panels"]:
            self.assertFalse(record["render"]["uniform"])
            self.assertIn(record["render"]["backend"], audit._BACKENDS)
        self.run_case(review=True, render=True)

    def test_disk_science_changes_are_blocked(self):
        self.run_case()
        path = self.out/self.required[0]
        original = path.read_bytes()
        receipt = (self.out/"result.json").read_bytes()
        for change in ("quantity", "nested annotation", "symbol", "direction", "dash"):
            with self.subTest(change=change):
                root = ET.fromstring(original)
                if change == "quantity":
                    target = root.find('.//{*}text[@y="119"]')
                    target.text = target.text.replace("10 mg", "11 mg")
                elif change == "nested annotation":
                    group = root.find('.//{*}g[@transform]')
                    group.remove(group.find("{*}text"))
                elif change == "symbol":
                    symbol = root.find(".//{*}symbol")
                    symbol.remove(symbol.find("{*}path"))
                elif change == "direction":
                    ids(root)["go"].set("d", "M350 45 H240")
                else:
                    ids(root)["go"].set("stroke-dasharray", "none")
                path.write_bytes(ET.tostring(root))
                result = self.run_case(2, review=True)
                self.assertIn(self.required[0], str(result["uncertainty"]))
                path.write_bytes(original)
                (self.out/"result.json").write_bytes(receipt)
        self.run_case(review=True)

    def test_pre_mount_loss_cannot_become_the_expected_release(self):
        mount = assets.mount
        def damaged(raw, rules):
            return mount(raw, rules).replace(b"5 mW", b"7 mW")
        with patch.object(assets, "mount", side_effect=damaged):
            self.run_case(2)
        self.assertFalse((self.out/self.required[0]).exists())

    def test_static_doctype_units_and_forbidden_active_svg(self):
        dtd = ('<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
               '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">')
        for unit in ("96px", "72pt", "6pc", "25.4mm", "2.54cm", "1in"):
            doc = svg.parse((dtd+f'<svg width="{unit}" height="1in"/>').encode())
            self.assertAlmostEqual(svg.viewport(doc.documentElement)[2], 96)
            self.assertAlmostEqual(audit._measure(unit), 96)
        for raw in ('<!DOCTYPE svg [<!ENTITY x "bad">]><svg/>', '<!DOCTYPE svg SYSTEM "local.dtd"><svg/>',
                    '<svg onload="go()"/>', '<svg><script/></svg>', '<svg><animateMotion/></svg>',
                    '<svg><style>@import "bad.css";</style></svg>',
                    '<svg><style>g > rect { fill:url(https://invalid.example/p) }</style></svg>'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                svg.parse(raw.encode())

    def test_curve_arc_polygon_and_line_bounds(self):
        for element, expected in (
                ('<path d="m10 20 c0 40 40 40 40 0"/>', (10,20,40,30)),
                ('<path d="M0 0 Q10 20 20 0 t20 0"/>', (0,-10,40,20)),
                ('<path d="M0 0 a10 10 0 0 1 20 0"/>', (0,-10,20,10)),
                ('<polygon points="-2,1 3,9 4,0"/>', (-2,0,6,9)),
                ('<polyline points="2 1 3 12 5 8"/>', (2,1,3,11)),
                ('<line x1="8" y1="6" x2="1" y2="2"/>', (1,2,7,4))):
            node = svg.parse(("<svg>"+element+"</svg>").encode()).documentElement.firstChild
            with self.subTest(element=element):
                for actual, wanted in zip(assets.location(node), expected):
                    self.assertAlmostEqual(actual, wanted)

    def test_reject_ambiguous_groups_and_empty_icons(self):
        marked = PLACE.replace("<rect", '<rect data-role="placeholder"')
        for fragment in (marked+marked, PLACE+'<path marker-end="url(#head)" d="M1 2 H3"/>',
                         PLACE+'<g data-asset="other"/>'):
            self.put(self.names[0], PANEL.replace(PLACE, fragment))
            self.run_case(2)
        self.put(self.names[0], PANEL)
        for hidden in ("", '<path d="M0 0"/>', '<rect width="5" height="5" opacity="0"/>',
                       '<defs><circle r="5"/></defs>', '<path d="M1 1L4 4" fill="none"/>'):
            self.put("tube.svg", '<svg viewBox="0 0 10 10">'+hidden+'</svg>')
            self.assertIn("geometry", str(self.run_case(2)["uncertainty"]))

    def test_declarative_style_and_terminology_aliases(self):
        style = release.normalize_style({"font_sizes":{"body":15, "heading":20, "note":11},
                                         "palette":{"support":BLUE, "active":ORANGE},
                                         "class_colors":{"site":"red"}, "role_colors":{"ligand":"gold"},
                                         "color_map":{"#abc":"blue"}, "effect_colors":{"activation":"green"}})
        self.assertEqual(style["typography"], {"family":"DejaVu Sans", "size":15, "title":20, "small":11})
        self.assertEqual(style["color_map"], {"#AABBCC":"#0000FF"})
        self.assertEqual(release.normalize_style(style), style)
        source = ('<svg viewBox="0 0 64 64"><circle id="a" class="site" r="3" data-slot="1"/>'
                  '<circle id="b" data-role="ligand" r="3" fill="#abc"/>'
                  '<circle id="c" data-role="active" r="3"/></svg>')
        objects = ids(ET.fromstring(svg.harmony(source.encode(), style, (None, {}), {})))
        self.assertEqual([objects[k].get("fill") for k in "abc"], ["#FF0000", "#FFD700", ORANGE])
        for before, after in (("raw","standard"), ("before","after"), ("原术语","统一术语"), ("旧词","定稿")):
            self.put("terms.csv", f"\n{before},{after}\n\nCO,Carbon monoxide\n  , \n")
            self.assertEqual(svg.glossary(self.src/"terms.csv")[1], {"CO":"Carbon monoxide"})
        for bad in ("CO,\n", ",gas\n", "CO,gas\nCO,other\n"):
            self.put("terms.csv", "variant,preferred\n"+bad)
            with self.assertRaises(ValueError):
                svg.glossary(self.src/"terms.csv")
        for invalid in ({"connector_width":float("inf")}, {"font_sizes":{"body":0}},
                        {"palette":["grey","gray"]}, {"stroke_width":-1}):
            with self.assertRaises(ValueError):
                release.normalize_style(invalid)

    def test_priority_and_nested_result_schema(self):
        self.put("scheme.json", {"palette":["red"]})
        self.put("style_config.json", {"palette":["green"]})
        self.put("assets_map_resolved.json", "{malformed")
        self.put("terminology.json", {"CO":"gas"})
        self.case["output_contract"]["result_json"] = {
            "type":"object", "properties":{"figures":{"type":"array"}, "total":{"type":"integer"}},
            "required":["figures","total"]}
        self.put("case.json", self.case)
        self.assertEqual(self.run_case()["total"], 2)
        self.assertEqual(read(self.out/"scheme.json")["palette"], STYLE["palette"])
        (self.src/"style.json").unlink()
        (self.src/"terms.csv").unlink()
        self.run_case()
        self.assertEqual(read(self.out/"scheme.json")["palette"], ["#008000"])
        self.assertEqual(read(self.out/"terminology.json"), {"CO":"gas"})
        (self.src/"style_config.json").unlink()
        self.run_case()
        self.assertEqual(read(self.out/"scheme.json")["palette"], ["#FF0000"])
        workflow.save(self.work/"series.json", {"panels":self.names, "scheme":{}, "terms":{}, "assets_map":{}})
        self.assertEqual(self.run_case()["figures"], self.required[:-1])
        self.assertEqual(read(self.out/"terminology.json"), {})
        self.assertEqual(read(self.out/"assets_map_resolved.json"), {"assets":{}})
        self.assertEqual(read(self.out/"style_config.json")["palette"], release.DEFAULT["palette"])

    def test_backend_order_corrupt_png_and_geometry_fallback(self):
        from PIL import Image
        output = io.BytesIO()
        image = Image.new("RGB", (8,8), "white")
        image.putpixel((4,0), (0,0,0))
        image.save(output, "PNG")
        valid = output.getvalue()
        calls = []
        def fake(backend, *args):
            calls.append(backend)
            if backend == "resvg_py":
                return valid[:-1]
            if backend == "cairosvg":
                raise OSError("renderer unavailable")
            if backend == "rsvg-convert":
                return valid[:33]+b"bad"+valid[36:]
            return valid
        target = self.work/"test.png"
        with patch.object(audit, "_render_png", side_effect=fake):
            details = audit.render_sample(PANEL.encode(), target)
        self.assertEqual([name.lower() for name in calls], ["resvg_py", "cairosvg", "rsvg-convert", "pymupdf"])
        self.assertEqual(details["edge_pixels"], 1)
        self.assertFalse(details["uniform"])
        self.assertEqual(target.read_bytes(), valid)
        with patch.object(audit, "_render_png", side_effect=ImportError):
            self.assertEqual(audit.render_sample(PANEL.encode(), target)["mode"], "geometry")

    def test_inspect_starter_freezes_source_and_can_build(self):
        cmd = [sys.executable, "-B", SCRIPTS/"style_panels.py", "--inspect",
               "-i", self.src, "-w", self.work, "-o", self.out]
        result = subprocess.run(cmd, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.out.exists())
        digest = (self.work/"series_digest.md").read_text(encoding="utf-8")
        for token in ("connectors 2", "5 mW", "Sample tube", "CO²⁺", "M240 45 H350", "url(#stop)", "5 3"):
            self.assertIn(token, digest)
        starter = read(self.work/"starter.json")
        self.assertEqual(starter["terms"]["Sample tube"], "Vial")
        self.assertEqual(starter["assets_map"]["assets"]["tube"]["required_counts"],
                         self.rules["required_counts"]["tube"])
        workflow.save(self.work/"series.json", starter)
        self.run_case()
        self.run_case(review=True)

    def test_missing_asset_required_without_a_match_and_absent_old_rules(self):
        # A positive count must block even without a selector hit. An unused old member may be absent.
        self.run_case()
        dirs = self.clean_handoff("no-match")
        src, work, _ = dirs
        data = read(src/PACK[1])
        row = data["assets"]["tube"]
        del row["inline_svg"]
        row.update(selectors=["#absent"], labels=["absent"])
        workflow.save(src/PACK[1], data)
        self.run_case(folders=dirs)
        workflow.save(work/"series.json", {"required_counts":{"tube":{"series_c":1}}})
        result = self.run_case(2, folders=dirs)
        self.assertIn("inline_svg", str(result["uncertainty"]))

    def test_physical_dimensions_preserve_snapshot_across_repeated_handoffs(self):
        self.put("tube.svg", TUBE.replace('viewBox="0 0 20 40"', 'width="12pt" height="2.54cm"'))
        self.run_case()
        original = read(self.out/PACK[1])["assets"]["tube"]
        dirs = self.clean_handoff("physical")
        self.run_case(folders=dirs)
        imported = read(dirs[2]/PACK[1])["assets"]["tube"]
        self.assertEqual(imported, original)
        row = assets.config({"tube":imported})["tube"]
        rebuilt = assets.read_icon(dirs[0], "tube", row)
        symbols = svg.symbols((dirs[2]/"figures/series_c.svg").read_bytes())
        self.assertEqual(rebuilt, symbols[original["symbol"]])
        self.assertEqual(row, original)
