import sys; sys.dont_write_bytecode = True
"""Unit tests for core.svg_geometry."""

import math
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.svg_geometry import (
    Affine2D,
    audit_label_collisions,
    classify_svg_asset,
    extract_world_text_boxes,
    parse_svg_length,
    parse_transform,
    parse_viewbox,
    polygons_overlap_sat,
)


class TestSvgGeometry(unittest.TestCase):
    def test_affine_identity_and_translate(self) -> None:
        ident = Affine2D.identity()
        self.assertTrue(ident.is_identity())
        self.assertEqual(ident.apply_point(12.5, -4.0), (12.5, -4.0))
        t = Affine2D.translate(100.0, -25.0)
        self.assertEqual(t.apply_point(10.0, 40.0), (110.0, 15.0))

    def test_affine_scale_uniform_and_nonuniform(self) -> None:
        s1 = Affine2D.scale(2.0)
        self.assertEqual(s1.apply_point(5.0, 7.0), (10.0, 14.0))
        s2 = Affine2D.scale(2.0, 0.5)
        self.assertEqual(s2.apply_point(5.0, 8.0), (10.0, 4.0))

    def test_affine_rotate_origin_and_pivot(self) -> None:
        r90 = Affine2D.rotate(90.0)
        x, y = r90.apply_point(10.0, 0.0)
        self.assertAlmostEqual(x, 0.0, places=6)
        self.assertAlmostEqual(y, 10.0, places=6)

        rp = Affine2D.rotate(180.0, 50.0, 50.0)
        px, py = rp.apply_point(60.0, 50.0)
        self.assertAlmostEqual(px, 40.0, places=6)
        self.assertAlmostEqual(py, 50.0, places=6)

    def test_affine_skew_x_and_skew_y(self) -> None:
        sx = Affine2D.skew_x(45.0)
        x, y = sx.apply_point(0.0, 10.0)
        self.assertAlmostEqual(x, 10.0, places=6)
        self.assertAlmostEqual(y, 10.0, places=6)

        sy = Affine2D.skew_y(45.0)
        x2, y2 = sy.apply_point(10.0, 0.0)
        self.assertAlmostEqual(x2, 10.0, places=6)
        self.assertAlmostEqual(y2, 10.0, places=6)

    def test_affine_matrix_and_chained_parse_transform(self) -> None:
        m = parse_transform("translate(100, 50) scale(2, 1) rotate(90)")
        x, y = m.apply_point(10.0, 0.0)
        # rotate(90) -> (0, 10), scale(2,1) -> (0, 10), translate(100, 50) -> (100, 60)
        self.assertAlmostEqual(x, 100.0, places=6)
        self.assertAlmostEqual(y, 60.0, places=6)

        m2 = parse_transform("matrix(1 0 0 1 15 -20)")
        self.assertEqual(m2.apply_point(5.0, 30.0), (20.0, 10.0))

    def test_parse_transform_negative_packed_and_scientific_notation(self) -> None:
        m = parse_transform("translate(1.5e2-2.5e1)")
        x, y = m.apply_point(0.0, 0.0)
        self.assertAlmostEqual(x, 150.0, places=6)
        self.assertAlmostEqual(y, -25.0, places=6)

    def test_parse_viewbox_with_and_without_attribute_and_units(self) -> None:
        r1 = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 920 560"/>')
        vb1 = parse_viewbox(r1)
        self.assertTrue(vb1["has_viewbox"])
        self.assertEqual(vb1["width"], 920.0)
        self.assertEqual(vb1["height"], 560.0)

        r2 = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg" width="10in" height="5in"/>')
        vb2 = parse_viewbox(r2)
        self.assertFalse(vb2["has_viewbox"])
        self.assertAlmostEqual(vb2["width"], 960.0, places=2)
        self.assertAlmostEqual(parse_svg_length("12pt"), 16.0, places=2)

    def test_text_anchor_start_middle_end_boxes(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<text id="s" x="100" y="40" font-size="10" text-anchor="start">Station</text>'
            '<text id="m" x="100" y="80" font-size="10" text-anchor="middle">Station</text>'
            '<text id="e" x="100" y="120" font-size="10" text-anchor="end">Station</text>'
            "</svg>"
        )
        boxes = {b["element_id"]: b["world_aabb"] for b in extract_world_text_boxes(svg)}
        self.assertAlmostEqual(boxes["s"][0], 100.0, places=1)
        self.assertLess(boxes["m"][0], 100.0)
        self.assertGreater(boxes["m"][2], 100.0)
        self.assertAlmostEqual(boxes["e"][2], 100.0, places=1)

    def test_multiline_tspan_dy_bounding_box(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<text id="ml" x="40" y="40" font-size="12">'
            '<tspan x="40" dy="0">Line One</tspan>'
            '<tspan x="40" dy="16">Line Two</tspan>'
            "</text>"
            "</svg>"
        )
        boxes = extract_world_text_boxes(svg)
        self.assertEqual(len(boxes), 1)
        aabb = boxes[0]["world_aabb"]
        self.assertGreater(aabb[3] - aabb[1], 22.0)

    def test_nested_g_transform_hidden_collision_detected(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<g transform="translate(200, 100)">'
            '<g transform="translate(50, 50)">'
            '<text id="a" x="0" y="0" font-size="12">Kuroshio Core</text>'
            "</g></g>"
            '<text id="b" x="255" y="150" font-size="12">Salinity Front</text>'
            "</svg>"
        )
        aud = audit_label_collisions(svg)
        self.assertEqual(aud["collision_count"], 1)
        self.assertEqual({aud["collisions"][0]["id_a"], aud["collisions"][0]["id_b"]}, {"a", "b"})

    def test_rotated_vertical_label_no_false_positive_collision(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400">'
            '<text id="ytitle" x="20" y="200" text-anchor="middle" transform="rotate(-90 20 200)" font-size="12">Depth (meters)</text>'
            '<text id="tick1" x="70" y="160" text-anchor="end" font-size="10">1000 m</text>'
            '<text id="tick2" x="70" y="240" text-anchor="end" font-size="10">3000 m</text>'
            "</svg>"
        )
        aud = audit_label_collisions(svg)
        self.assertEqual(aud["collision_count"], 0)

    def test_hidden_display_none_and_defs_text_ignored(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<defs><symbol id="sym"><text x="10" y="10">Hidden Sym</text></symbol></defs>'
            '<text x="10" y="10" display="none">Invisible</text>'
            '<text x="10" y="10" visibility="hidden">Also Invisible</text>'
            '<text x="10" y="10">Only Visible</text>'
            "</svg>"
        )
        aud = audit_label_collisions(svg)
        self.assertEqual(aud["label_count"], 1)
        self.assertEqual(aud["collision_count"], 0)

    def test_classify_series_vs_icon_by_dir_name_and_geometry(self) -> None:
        icon_root = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<circle cx="16" cy="16" r="10"/></svg>'
        )
        series_root = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
            '<rect width="800" height="500"/>'
            '<text x="20" y="20">Transect A</text><text x="20" y="480">Depth</text></svg>'
        )
        c_icon = classify_svg_asset(Path("icons/rov_icon.svg"), icon_root)
        c_series = classify_svg_asset(Path("series/kuroshio_transect.svg"), series_root)
        self.assertEqual(c_icon["kind"], "icon")
        self.assertEqual(c_series["kind"], "series")

    def test_sat_polygon_overlap_disjoint_and_intersecting(self) -> None:
        q1 = [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)]
        q2 = [(15.0, 5.0), (35.0, 5.0), (35.0, 15.0), (15.0, 15.0)]
        q3 = [(40.0, 0.0), (60.0, 0.0), (60.0, 10.0), (40.0, 10.0)]
        ov12, pen12 = polygons_overlap_sat(q1, q2)
        ov13, _ = polygons_overlap_sat(q1, q3)
        self.assertTrue(ov12)
        self.assertGreater(pen12, 3.0)
        self.assertFalse(ov13)


if __name__ == "__main__":
    unittest.main()
