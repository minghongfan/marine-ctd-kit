import sys; sys.dont_write_bytecode = True
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from audit import inspect_layout
    import audit
    import style_panels as style
except ImportError as exc:
    raise RuntimeError("Keep the panel auditor with these tests") from exc
finally:
    sys.path.pop(0)


def check(content, canvas='viewBox="10 20 260 130"'):
    return inspect_layout(ET.fromstring(
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" {canvas}>'
        '<defs><symbol id="cell" viewBox="0 0 24 18"><rect width="24" height="18"/>'
        '<text x="-20" y="-10">unused</text></symbol></defs>'+content+'</svg>'))


class PanelBounds(unittest.TestCase):
    def test_css_keywords_and_nested_alpha(self):
        self.assertEqual(len(style.COLORS), 148)
        self.assertEqual(style.rgb("RebeccaPurple"), "#663399")
        self.assertEqual(style.rgb("lightgoldenrodyellow"), "#FAFAD2")
        self.assertEqual(style.rgb("slategrey"), style.rgb("SlateGray"))
        self.assertEqual(style.composite("navy", "white", ".5", "50%", ".5"), "#DFDFEF")
        self.assertEqual(style.composite("#000", "white", 0), "#FFFFFF")
        self.assertEqual(style.composite("blue", "white", 1), "#0000FF")
        self.assertEqual(style.paint_alpha("#1238"), style.paint_alpha("#11223388"))
        self.assertEqual(style.paint_alpha("rgba(255,255,255,.35)"), style.opacity("35%"))
        self.assertEqual(style.paint_alpha("rgb(15 20 43 / 40%)"), style.opacity(".4"))
        self.assertEqual(style.paint_alpha("transparent"), 0)
        for wrong in ("newshade", "#BEEGFE", "#00000000"):
            with self.assertRaises(ValueError):
                style.rgb(wrong)

    def test_renderer_absence_preserves_geometry_checks(self):
        with patch.dict(sys.modules, {"pymupdf": None}):
            self.assertEqual(audit.render_sample(b"<svg/>", None)["mode"], "geometry")
        with patch("audit.subprocess.run") as process:
            process.return_value.returncode = 1
            self.assertEqual(audit.raster_review(b"<svg/>", Path("unused.png"))["mode"], "geometry")
        self.assertIn("overlap", str(check('<use href="#cell" x="40" y="55"/>'
                                          '<use href="#cell" x="54" y="59"/>')))

    def test_inherited_anchor_transforms_and_symbol_fallback(self):
        scene = ('<g transform="translate(40 60) scale(2)"><use id="anode" xlink:href="#cell"/></g>'
                 '<text id="label" x="116" y="85" style="font-size:12px;text-anchor:end">'
                 'Nickel <tspan>oxide</tspan></text>')
        issues = check(scene)
        self.assertEqual(len(issues), 1)
        self.assertTrue(all(word in issues[0] for word in ("overlap", "anode", "label")))
        self.assertEqual(check(scene.replace("end", "start")), [])

    def test_viewbox_offsets_rotation_and_icon_clipping(self):
        scene = ('<use href="#cell" x="246" y="132" width="24" height="18"/>'
                 '<g transform="matrix(1 0 0 1 20 30)"><text x="20" y="10" '
                 'transform="rotate(90 20 10)">Ni electrode</text></g>')
        self.assertEqual(check(scene), [])
        self.assertIn("clipping", str(check(scene.replace('x="246"', 'x="247"'))))
        self.assertIn("clipping", str(check(scene.replace("rotate(90", "rotate(-90"))))
        self.assertIn("clipping", str(check('<text x="6" y="34">Ag</text>')))

    def test_multiline_labels_and_hidden_elements(self):
        scene = ('<g font-size="12"><text x="30" y="50">Fe<tspan x="30" dy="2em">Ni</tspan></text>'
                 '<text x="31" y="74">Cu</text><g style="display:none">'
                 '<use href="#cell" x="-300"/><text y="10">Zn</text></g></g>')
        self.assertIn("overlap", str(check(scene)))
        self.assertEqual(check(scene.replace('y="74"', 'y="62"')), [])
        self.assertEqual(check('<text x="10" y="20">C<tspan font-size="75%">2</tspan>H</text>',
                               'width="100px" height="50"'), [])

    def test_unknown_geometry_never_passes_silently(self):
        self.assertIn("Unresolved", str(check('<use href="#ghost"/>')))
        for canvas in ('viewBox="0 0 10 0"', 'width="100%"', 'viewBox="0 0 nan 120"'):
            with self.subTest(canvas=canvas), self.assertRaises(ValueError):
                check("", canvas)
        with self.assertRaises(ValueError):
            check('<g transform="bogus(2)"><text>Pt(111)</text></g>')
