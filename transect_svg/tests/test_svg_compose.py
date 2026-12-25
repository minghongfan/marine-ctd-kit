import sys; sys.dont_write_bytecode = True
"""Unit tests for core.svg_compose."""

import json
import secrets
import shutil
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.svg_compose import (
    LockIntegrityError,
    audit_backfill_assets,
    build_image_model_requests,
    build_symbol_from_icon_svg,
    compose_transect_svg,
    export_lock_artifacts,
    inject_symbols_and_bind_uses,
    inspect_raster_dimensions,
    load_and_verify_style_lock,
    load_and_verify_symbol_registry,
    load_terms_table,
    replace_terms_cross_tspan,
    serialize_svg,
    verify_required_counts,
)
from core.svg_paint import DEFAULT_MARINE_PALETTE, local_tag


def _tmp_dir(prefix: str) -> Path:
    d = Path(tempfile.gettempdir()).resolve() / (prefix + secrets.token_hex(6))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _png_bytes(w: int, h: int) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    row = b"\x00" + b"\x0b\x4f\x6c" * w
    idat = zlib.compress(row * h, level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _bmp_bytes(w: int, h: int) -> bytes:
    return b"BM" + struct.pack("<IHHIIii", 54, 0, 0, 54, 40, w, h) + b"\x00" * 28


class TestSvgCompose(unittest.TestCase):
    def test_load_terms_csv_flexible_headers_and_json(self) -> None:
        tmp = _tmp_dir("test_terms_")
        try:
            csv_p = tmp / "terms.csv"
            csv_p.write_text("original,canonical\nCTD,CTD-SBE911\nOMZ,Oxygen Minimum Zone\n", encoding="utf-8")
            self.assertEqual(load_terms_table(csv_p)["CTD"], "CTD-SBE911")

            json_p = tmp / "terms.json"
            json_p.write_text(json.dumps({"ROV": "Remotely Operated Vehicle"}), encoding="utf-8")
            self.assertEqual(load_terms_table(json_p)["ROV"], "Remotely Operated Vehicle")
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_cross_tspan_single_pass_no_prefix_corruption(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<text id="t"><tspan>CTD</tspan><tspan>-O2</tspan> profile</text>'
            "</svg>"
        )
        terms = {"CTD": "CTD-SBE911", "CTD-O2": "Dissolved-O2-CTD"}
        rep = replace_terms_cross_tspan(svg, terms)
        self.assertEqual(rep["replacements_applied"], 1)
        full = "".join(list(svg)[0].itertext())
        self.assertEqual(full, "Dissolved-O2-CTD profile")

    def test_cross_tspan_multi_match_and_tail_preservation(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<text id="t">Station <tspan>Kuro</tspan><tspan>shio</tspan> (CTD) tail</text>'
            "</svg>"
        )
        terms = {"Kuroshio": "Kuroshio Extension", "CTD": "CTD-SBE911"}
        rep = replace_terms_cross_tspan(svg, terms)
        self.assertEqual(rep["replacements_applied"], 2)
        self.assertEqual("".join(list(svg)[0].itertext()), "Station Kuroshio Extension (CTD-SBE911) tail")

    def test_terms_word_boundary_preserves_co2_when_replacing_o2(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<text>CO2 vs O2 and CTD-O2</text>'
            "</svg>"
        )
        terms = {"O2": "Oxygen", "CTD": "CTD-SBE911"}
        replace_terms_cross_tspan(svg, terms)
        out = "".join(list(svg)[0].itertext())
        self.assertIn("CO2", out)
        self.assertIn("vs Oxygen", out)
        self.assertIn("CTD-O2", out)

    def test_build_symbol_from_icon_svg_strips_style_and_locks_palette(self) -> None:
        tmp = _tmp_dir("test_sym_")
        try:
            ic = tmp / "rov_icon.svg"
            ic.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
                "<style>.b { fill: crimson; stroke: crimson; stroke-width: 2; }</style>"
                '<rect class="b" x="4" y="8" width="24" height="16"/>'
                "</svg>",
                encoding="utf-8",
            )
            sym = build_symbol_from_icon_svg(ic, DEFAULT_MARINE_PALETTE)
            self.assertEqual(sym["symbol_id"], "icon-rov")
            self.assertNotIn("<style", sym["inner_xml"])
            self.assertIn(DEFAULT_MARINE_PALETTE["highlight"], sym["inner_xml"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_inject_symbols_label_ancestor_binding_inherits_transform(self) -> None:
        tmp = _tmp_dir("test_bind_")
        try:
            ic = tmp / "ctd_rosette_icon.svg"
            ic.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8" fill="teal"/></svg>', encoding="utf-8")
            syms = {"icon-ctd-rosette": build_symbol_from_icon_svg(ic, DEFAULT_MARINE_PALETTE)}
            fig = ET.fromstring(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 300">'
                '<g id="stn-a" transform="translate(120, 80)"><text x="10" y="10">CTD Station A</text></g>'
                "</svg>"
            )
            rep = inject_symbols_and_bind_uses(fig, syms, [{"symbol_id": "icon-ctd-rosette", "match_label": "CTD", "size": 18}])
            self.assertEqual(len(rep["uses_bound"]), 1)
            stn_a = [e for e in fig.iter() if e.attrib.get("id") == "stn-a"][0]
            uses = [c for c in list(stn_a) if local_tag(c.tag) == "use"]
            self.assertEqual(len(uses), 1)
            self.assertEqual(uses[0].attrib["href"], "#icon-ctd-rosette")
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_inject_symbols_data_icon_slot_and_group_id_binding(self) -> None:
        tmp = _tmp_dir("test_slot_")
        try:
            ic = tmp / "rov_icon.svg"
            ic.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="20" height="12" fill="orange"/></svg>', encoding="utf-8")
            syms = {"icon-rov": build_symbol_from_icon_svg(ic, DEFAULT_MARINE_PALETTE)}
            fig = ET.fromstring(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">'
                '<g id="slot1" data-icon-slot="icon-rov" data-icon-x="15" data-icon-y="20"/>'
                '<g id="target-g"/>'
                "</svg>"
            )
            rep = inject_symbols_and_bind_uses(fig, syms, [{"symbol_id": "icon-rov", "target_group_id": "target-g", "x": 5, "y": 5}])
            self.assertEqual(len(rep["uses_bound"]), 2)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_inject_symbols_idempotent_rerun_no_duplicate_uses(self) -> None:
        tmp = _tmp_dir("test_idem_")
        try:
            ic = tmp / "buoy_icon.svg"
            ic.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="6" fill="red"/></svg>', encoding="utf-8")
            syms = {"icon-buoy": build_symbol_from_icon_svg(ic, DEFAULT_MARINE_PALETTE)}
            fig = ET.fromstring(
                '<svg xmlns="http://www.w3.org/2000/svg">'
                '<g id="g1"><text x="10" y="10">Moored Buoy 1</text></g>'
                "</svg>"
            )
            bindings = [{"symbol_id": "icon-buoy", "match_label": "Buoy"}]
            inject_symbols_and_bind_uses(fig, syms, bindings)
            s1 = serialize_svg(fig)
            inject_symbols_and_bind_uses(fig, syms, bindings)
            s2 = serialize_svg(fig)
            self.assertEqual(s1, s2)
            cnt = verify_required_counts(fig, {"icon-buoy": 1})
            self.assertTrue(cnt["ok"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_verify_required_counts_pass_mismatch_and_dangling_use(self) -> None:
        svg = ET.fromstring(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<defs><symbol id="icon-rov" viewBox="0 0 24 24"/></defs>'
            '<use href="#icon-rov"/><use href="#icon-ghost"/>'
            "</svg>"
        )
        c1 = verify_required_counts(svg, {"icon-rov": 1})
        self.assertFalse(c1["ok"])
        self.assertIn("icon-ghost", c1["dangling_uses"])
        c2 = verify_required_counts(svg, {"icon-rov": 2})
        self.assertEqual(c2["mismatches"][0]["expected"], 2)

    def test_compose_transect_svg_deterministic_and_clean(self) -> None:
        spec = {"title": "Kuroshio CTD Section", "max_depth_m": 5000}
        r1, m1 = compose_transect_svg(spec, DEFAULT_MARINE_PALETTE)
        r2, _ = compose_transect_svg(spec, DEFAULT_MARINE_PALETTE)
        self.assertEqual(serialize_svg(r1), serialize_svg(r2))
        self.assertTrue(m1["paint_audit"]["clean"])

    def test_compose_transect_zero_label_collisions_and_zero_fill_stroke(self) -> None:
        root, meta = compose_transect_svg({}, DEFAULT_MARINE_PALETTE)
        self.assertEqual(meta["label_collision_audit"]["collision_count"], 0)
        self.assertEqual(len(meta["paint_audit"]["fill_stroke_collisions"]), 0)
        xml_txt = serialize_svg(root)
        self.assertNotIn("<style", xml_txt)
        self.assertIn("<symbol", xml_txt)
        self.assertIn("<use", xml_txt)

    def test_path_c_image_model_requests_schema_and_palette(self) -> None:
        spec = {
            "illustrated_slots": [
                {"slot_id": "vent_inset", "title": "Hydrothermal Vent", "width": 800, "height": 600}
            ]
        }
        doc = build_image_model_requests(spec, DEFAULT_MARINE_PALETTE)
        self.assertEqual(doc["request_count"], 1)
        req = doc["requests"][0]
        self.assertEqual(req["expected_filename"], "vent_inset.png")
        self.assertAlmostEqual(req["aspect_ratio"], 800 / 600.0, places=3)
        self.assertIn(DEFAULT_MARINE_PALETTE["primary_data"], req["prompt"])

    def test_path_c_backfill_audit_png_bmp_svg_and_missing_drift(self) -> None:
        tmp = _tmp_dir("test_backfill_")
        try:
            req_doc = build_image_model_requests(
                {
                    "illustrated_slots": [
                        {"slot_id": "s_png", "title": "Vent PNG", "width": 64, "height": 48, "expected_filename": "a.png"},
                        {"slot_id": "s_bmp", "title": "Vent BMP", "width": 64, "height": 48, "expected_filename": "b.bmp"},
                        {"slot_id": "s_svg", "title": "Vent SVG", "width": 64, "height": 48, "expected_filename": "c.svg"},
                    ]
                },
                DEFAULT_MARINE_PALETTE,
            )
            (tmp / "a.png").write_bytes(_png_bytes(64, 48))
            (tmp / "b.bmp").write_bytes(_bmp_bytes(64, 48))
            (tmp / "c.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 48"/>', encoding="utf-8")
            aud_ok = audit_backfill_assets(req_doc, tmp, DEFAULT_MARINE_PALETTE)
            self.assertTrue(aud_ok["ok"])
            self.assertEqual(aud_ok["audited_count"], 3)

            # Wrong aspect ratio PNG -> fails
            (tmp / "a.png").write_bytes(_png_bytes(120, 40))
            aud_bad = audit_backfill_assets(req_doc, tmp, DEFAULT_MARINE_PALETTE)
            self.assertFalse(aud_bad["ok"])
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_path_c_inspect_jpeg_and_webp_headers(self) -> None:
        tmp = _tmp_dir("test_hdr_")
        try:
            # Minimal JPEG SOF0 header: SOI + SOF0(len=11, prec=8, H=120, W=240)
            jpg = b"\xff\xd8\xff\xc0" + struct.pack(">HBHH", 11, 8, 120, 240) + b"\x00" * 10
            jp = tmp / "sample.jpg"
            jp.write_bytes(jpg)
            self.assertEqual(inspect_raster_dimensions(jp), (240, 120, "JPEG"))

            # Minimal WebP VP8X header: width-1 (319) and height-1 (199) in 24-bit LE
            webp = (
                b"RIFF"
                + struct.pack("<I", 22)
                + b"WEBPVP8X"
                + struct.pack("<I", 10)
                + b"\x00" * 4
                + (319).to_bytes(3, "little")
                + (199).to_bytes(3, "little")
            )
            wp = tmp / "sample.webp"
            wp.write_bytes(webp)
            self.assertEqual(inspect_raster_dimensions(wp), (320, 200, "WEBP"))
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_export_and_verify_immutable_locks_roundtrip(self) -> None:
        tmp = _tmp_dir("test_locks_")
        try:
            sl = tmp / "style_lock.json"
            sr = tmp / "symbol_registry.json"
            syms = {"icon-rov": {"symbol_id": "icon-rov", "viewBox": "0 0 32 32", "inner_xml": "<rect/>"}}
            meta = export_lock_artifacts(DEFAULT_MARINE_PALETTE, syms, sl, sr)
            ldoc = load_and_verify_style_lock(sl)
            rdoc = load_and_verify_symbol_registry(sr)
            self.assertEqual(ldoc["lock_sha256"], meta["style_lock_sha256"])
            self.assertEqual(rdoc["registry_sha256"], meta["symbol_registry_sha256"])
            self.assertEqual(ldoc["lock_mode"], "immutable")
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def test_tampered_style_lock_and_symbol_registry_rejected(self) -> None:
        tmp = _tmp_dir("test_tamper_")
        try:
            sl = tmp / "style_lock.json"
            sr = tmp / "symbol_registry.json"
            syms = {"icon-rov": {"symbol_id": "icon-rov", "viewBox": "0 0 32 32", "inner_xml": "<rect/>"}}
            export_lock_artifacts(DEFAULT_MARINE_PALETTE, syms, sl, sr)

            sl.write_text(sl.read_text(encoding="utf-8").replace("#0b4f6c", "#abcdef"), encoding="utf-8")
            with self.assertRaises(LockIntegrityError):
                load_and_verify_style_lock(sl)

            sr.write_text(sr.read_text(encoding="utf-8").replace("<rect/>", "<circle/>"), encoding="utf-8")
            with self.assertRaises(LockIntegrityError):
                load_and_verify_symbol_registry(sr)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
