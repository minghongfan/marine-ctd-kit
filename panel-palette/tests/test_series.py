import sys; sys.dont_write_bytecode = True
import hashlib
import json
import struct
import subprocess
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)


TOOLS = Path(__file__).resolve().parents[1] / "scripts"
ICON = """<symbol id='electrode' viewBox='0 0 40 30'>
  <rect x='2' y='1' width='14' height='28' fill='#AE4313'/>
  <path d='M22 4 L38 4 L38 26 L22 26 Z' fill='#239FBC' stroke='#232031'/>
</symbol>"""
PANEL = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 250">
<defs>
{icon}
<marker id="head" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
  <path d="M0 0 L8 4 L0 8 Z" fill="#670500"/>
</marker>
<marker id="stop" markerWidth="8" markerHeight="8" refX="4" refY="4" orient="auto">
  <path d="M4 0 V8" stroke="#670500" stroke-width="2"/>
</marker>
</defs>
<rect id="paper" data-role="background" x="0" y="0" width="640" height="250" fill="#FCFAE4"/>
<rect id="anode" data-role="node" data-index="1" x="40" y="90" width="110" height="70" fill="{tone}"/>
<rect id="cathode" data-role="node" data-index="0" x="410" y="90" width="110" height="70" fill="#CCEEEE"/>
<use id="cell" href="#electrode" x="550" y="100" width="60" height="45"/>
<path id="forward" data-role="connector" data-effect="activation" d="M160 105 H400"
      stroke="#670500" fill="none" marker-end="url(#head)"/>
<line id="blocked" data-role="connector" data-effect="inhibition" x1="160" y1="145" x2="400" y2="145"
      stroke="#B45327" marker-start="url(#stop)"/>
<text id="material" x="40" y="45" font-family="serif" font-size="17" fill="{tone}">Ni <tspan>foam</tspan> | Ni | nickel support</text>
<text id="condition" x="40" y="211" fill="#672018">CO₂ selectivity at 320 K</text>
</svg>
"""


def write(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False) + "\n").encode())


def inventory(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}


def elements(path):
    return {el.get("id"): el for el in ET.parse(path).iter() if el.get("id")}


def intensity_map():
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind+body))
    header = struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0)
    pixels = b"".join(b"\0" + bytes(16*(x+y) for x in range(8)) for y in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


class ElectrodeSeries(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [temp/d for d in ("source", "scratch", "artifacts")]
        self.src.mkdir()
        self.work.mkdir()
        self.panels = ["kinetics.svg", "selectivity.svg"]
        for name, tone in zip(self.panels, ["#9F5020", "#302D67"]):
            (self.src/name).write_bytes(PANEL.format(icon=ICON, tone=tone).encode())
        (self.src/"terms.csv").write_bytes(
            b"original,replacement\nNi,nickel\nNi foam,nickel support\nnickel support,porous electrode\n")
        (self.src/"task.md").write_bytes(b"Align the electrode schematics and preserve every reaction direction.")
        self.contract = dict(figures="array", total="integer", style="string", review="string")
        write(self.src/"case.json", dict(case_id="alloy-017", output_contract=self.contract))
        self.scheme = dict(background="#FFFFFF", palette=["#0072B2", "#E69F00"], text="#132435",
                           connector="#364452", typography=dict(family="DejaVu Sans", size=14))
        self.design = dict(panels=self.panels, scheme=self.scheme,
                           bind=dict(figures="$panels", total="$count", style="scheme.json", review="inspection.json"))

    def read(self, name):
        return json.loads((self.out/name).read_bytes())

    def run_tool(self, tool="style_panels", ok=True):
        if tool == "style_panels":
            write(self.work/"series.json", self.design)
        before = inventory(self.src)
        proc = subprocess.run([sys.executable, "-B", TOOLS/(tool+".py"), "-i", self.src, "-w", self.work,
                               "-o", self.out], capture_output=True)
        self.assertEqual(inventory(self.src), before)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        result = self.read("result.json")
        self.assertEqual(result["case_id"], "alloy-017")
        self.assertTrue(self.contract.keys() <= result.keys())
        self.assertEqual(result["status"], "completed" if ok else "partial")
        return result

    def test_help(self):
        for name in ("style_panels", "audit"):
            run = subprocess.run([sys.executable, "-B", TOOLS/(name+".py"), "--help"], capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn(b"usage:", run.stdout)

    def test_series_uses_one_scheme_and_preserves_assets(self):
        result = self.run_tool()
        self.assertEqual(result["figures"], self.panels)
        self.assertEqual(result["total"], 2)
        self.assertEqual(self.read(result["style"]), self.scheme)
        self.assertEqual(self.read(result["review"])["issues"], [])
        self.assertFalse((self.out/"image_model_requests.json").exists())
        for name in self.panels:
            with self.subTest(panel=name):
                before, after = elements(self.src/name), elements(self.out/name)
                self.assertEqual((self.out/name).read_bytes().count(ICON.encode()), 1)
                self.assertEqual(after["paper"].get("fill").upper(), self.scheme["background"])
                for k, node in enumerate(("cathode", "anode")):
                    self.assertEqual(after[node].get("fill").upper(), self.scheme["palette"][k])
                for key in ("material", "condition"):
                    label = after[key]
                    self.assertEqual(label.get("fill").upper(), self.scheme["text"])
                    self.assertEqual(label.get("font-family"), "DejaVu Sans")
                    self.assertEqual(float(label.get("font-size").removesuffix("px")), 14)
                for attr in ("href", "x", "y", "width", "height"):
                    self.assertEqual(after["cell"].get(attr), before["cell"].get(attr))
                for key in ("forward", "blocked"):
                    self.assertEqual(after[key].get("stroke").upper(), self.scheme["connector"])
                    for attr in ("data-effect", "d", "marker-start", "marker-end", "x1", "y1", "x2", "y2"):
                        self.assertEqual(after[key].get(attr), before[key].get(attr))
                self.assertEqual(after["forward"].get("fill"), "none")
        self.assertEqual(self.run_tool("audit"), result)

    def test_longest_phrase_across_spans_replaced_once(self):
        self.run_tool()
        labels = elements(self.out/self.panels[0])
        self.assertEqual("".join(labels["material"].itertext()), "nickel support | nickel | porous electrode")
        self.assertEqual("".join(labels["condition"].itertext()), "CO₂ selectivity at 320 K")
        original = (self.out/self.panels[0]).read_bytes()
        self.run_tool()
        self.assertEqual((self.out/self.panels[0]).read_bytes(), original)

    def test_disk_audit_detects_icon_arrow_and_label_tampering(self):
        for old, new in [(b"#AE4313", b"#000000"), (b"url(#head)", b"url(#stop)"),
                         (b"M160 105 H400", b"M400 105 H160"), (b"320 K", b"350 K")]:
            with self.subTest(original=old):
                self.run_tool()
                target = self.out/self.panels[1]
                raw = target.read_bytes()
                self.assertIn(old, raw)
                target.write_bytes(raw.replace(old, new))
                self.run_tool("audit", ok=False)

    def test_overlap_and_clipping_are_advisory(self):
        file = self.src/self.panels[0]
        original = file.read_bytes()
        for point, issue in [(b'x="435" y="123"', "overlap"), (b'x="622" y="211"', "clipping")]:
            with self.subTest(issue=issue):
                file.write_bytes(original.replace(b'x="40" y="211"', point))
                result = self.run_tool()
                self.assertEqual(result["uncertainty"], [])
                self.assertIn(issue, " ".join(self.read("inspection.json")["warnings"]).lower())
                self.assertEqual(self.run_tool("audit"), result)

    def test_raster_and_missing_panels_are_reported(self):
        self.panels.extend(["mapping.png", "absent.svg"])
        (self.src/"mapping.png").write_bytes(intensity_map())
        self.run_tool(ok=False)
        requests = json.dumps(self.read("image_model_requests.json"))
        for name in self.panels[2:]:
            self.assertIn(name, requests)
        self.assertFalse((self.out/"mapping.svg").exists())
        self.assertFalse((self.out/"absent.svg").exists())

    def test_required_roles_and_binding_validation(self):
        self.scheme["palette"] = []
        self.run_tool(ok=False)
        self.scheme["palette"] = ["#0072B2", "#E69F00"]
        self.design["bind"].pop("style")
        self.run_tool(ok=False)
        self.design["bind"]["style"] = "invented.svg"
        self.run_tool(ok=False)

    def test_shared_symbol_and_generated_canvas(self):
        self.design["library"] = "components.svg"
        library = '<svg xmlns="http://www.w3.org/2000/svg"><defs>'+ICON+'</defs></svg>'
        (self.src/"components.svg").write_bytes(library.encode())
        for file in self.panels:
            path = self.src/file
            xml = path.read_text(encoding="utf-8").replace(ICON, "")
            path.write_bytes(("\n".join(line for line in xml.splitlines() if 'id="paper"' not in line)).encode())
        self.run_tool()
        for file in self.panels:
            path = self.out/file
            self.assertEqual(path.read_bytes().count(ICON.encode()), 1)
            root = ET.parse(path).getroot()
            self.assertEqual(root[0].get("fill"), self.scheme["background"])
            self.assertEqual(root[0].get("data-panel-canvas"), "true")
            self.assertEqual(len(root.findall(".//{*}use")), 1)
        self.run_tool("audit")
        (self.src/"components.svg").write_bytes(library.replace("AE4313", "FF2211").encode())
        self.run_tool("audit", ok=False)

    def test_inline_style_and_chemical_boundaries(self):
        panel = self.src/self.panels[0]
        original = panel.read_text(encoding="utf-8")
        changed = original.replace('id="condition"', 'id="condition" style="fill:red;font-size:8px;opacity:0.9"')
        changed = changed.replace("CO₂ selectivity at 320 K", 'NiO + Ni + CO<tspan baseline-shift="sub">2</tspan>')
        panel.write_bytes(changed.encode())
        self.run_tool()
        item = elements(self.out/panel.name)["condition"]
        self.assertEqual("".join(item.itertext()), "NiO + nickel + CO2")
        self.assertIn(self.scheme["text"], item.get("style"))
        self.assertIn("14px", item.get("style"))
        self.assertIn("0.9", item.get("style"))
        self.assertEqual(item[0].get("baseline-shift"), "sub")
        self.assertEqual(float(item[0].get("font-size")), 10.5)

    def test_unknown_marker_and_embedded_raster(self):
        panel = self.src/self.panels[0]
        original = panel.read_bytes()
        panel.write_bytes(original.replace(b"url(#head)", b"url(#ghost)"))
        self.run_tool(ok=False)
        self.assertIn("marker", str(self.read("inspection.json")["issues"]))
        panel.write_bytes(original.replace(b"</svg>", b'<image href="scan.png"/></svg>'))
        with case_scratch() as root:
            self.out = Path(root)
            self.run_tool(ok=False)
            self.assertIn("embedded raster", str(self.read("image_model_requests.json")))
            self.assertFalse((self.out/panel.name).exists())

    def test_stylesheet_outlines_and_inline_font_shorthand(self):
        panel = self.src/self.panels[0]
        xml = panel.read_text(encoding="utf-8")
        css = '<style>rect.outline {fill:none;stroke:#555555;stroke-width:2}</style>'
        xml = xml.replace("<defs>", css+"<defs>")
        xml = xml.replace('id="anode"', 'id="anode" class="outline"')
        xml = xml.replace('id="material"', 'id="material" style="font-size:19px;font:italic 27px Georgia"')
        panel.write_bytes(xml.encode())
        self.run_tool()
        nodes = elements(self.out/panel.name)
        self.assertNotIn("fill:", nodes["anode"].get("style"))
        self.assertIn("stroke: #E69F00", nodes["anode"].get("style"))
        style = nodes["material"].get("style")
        self.assertGreater(style.index("font-size: 14px"), style.index("font: italic"))
        self.assertGreater(style.index("font-family: DejaVu Sans"), style.index("font: italic"))
        self.run_tool("audit")

    def test_named_palette_stroke_and_layer_opacity(self):
        self.scheme.update(background="white", connector="darkSlateGrey", palette=["olive", "navy"])
        self.scheme["typography"]["stroke"] = 2.75
        path = self.src/self.panels[0]
        text = path.read_text(encoding="utf-8").replace('<rect id="anode"', '<g opacity=".5"><rect id="anode"')
        text = text.replace('id="anode" data-role', 'id="anode" opacity="50%" fill-opacity="0.5" data-role')
        text = text.replace('<rect id="cathode"', '</g><rect id="cathode"')
        path.write_bytes(text.encode())
        self.run_tool()
        nodes = elements(self.out/path.name)
        self.assertEqual(nodes["anode"].get("fill"), "#000080")
        self.assertEqual(nodes["forward"].get("stroke-width"), "2.75")
        self.assertEqual(nodes["head"][0].get("fill"), "#2F4F4F")
        self.assertEqual(nodes["stop"][0].get("stroke"), "#2F4F4F")
        report = self.read("inspection.json")["panels"][0]
        self.assertIn("#DFDFEF", report["colors_on_canvas"])
        render = report["render"]
        if render["mode"] == "PyMuPDF":
            self.assertFalse(render["uniform"])
            preview = self.work/"previews"/(path.name+".png")
            self.assertEqual(hashlib.sha256(preview.read_bytes()).hexdigest(), render["digest"])
        else:
            self.assertEqual(render["mode"], "geometry")
            self.assertTrue(render["note"])
        self.run_tool("audit")
        self.scheme["palette"] = ["grey", "gray"]
        self.run_tool(ok=False)

    def test_source_paint_alpha_survives_recoloring(self):
        path = self.src/self.panels[0]
        xml = path.read_text(encoding="utf-8")
        xml = xml.replace('id="anode"', 'id="anode" style="fill:rgba(15,25,125,.4);fill-opacity:.5"')
        xml = xml.replace('id="forward"', 'id="forward" style="stroke:#00557780;stroke-opacity:.35"')
        path.write_bytes(xml.encode())
        self.run_tool()
        nodes = elements(self.out/path.name)
        self.assertAlmostEqual(float(nodes["anode"].get("fill-opacity")), .2)
        self.assertAlmostEqual(float(nodes["forward"].get("stroke-opacity")), 128/255*.35)
        self.run_tool("audit")

    def test_reaudit_rejects_altered_scheme_or_result(self):
        for name, key in (("scheme.json", "text"), ("result.json", "figures"), ("inspection.json", "panels")):
            with self.subTest(name=name):
                self.run_tool()
                data = self.read(name)
                data[key] = "changed"
                write(self.out/name, data)
                self.run_tool("audit", ok=False)
