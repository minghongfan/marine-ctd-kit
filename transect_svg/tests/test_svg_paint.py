import sys; sys.dont_write_bytecode = True
"""Unit tests for core.svg_paint."""

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.svg_paint import (
    DEFAULT_MARINE_PALETTE,
    W3C_NAMED_COLORS,
    apply_role_locked_palette,
    audit_paint_hygiene,
    combine_alpha,
    contrast_ratio,
    parse_color,
    relative_luminance,
    resolve_css_vars,
    strip_styles_and_resolve_paint,
)


class TestSvgPaint(unittest.TestCase):
    def test_w3c_named_colors_exact_148_and_rebeccapurple(self) -> None:
        self.assertEqual(len(W3C_NAMED_COLORS), 148)
        self.assertEqual(W3C_NAMED_COLORS["rebeccapurple"], "#663399")
        self.assertEqual(W3C_NAMED_COLORS["darkslategray"], "#2f4f4f")
        self.assertEqual(W3C_NAMED_COLORS["darkslategrey"], "#2f4f4f")
        parsed = parse_color("LightSeaGreen")
        self.assertEqual(parsed["kind"], "rgba")
        self.assertEqual(parsed["hex"], "#20b2aa")
        self.assertEqual(parsed["alpha"], 1.0)

    def test_parse_hex_3_4_6_8_digits(self) -> None:
        p3 = parse_color("#0af")
        self.assertEqual(p3["hex"], "#00aaff")
        self.assertEqual(p3["alpha"], 1.0)

        p4 = parse_color("#0af8")
        self.assertEqual(p4["hex"], "#00aaff")
        self.assertAlmostEqual(p4["alpha"], 0x88 / 255.0, places=3)

        p6 = parse_color("#0B4F6C")
        self.assertEqual(p6["hex"], "#0b4f6c")

        p8 = parse_color("#0b4f6c80")
        self.assertEqual(p8["hex"], "#0b4f6c")
        self.assertAlmostEqual(p8["alpha"], 128 / 255.0, places=3)

    def test_parse_rgb_rgba_comma_and_space_slash_percent(self) -> None:
        c1 = parse_color("rgb(11, 79, 108)")
        self.assertEqual(c1["hex"], "#0b4f6c")
        c2 = parse_color("rgba(11, 79, 108, 0.5)")
        self.assertEqual(c2["hex"], "#0b4f6c")
        self.assertAlmostEqual(c2["alpha"], 0.5, places=4)
        c3 = parse_color("rgb(100% 0% 50% / 40%)")
        self.assertEqual(c3["rgb"], (255, 0, 128))
        self.assertAlmostEqual(c3["alpha"], 0.4, places=4)

    def test_parse_hsl_hsla_angle_units_deg_rad_grad_turn(self) -> None:
        c_deg = parse_color("hsl(120deg, 100%, 50%)")
        self.assertEqual(c_deg["rgb"], (0, 255, 0))
        c_turn = parse_color("hsl(0.5turn 100% 50% / 0.25)")
        self.assertEqual(c_turn["rgb"], (0, 255, 255))
        self.assertAlmostEqual(c_turn["alpha"], 0.25, places=4)
        c_grad = parse_color("hsla(200grad, 100%, 50%, 50%)")
        self.assertEqual(c_grad["rgb"], (0, 255, 255))
        self.assertAlmostEqual(c_grad["alpha"], 0.5, places=4)
        c_rad = parse_color("hsl(0rad, 100%, 50%)")
        self.assertEqual(c_rad["rgb"], (255, 0, 0))

    def test_parse_none_transparent_currentcolor_url_invalid(self) -> None:
        self.assertEqual(parse_color("none")["kind"], "none")
        tr = parse_color("transparent")
        self.assertEqual(tr["kind"], "rgba")
        self.assertEqual(tr["alpha"], 0.0)
        self.assertEqual(parse_color("currentColor")["kind"], "currentColor")
        self.assertEqual(parse_color("url(#grad1)")["kind"], "url")
        self.assertEqual(parse_color("not-a-color")["kind"], "invalid")

    def test_resolve_nested_css_vars_and_fallback(self) -> None:
        props = {"--base": "#0b4f6c", "--alias": "var(--base)"}
        self.assertEqual(resolve_css_vars("var(--alias)", props), "#0b4f6c")
        self.assertEqual(resolve_css_vars("var(--missing, var(--alias))", props), "#0b4f6c")
        self.assertEqual(resolve_css_vars("var(--missing, rgba(1, 2, 3, 0.5))", props), "rgba(1, 2, 3, 0.5)")

    def test_multiplicative_alpha_fill_and_stroke(self) -> None:
        self.assertAlmostEqual(combine_alpha(0.5, 0.4), 0.2, places=4)
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<rect id="r1" fill="rgba(11, 79, 108, 0.5)" fill-opacity="0.6" '
            'stroke="hsla(14, 70%, 50%, 0.8)" stroke-opacity="0.5" stroke-width="2"/>'
            "</svg>"
        )
        res = strip_styles_and_resolve_paint(svg)
        r1 = list(svg)[0]
        self.assertEqual(r1.attrib["fill"], "#0b4f6c")
        self.assertAlmostEqual(float(r1.attrib["fill-opacity"]), 0.3, places=4)
        self.assertAlmostEqual(float(r1.attrib["stroke-opacity"]), 0.4, places=4)
        self.assertGreaterEqual(res["alpha_multiplications"], 2)

    def test_strip_style_cascade_specificity_and_inline_override(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            "<style>"
            "rect { fill: red; stroke: blue; }"
            ".cls { fill: green; }"
            "#exact { fill: navy; }"
            "</style>"
            '<rect id="exact" class="cls" stroke-width="1" style="stroke: teal;"/>'
            "</svg>"
        )
        res = strip_styles_and_resolve_paint(svg)
        self.assertEqual(res["style_blocks_removed"], 1)
        self.assertEqual(res["inline_styles_resolved"], 1)
        rect = list(svg)[0]
        self.assertEqual(rect.attrib["fill"], "#000080")
        self.assertEqual(rect.attrib["stroke"], "#008080")
        self.assertNotIn("style", rect.attrib)

    def test_strip_style_descendant_child_and_attr_selectors(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            "<style>"
            'g.axes > line { stroke: slategray; }'
            'g#panel [data-role="highlight"] { fill: coral; }'
            "</style>"
            '<g class="axes"><line id="l1" x1="0" y1="0" x2="10" y2="10"/></g>'
            '<g id="panel"><g><rect id="r1" data-role="highlight" width="10" height="10"/></g></g>'
            "</svg>"
        )
        strip_styles_and_resolve_paint(svg)
        by_id = {e.attrib.get("id"): e for e in svg.iter() if e.attrib.get("id")}
        self.assertEqual(by_id["l1"].attrib["stroke"], "#708090")
        self.assertEqual(by_id["r1"].attrib["fill"], "#ff7f50")

    def test_strip_style_comments_and_keyframes_handling(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            "<style>"
            "/* comment */ @keyframes pulse { 0% { opacity: 0.2; } 100% { opacity: 1; } }"
            ":root { --k: #1b9aaa; } .c { fill: var(--k); }"
            "</style>"
            '<circle id="c1" class="c" r="5"/>'
            "</svg>"
        )
        strip_styles_and_resolve_paint(svg)
        c1 = list(svg)[0]
        self.assertEqual(c1.attrib["fill"], "#1b9aaa")

    def test_role_locked_palette_semantic_classification(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400">'
            '<rect id="bg" x="0" y="0" width="600" height="400" fill="#ffffff"/>'
            '<polygon id="bathy-seafloor" points="0,400 0,320 600,360 600,400" fill="#bba080"/>'
            '<rect id="omz-zone" x="40" y="100" width="200" height="50" fill="#ff3300"/>'
            '<text id="lbl" x="20" y="20" fill="#333333">Depth</text>'
            "</svg>"
        )
        apply_role_locked_palette(svg, DEFAULT_MARINE_PALETTE, canvas_area=240000.0)
        by_id = {e.attrib.get("id"): e for e in svg.iter() if e.attrib.get("id")}
        self.assertEqual(by_id["bg"].attrib["fill"], DEFAULT_MARINE_PALETTE["background"])
        self.assertEqual(by_id["bathy-seafloor"].attrib["fill"], DEFAULT_MARINE_PALETTE["land_benthic"])
        self.assertEqual(by_id["omz-zone"].attrib["fill"], DEFAULT_MARINE_PALETTE["highlight"])
        self.assertEqual(by_id["lbl"].attrib["fill"], DEFAULT_MARINE_PALETTE["text"])

    def test_fill_equals_stroke_auto_separation_and_audit(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<rect id="box" data-role="primary_data" fill="#0b4f6c" stroke="#0b4f6c" stroke-width="2"/>'
            "</svg>"
        )
        res = apply_role_locked_palette(svg, DEFAULT_MARINE_PALETTE)
        box = list(svg)[0]
        self.assertNotEqual(box.attrib["fill"], box.attrib["stroke"])
        self.assertEqual(len(res["fill_stroke_separations"]), 1)
        self.assertTrue(audit_paint_hygiene(svg)["clean"])

    def test_fill_stroke_near_collision_perceptual_separation(self) -> None:
        near_palette = dict(DEFAULT_MARINE_PALETTE)
        near_palette["secondary_data"] = "#0c506d"
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<rect id="box" fill="#0b4f6c" stroke="#0c506d" stroke-width="1.5"/>'
            "</svg>"
        )
        res = apply_role_locked_palette(svg, near_palette)
        box = list(svg)[0]
        self.assertNotEqual(box.attrib["fill"], box.attrib["stroke"])
        self.assertNotEqual(box.attrib["stroke"], "#0c506d")
        self.assertGreaterEqual(len(res["fill_stroke_separations"]), 1)

    def test_contrast_ratio_and_relative_luminance(self) -> None:
        self.assertAlmostEqual(relative_luminance((0, 0, 0)), 0.0, places=4)
        self.assertAlmostEqual(relative_luminance((255, 255, 255)), 1.0, places=4)
        self.assertAlmostEqual(contrast_ratio((0, 0, 0), (255, 255, 255)), 21.0, places=1)
        bg = parse_color(DEFAULT_MARINE_PALETTE["background"])["rgb"]
        txt = parse_color(DEFAULT_MARINE_PALETTE["text"])["rgb"]
        self.assertGreater(contrast_ratio(bg, txt), 12.0)

    def test_audit_paint_hygiene_detects_dirty_and_clean_svgs(self) -> None:
        dirty = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            "<style>.x{fill:red;}</style>"
            '<rect fill="var(--c)" stroke="hsl(10,50%,50%)" style="opacity:0.5"/>'
            '<rect fill="#112233" stroke="#112233" stroke-width="2"/>'
            "</svg>"
        )
        aud = audit_paint_hygiene(dirty)
        self.assertFalse(aud["clean"])
        self.assertEqual(aud["remaining_style_tags"], 1)
        self.assertEqual(aud["remaining_inline_styles"], 1)
        self.assertEqual(aud["remaining_css_vars"], 1)
        self.assertEqual(aud["remaining_hsl"], 1)
        self.assertEqual(len(aud["fill_stroke_collisions"]), 1)


if __name__ == "__main__":
    unittest.main()
