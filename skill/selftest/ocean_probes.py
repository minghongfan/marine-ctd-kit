import sys; sys.dont_write_bytecode = True
"""Six offline synthetic adversarial fault-injection probes for bathymetry-deck-fit."""

import csv
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import atomic_write_json, cleanup_temp_dir, finalize_contract, make_temp_dir
from core.slide_migrate import (
    MigrationError,
    build_fitted_deck,
    create_marine_template_pptx,
    create_synthetic_png,
)
from core.template_probe import NS
from tools.audit_deck_ooxml import audit_deck


def _rewrite_zip_part(
    src_pptx: Path,
    dest_pptx: Path,
    part_name: str,
    mutator: Callable[[bytes], bytes],
) -> None:
    """Copy PPTX zip while applying an adversarial mutation to a single OOXML part."""
    with zipfile.ZipFile(str(src_pptx), "r") as zin:
        with zipfile.ZipFile(str(dest_pptx), "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                raw = zin.read(info.filename)
                if info.filename == part_name:
                    raw = mutator(raw)
                zout.writestr(info.filename, raw)


def _check_names(audit_res: Dict[str, object]) -> List[str]:
    violations = audit_res.get("violations", [])
    return [str(v.get("check")) for v in violations] if isinstance(violations, list) else []


def probe_1_template_sha256_tamper(tmp: Path) -> None:
    """Probe 1: Verbatim master/layout/theme preservation + SHA-256 tamper detection."""
    tmpl = create_marine_template_pptx(tmp / "p1_template.pptx")
    out = tmp / "p1_clean.pptx"
    spec = {
        "case_id": "PROBE-01",
        "footer": {"enabled": False},
        "slides": [
            {
                "role": "cover",
                "layout_index": 0,
                "title": "Hadal Bathymetry Observatory",
                "subtitle": "Template Integrity Probe",
            }
        ],
    }
    build_fitted_deck(tmpl, spec, out)
    clean_audit = audit_deck(tmpl, out, spec=spec)
    assert clean_audit["passed"] is True, "Clean deck failed audit: %s" % clean_audit

    tampered = tmp / "p1_tampered.pptx"
    _rewrite_zip_part(
        out,
        tampered,
        "ppt/theme/theme1.xml",
        lambda b: b + b"<!-- adversarial_theme_drift -->",
    )
    bad_audit = audit_deck(tmpl, tampered, spec=spec)
    assert bad_audit["passed"] is False
    assert "master_layout_theme_sha256" in _check_names(bad_audit)


def probe_2_empty_title1_and_missing_xfrm(tmp: Path) -> None:
    """Probe 2: Unused empty Title 1 removal + missing placeholder <a:xfrm> detection."""
    tmpl = create_marine_template_pptx(tmp / "p2_template.pptx")
    out = tmp / "p2_clean.pptx"
    spec = {
        "case_id": "PROBE-02",
        "footer": {"enabled": False},
        "slides": [
            {
                "role": "cover",
                "layout_index": 0,
                "title": "Kermadec Trench Hydrography",
                "subtitle": "Placeholder Hygiene Check",
            },
            {
                "role": "content",
                "layout_index": 1,
                "title": "",
                "bullets": ["Untitled visual summary slide proving empty Title 1 is deleted"],
            },
        ],
    }
    build_res = build_fitted_deck(tmpl, spec, out)
    assert "Title 1" in build_res["slides"][1]["removed_unused_placeholders"]
    assert audit_deck(tmpl, out, spec=spec)["passed"] is True

    # Inject an empty Title 1 into slide2.xml AND strip <a:xfrm> from slide1.xml Title 1
    step1 = tmp / "p2_step1.pptx"

    def _inject_empty_title1(raw: bytes) -> bytes:
        text = raw.decode("utf-8")
        empty_sp = (
            '<p:sp xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<p:nvSpPr><p:cNvPr id="991" name="Title 1"/>'
            '<p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
            '<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody>'
            "</p:sp>"
        )
        return text.replace("</p:spTree>", empty_sp + "</p:spTree>").encode("utf-8")

    _rewrite_zip_part(out, step1, "ppt/slides/slide2.xml", _inject_empty_title1)

    step2 = tmp / "p2_tampered.pptx"

    def _strip_first_xfrm(raw: bytes) -> bytes:
        ET.register_namespace("p", NS["p"])
        ET.register_namespace("a", NS["a"])
        ET.register_namespace("r", NS["r"])
        root = ET.fromstring(raw)
        sp_tree = root.find("p:cSld/p:spTree", NS)
        assert sp_tree is not None
        for sp in sp_tree.findall("p:sp", NS):
            sp_pr = sp.find("p:spPr", NS)
            if sp_pr is not None:
                xfrm = sp_pr.find("a:xfrm", NS)
                if xfrm is not None:
                    sp_pr.remove(xfrm)
                    break
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    _rewrite_zip_part(step1, step2, "ppt/slides/slide1.xml", _strip_first_xfrm)
    bad_audit = audit_deck(tmpl, step2, spec=spec)
    failed = _check_names(bad_audit)
    assert bad_audit["passed"] is False
    assert "unused_empty_placeholders" in failed
    assert "placeholder_xfrm" in failed


def probe_3_autofit_and_title_shrink(tmp: Path) -> None:
    """Probe 3: Short title preserves template font; overflowing title shrinks 14-28 pt; autofit banned."""
    tmpl = create_marine_template_pptx(tmp / "p3_template.pptx")
    out = tmp / "p3_clean.pptx"
    spec = {
        "case_id": "PROBE-03",
        "footer": {"enabled": False},
        "slides": [
            {
                "role": "cover",
                "layout_index": 0,
                "title": "Abyssal Salinity",
                "subtitle": "Short Title Inheritance Probe",
            },
            {
                "role": "content",
                "layout_index": 1,
                "title": (
                    "Comprehensive Interannual CTD Hydrography, Dissolved Oxygen "
                    "Depletion Trends, and Deep-Sea Multibeam Bathymetric Structural "
                    "Analysis Across the Western Pacific Hadal Trench System"
                ),
                "bullets": ["Overflowing title must shrink into 14-28 pt with MSO_ANCHOR.MIDDLE"],
            },
        ],
    }
    build_res = build_fitted_deck(tmpl, spec, out)
    assert build_res["slides"][0]["title_fit"]["should_shrink"] is False
    long_fit = build_res["slides"][1]["title_fit"]
    assert long_fit["should_shrink"] is True
    assert 14.0 <= long_fit["chosen_font_pt"] <= 28.0
    assert audit_deck(tmpl, out, spec=spec)["passed"] is True

    # Tamper slide1.xml: inject <a:normAutofit/> AND shrink short title to 12 pt with top anchor
    tampered = tmp / "p3_tampered.pptx"

    def _inject_autofit_and_bad_shrink(raw: bytes) -> bytes:
        ET.register_namespace("p", NS["p"])
        ET.register_namespace("a", NS["a"])
        ET.register_namespace("r", NS["r"])
        root = ET.fromstring(raw)
        for sp in root.findall(".//p:sp", NS):
            ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is not None and ph.attrib.get("type", "").lower() in ("title", "ctrtitle"):
                body_pr = sp.find("p:txBody/a:bodyPr", NS)
                if body_pr is not None:
                    body_pr.attrib["anchor"] = "t"
                    ET.SubElement(body_pr, "{%s}normAutofit" % NS["a"])
                for rpr in sp.findall("p:txBody/a:p/a:r/a:rPr", NS):
                    rpr.attrib["sz"] = "1200"
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    _rewrite_zip_part(out, tampered, "ppt/slides/slide1.xml", _inject_autofit_and_bad_shrink)
    bad_audit = audit_deck(tmpl, tampered, spec=spec)
    failed = _check_names(bad_audit)
    assert bad_audit["passed"] is False
    assert "autofit_ban" in failed
    assert "title_wrap_and_shrink" in failed


def probe_4_wcag_and_aspect_distortion(tmp: Path) -> None:
    """Probe 4: Dark-on-dark WCAG remediation + image aspect distortion <= 5% guard."""
    tmpl = create_marine_template_pptx(tmp / "p4_template.pptx")
    img = create_synthetic_png(tmp / "p4_swath.png", width=800, height=400)
    out = tmp / "p4_clean.pptx"
    spec = {
        "case_id": "PROBE-04",
        "footer": {"enabled": False},
        "slides": [
            {
                "role": "cover",
                "layout_index": 0,
                "title": "Benthic Thermal Plume Survey",
                "subtitle": "Light and Dark Contrast Probe",
            },
            {
                "role": "content",
                "layout_index": 2,
                "title": "Dark Abyssal Sensor Readout",
                "text_color": "#0A1B2E",
                "bullets": ["Low-contrast dark-on-dark input color auto-adjusted to WCAG AA+"],
            },
            {
                "role": "figure",
                "layout_index": 8,
                "title": "Multibeam Bathymetry Swath",
                "image": {
                    "path": str(img),
                    "width_in": 4.0,
                    "height_in": 6.0,
                    "caption": "Distorted requested box auto-refitted to natural 2:1 aspect",
                },
            },
        ],
    }
    build_res = build_fitted_deck(tmpl, spec, out)
    assert len(build_res["slides"][1]["wcag_adjustments"]) >= 1
    assert build_res["slides"][2]["images"][0]["auto_refitted"] is True
    assert build_res["slides"][2]["images"][0]["aspect_distortion"] <= 0.05
    assert audit_deck(tmpl, out, spec=spec)["passed"] is True

    # Tamper slide2 (dark-on-dark color) and slide3 (2x stretched image width)
    step1 = tmp / "p4_step1.pptx"

    def _break_dark_contrast(raw: bytes) -> bytes:
        ET.register_namespace("p", NS["p"])
        ET.register_namespace("a", NS["a"])
        ET.register_namespace("r", NS["r"])
        root = ET.fromstring(raw)
        for srgb in root.findall(".//a:rPr/a:solidFill/a:srgbClr", NS):
            srgb.attrib["val"] = "102540"
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    _rewrite_zip_part(out, step1, "ppt/slides/slide2.xml", _break_dark_contrast)

    step2 = tmp / "p4_tampered.pptx"

    def _distort_pic_aspect(raw: bytes) -> bytes:
        ET.register_namespace("p", NS["p"])
        ET.register_namespace("a", NS["a"])
        ET.register_namespace("r", NS["r"])
        root = ET.fromstring(raw)
        for pic in root.findall(".//p:pic", NS):
            ext = pic.find("p:spPr/a:xfrm/a:ext", NS)
            if ext is not None:
                ext.attrib["cx"] = str(int(int(ext.attrib["cx"]) * 2))
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    _rewrite_zip_part(step1, step2, "ppt/slides/slide3.xml", _distort_pic_aspect)
    bad_audit = audit_deck(tmpl, step2, spec=spec)
    failed = _check_names(bad_audit)
    assert bad_audit["passed"] is False
    assert "wcag_contrast" in failed
    assert "image_aspect_ratio" in failed


def probe_5_cover_case_id_leak_and_footer_policy(tmp: Path) -> None:
    """Probe 5: Cover case_id sanitization + unrequested footer placeholder rejection."""
    tmpl = create_marine_template_pptx(tmp / "p5_template.pptx")
    out = tmp / "p5_clean.pptx"
    cid = "MARIANA-CTD-2026-09"
    spec = {
        "case_id": cid,
        "footer": {"enabled": False, "text": "Should Not Appear"},
        "slides": [
            {
                "role": "cover",
                "layout_index": 0,
                "title": "Trench Expedition Brief - %s" % cid,
                "subtitle": "case_id: %s | Western Pacific" % cid,
            },
            {
                "role": "content",
                "layout_index": 1,
                "title": "Water-Column Oxygen Minimum Zone",
                "bullets": ["No footer placeholders emitted unless explicitly requested"],
            },
        ],
    }
    build_fitted_deck(tmpl, spec, out)
    assert audit_deck(tmpl, out, spec=spec, case_id=cid, footer_requested=False)["passed"] is True

    # Tamper slide1 to leak case_id AND slide2 to add an unrequested footer placeholder
    step1 = tmp / "p5_step1.pptx"

    def _leak_case_id(raw: bytes) -> bytes:
        text = raw.decode("utf-8")
        return text.replace(
            "Trench Expedition Brief", "Trench Expedition Brief " + cid, 1
        ).encode("utf-8")

    _rewrite_zip_part(out, step1, "ppt/slides/slide1.xml", _leak_case_id)

    step2 = tmp / "p5_tampered.pptx"

    def _inject_unrequested_footer(raw: bytes) -> bytes:
        text = raw.decode("utf-8")
        ftr_sp = (
            '<p:sp xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<p:nvSpPr><p:cNvPr id="992" name="Footer Placeholder 4"/>'
            '<p:cNvSpPr/><p:nvPr><p:ph type="ftr" idx="11"/></p:nvPr></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="640080" y="6263640"/><a:ext cx="7772400" cy="365760"/></a:xfrm></p:spPr>'
            '<p:txBody><a:bodyPr wrap="square"><a:noAutofit/></a:bodyPr><a:lstStyle/>'
            '<a:p><a:r><a:rPr lang="en-US" sz="1000"><a:solidFill><a:srgbClr val="0A1F33"/></a:solidFill></a:rPr>'
            "<a:t>Unrequested Footer</a:t></a:r></a:p></p:txBody></p:sp>"
        )
        return text.replace("</p:spTree>", ftr_sp + "</p:spTree>").encode("utf-8")

    _rewrite_zip_part(step1, step2, "ppt/slides/slide2.xml", _inject_unrequested_footer)
    bad_audit = audit_deck(tmpl, step2, spec=spec, case_id=cid, footer_requested=False)
    failed = _check_names(bad_audit)
    assert bad_audit["passed"] is False
    assert "cover_case_id_leak" in failed
    assert "footer_policy" in failed


def probe_6_row_binding_and_harbor_contract(tmp: Path) -> None:
    """Probe 6: 1-to-1 row binding refusal + strict Harbor output_contract convergence."""
    tmpl = create_marine_template_pptx(tmp / "p6_template.pptx")
    csv_path = tmp / "p6_ctd.csv"
    with open(str(csv_path), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Cast", "Depth_m", "Temp_C"])
        w.writerow(["C01", "2000", "2.15"])
        w.writerow(["C02", "5000", "1.49"])
        w.writerow(["C03", "9000", "2.08"])

    # Builder must refuse a dropped row against source CSV
    bad_spec = {
        "case_id": "PROBE-06",
        "footer": {"enabled": False},
        "slides": [
            {
                "role": "table",
                "layout_index": 1,
                "title": "Truncated CTD Table",
                "table": {
                    "source_csv": str(csv_path),
                    "rows": [["C01", "2000", "2.15"], ["C02", "5000", "1.49"]],
                },
            }
        ],
    }
    raised_binding_err = False
    try:
        build_fitted_deck(tmpl, bad_spec, tmp / "p6_should_fail.pptx")
    except MigrationError:
        raised_binding_err = True
    assert raised_binding_err is True

    # Build clean 1-to-1 table, then tamper XML to drop 1 table row -> auditor catches it
    good_spec = {
        "case_id": "PROBE-06",
        "footer": {"enabled": False},
        "slides": [
            {
                "role": "cover",
                "layout_index": 0,
                "title": "Deep Cast Binding Verification",
                "subtitle": "Strict Source Binding",
            },
            {
                "role": "table",
                "layout_index": 1,
                "title": "CTD Hydrography Casts",
                "table": {"source_csv": str(csv_path)},
            },
        ],
    }
    clean_out = tmp / "wrong_name.pptx"
    build_fitted_deck(tmpl, good_spec, clean_out)
    assert audit_deck(tmpl, clean_out, spec=good_spec)["passed"] is True

    tampered = tmp / "p6_dropped_row.pptx"

    def _drop_last_table_row(raw: bytes) -> bytes:
        ET.register_namespace("p", NS["p"])
        ET.register_namespace("a", NS["a"])
        ET.register_namespace("r", NS["r"])
        root = ET.fromstring(raw)
        tbl = root.find(".//a:tbl", NS)
        assert tbl is not None
        trs = tbl.findall("a:tr", NS)
        tbl.remove(trs[-1])
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    _rewrite_zip_part(clean_out, tampered, "ppt/slides/slide2.xml", _drop_last_table_row)
    bad_audit = audit_deck(tmpl, tampered, spec=good_spec)
    assert bad_audit["passed"] is False
    assert "row_binding" in _check_names(bad_audit)

    # Harbor strict output_contract + case_id mismatch check
    vals_unmapped = tmp / "p6_vals_unmapped.json"
    atomic_write_json(
        vals_unmapped,
        {
            "case_id": "PROBE-06",
            "status": "completed",
            "output_pptx": str(clean_out),
            "audit_passed": True,
        },
    )
    strict_contract = {"mode": "strict", "allowed_files": ["final_ocean_deck.pptx"]}
    fin_unmapped = finalize_contract(
        finalize_values_path=vals_unmapped,
        work_dir=tmp / "p6_work",
        case_data={"case_id": "PROBE-06"},
        output_contract=strict_contract,
    )
    assert fin_unmapped["converged"] is False
    assert fin_unmapped["output_contract_check"]["needs_agent_mapping"] is True
    assert fin_unmapped["output_contract_check"]["contract_valid"] is False

    vals_bad_cid = tmp / "p6_vals_bad_cid.json"
    atomic_write_json(
        vals_bad_cid,
        {
            "case_id": "WRONG-CASE-99",
            "status": "completed",
            "output_pptx": str(clean_out),
            "audit_passed": True,
        },
    )
    fin_bad_cid = finalize_contract(
        finalize_values_path=vals_bad_cid,
        work_dir=tmp / "p6_work2",
        case_data={"case_id": "PROBE-06"},
        output_contract={"mode": "open"},
    )
    assert fin_bad_cid["converged"] is False
    assert fin_bad_cid["status"] == "rejected"


PROBES: List[Tuple[str, Callable[[Path], None]]] = [
    ("template_sha256_tamper", probe_1_template_sha256_tamper),
    ("empty_title1_and_missing_xfrm", probe_2_empty_title1_and_missing_xfrm),
    ("autofit_and_title_shrink", probe_3_autofit_and_title_shrink),
    ("wcag_and_aspect_distortion", probe_4_wcag_and_aspect_distortion),
    ("cover_case_id_leak_and_footer_policy", probe_5_cover_case_id_leak_and_footer_policy),
    ("row_binding_and_harbor_contract", probe_6_row_binding_and_harbor_contract),
]


def main() -> int:
    passed = 0
    total = len(PROBES)
    tmp = make_temp_dir("ocean_probes_")
    try:
        for idx, (name, fn) in enumerate(PROBES, start=1):
            sub = tmp / ("probe_%d_%s" % (idx, name))
            sub.mkdir(parents=True, exist_ok=True)
            fn(sub)
            passed += 1
            print("[PASS] %d/%d %s" % (idx, total, name))
    finally:
        cleanup_temp_dir(tmp)
    print("OCEAN PROBES: %d/%d passed" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
