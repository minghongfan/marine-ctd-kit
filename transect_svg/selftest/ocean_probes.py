import sys; sys.dont_write_bytecode = True
"""Offline synthetic adversarial fault-injection probes for transect-svg-sync.

Runs 6 adversarial probes in isolated temporary directories, cleans up all
temporary artifacts unconditionally, prints 'OCEAN PROBES: 6/6 passed', and
exits 0 on full pass.
"""

import io
import json
import secrets
import shutil
import tempfile
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Callable, List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.contract import ContractError, validate_safe_output_path
from core.svg_compose import (
    LockIntegrityError,
    build_symbol_from_icon_svg,
    export_lock_artifacts,
    file_sha256,
    load_and_verify_style_lock,
    serialize_svg,
    sync_svg_tree,
)
from core.svg_geometry import audit_label_collisions
from core.svg_paint import (
    DEFAULT_MARINE_PALETTE,
    W3C_NAMED_COLORS,
    audit_paint_hygiene,
    local_tag,
)
from tools.sync_transect import main as cli_main


def _make_temp_dir(prefix: str) -> Path:
    d = Path(tempfile.gettempdir()).resolve() / (prefix + secrets.token_hex(6))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _run_cli(argv: List[str]) -> Tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = cli_main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


def probe_1_css_var_hsl_alpha_and_fill_stroke_collision() -> None:
    """Adversarial CSS <style>, nested var(), hsla(), 148 W3C colors, multiplicative alpha, fill==stroke."""
    assert len(W3C_NAMED_COLORS) == 148, "Expected 148 W3C named colors"

    svg_xml = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400" width="600" height="400">
      <style>
        :root {
          --omz-col: hsla(16, 70%, 54%, 0.6);
          --pri-col: var(--missing-var, rgba(11, 79, 108, 0.5));
          --named-accent: rebeccapurple;
        }
        .bg-rect { fill: ghostwhite; }
        .omz-band { fill: var(--omz-col); fill-opacity: 0.5; stroke: darkslategray; stroke-width: 1.5; }
        .collide-box { fill: #0b4f6c; stroke: #0b4f6c; stroke-width: 2; }
        .named-dot { fill: var(--named-accent); stroke: lightseagreen; stroke-width: 1.5; }
      </style>
      <rect id="bg" class="bg-rect" x="0" y="0" width="600" height="400"/>
      <rect id="omz" class="omz-band" data-role="highlight" x="50" y="100" width="400" height="80"/>
      <rect id="collision-poly" class="collide-box" data-role="primary_data" x="80" y="210" width="120" height="50"/>
      <circle id="named-node" class="named-dot" cx="300" cy="240" r="14" style="fill: var(--pri-col); fill-opacity: 0.4;"/>
    </svg>"""
    root = ET.fromstring(svg_xml)
    res = sync_svg_tree(root, palette=DEFAULT_MARINE_PALETTE)
    serialized = serialize_svg(root)

    assert "<style" not in serialized, "<style> block was not stripped"
    assert "var(" not in serialized, "Unresolved CSS var() remained"
    assert "hsl" not in serialized.lower(), "Unresolved hsl()/hsla() remained"
    assert res["paint_audit"]["clean"] is True, "Paint hygiene audit failed"

    # Verify multiplicative alpha on omz (0.6 * 0.5 = 0.3) and named-node (0.5 * 0.4 = 0.2)
    by_id = {el.attrib.get("id"): el for el in root.iter() if el.attrib.get("id")}
    assert abs(float(by_id["omz"].attrib["fill-opacity"]) - 0.3) < 1e-4, "Multiplicative alpha mismatch on omz"
    assert abs(float(by_id["named-node"].attrib["fill-opacity"]) - 0.2) < 1e-4, "Multiplicative alpha mismatch on node"

    # Verify fill == stroke collision was detected and separated
    col_el = by_id["collision-poly"]
    assert col_el.attrib["fill"] != col_el.attrib["stroke"], "fill == stroke collision not separated"
    assert len(res["palette_mapping"]["fill_stroke_separations"]) >= 1, "Expected logged fill/stroke separation"


def probe_2_cross_tspan_prefix_safe_terms() -> None:
    """Adversarial split <tspan> terms with overlapping prefix rules in single pass."""
    svg_xml = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 240">
      <text id="t1" x="20" y="40" font-size="12" fill="#0f172a">
        <tspan font-weight="bold">CTD</tspan><tspan>-O2</tspan> cast across <tspan>Kuro</tspan><tspan>shio</tspan> core (CTD)
      </text>
      <text id="t2" x="20" y="80" font-size="12" fill="#0f172a">
        CO2 and O2 flux at <tspan>OM</tspan><tspan>Z</tspan> depth
      </text>
    </svg>"""
    terms = {
        "CTD": "CTD-SBE911",
        "CTD-O2": "Dissolved-O2-Profiler",
        "Kuro": "Kuroshio-Prefix-Trap",
        "Kuroshio": "Kuroshio Extension",
        "O2": "Dissolved Oxygen",
        "OMZ": "Oxygen Minimum Zone",
    }
    root = ET.fromstring(svg_xml)
    res = sync_svg_tree(root, palette=DEFAULT_MARINE_PALETTE, terms=terms)
    by_id = {el.attrib.get("id"): el for el in root.iter() if el.attrib.get("id")}
    t1_full = " ".join("".join(by_id["t1"].itertext()).split())
    t2_full = " ".join("".join(by_id["t2"].itertext()).split())

    assert "Dissolved-O2-Profiler" in t1_full, "Split <tspan> CTD-O2 failed: " + t1_full
    assert "CTD-SBE911-O2" not in t1_full, "Prefix corruption occurred: " + t1_full
    assert "Kuroshio Extension" in t1_full, "Split <tspan> Kuroshio failed: " + t1_full
    assert "Prefix-Trap" not in t1_full, "Shorter prefix corrupted Kuroshio: " + t1_full
    assert "(CTD-SBE911)" in t1_full, "Standalone CTD replacement missed: " + t1_full
    assert "CO2" in t2_full, "Partial token CO2 was wrongly corrupted: " + t2_full
    assert "Dissolved Oxygen" in t2_full and "Oxygen Minimum Zone" in t2_full, "t2 mismatch: " + t2_full
    assert res["terminology"]["replacements_applied"] == 5


def probe_3_nested_g_transform_label_collision() -> None:
    """Adversarial nested <g transform> colliding world-space labels + non-colliding rotated label."""
    svg_xml = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">
      <g id="outer-panel" transform="translate(300, 200)">
        <g id="inner-shift" transform="translate(80, 60) scale(1.0, 1.0)">
          <text id="lbl-a" x="10" y="20" font-size="14" fill="#0f172a">Mariana Station M4</text>
        </g>
      </g>
      <text id="lbl-b" x="395" y="280" font-size="14" fill="#0f172a">OMZ Core 900 m</text>
      <g transform="translate(30, 250) rotate(-90)">
        <text id="lbl-rot" x="0" y="0" text-anchor="middle" font-size="12" fill="#0f172a">Depth (meters)</text>
      </g>
    </svg>"""
    root = ET.fromstring(svg_xml)
    audit = audit_label_collisions(root)
    assert audit["label_count"] == 3
    assert audit["collision_count"] == 1, "Expected exactly 1 world-space transform collision, got {}".format(
        audit["collision_count"]
    )
    pair = {audit["collisions"][0]["id_a"], audit["collisions"][0]["id_b"]}
    assert pair == {"lbl-a", "lbl-b"}, "Wrong colliding pair: {}".format(pair)
    assert len(audit["collisions"][0]["ancestor_transforms_a"]) == 2, "Nested ancestor transform chain missing"


def probe_4_icon_label_ancestor_binding_and_required_counts() -> None:
    """Label-ancestor <use> injection inheriting ancestor transform + strict required_counts fault check."""
    tmp = _make_temp_dir("transect_probe4_")
    try:
        rov_svg = tmp / "rov_icon.svg"
        rov_svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect x="6" y="10" width="20" height="12" fill="crimson" stroke="black" stroke-width="1.5"/>'
            '</svg>\n',
            encoding="utf-8",
        )
        ctd_svg = tmp / "ctd_rosette_icon.svg"
        ctd_svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<circle cx="16" cy="16" r="10" fill="teal" stroke="navy" stroke-width="1.5"/>'
            '</svg>\n',
            encoding="utf-8",
        )
        symbols = {
            "icon-rov": build_symbol_from_icon_svg(rov_svg, DEFAULT_MARINE_PALETTE),
            "icon-ctd-rosette": build_symbol_from_icon_svg(ctd_svg, DEFAULT_MARINE_PALETTE),
        }
        figure_xml = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400">
          <g id="stn-m4-group" transform="translate(140, 120)">
            <text id="lbl-m4" x="0" y="0" font-size="12" fill="#0f172a">Station M4 ROV Dive</text>
          </g>
          <g id="stn-m7-group" transform="translate(360, 220)">
            <text id="lbl-m7" x="0" y="0" font-size="12" fill="#0f172a">Station M7 CTD Cast</text>
          </g>
        </svg>"""
        bindings = [
            {"symbol_id": "icon-rov", "match_label": "ROV", "size": 20},
            {"symbol_id": "icon-ctd-rosette", "match_label": "CTD", "size": 20},
        ]
        # Pass case
        root_ok = ET.fromstring(figure_xml)
        res_ok = sync_svg_tree(
            root_ok,
            palette=DEFAULT_MARINE_PALETTE,
            symbols_map=symbols,
            icon_bindings=bindings,
            required_counts={"icon-rov": 1, "icon-ctd-rosette": 1},
        )
        assert res_ok["required_counts_check"]["ok"] is True
        # Confirm <use href="#icon-rov"> was injected INSIDE <g id="stn-m4-group">
        m4_group = [el for el in root_ok.iter() if el.attrib.get("id") == "stn-m4-group"][0]
        m4_uses = [ch for ch in list(m4_group) if local_tag(ch.tag) == "use"]
        assert len(m4_uses) == 1 and m4_uses[0].attrib.get("href") == "#icon-rov"

        # Fault case: require 3 ROV icons when only 1 exists
        root_bad = ET.fromstring(figure_xml)
        res_bad = sync_svg_tree(
            root_bad,
            palette=DEFAULT_MARINE_PALETTE,
            symbols_map=symbols,
            icon_bindings=bindings,
            required_counts={"icon-rov": 3, "icon-ctd-rosette": 1},
        )
        assert res_bad["required_counts_check"]["ok"] is False
        assert res_bad["required_counts_check"]["mismatches"][0]["symbol_id"] == "icon-rov"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_5_spec_precedence_and_immutable_inherit_tamper() -> None:
    """Explicit --spec never overwritten by discovery + immutable lock tamper rejected."""
    tmp = _make_temp_dir("transect_probe5_")
    try:
        (tmp / "series").mkdir()
        (tmp / "icons").mkdir()
        (tmp / "inbox" / "environment").mkdir(parents=True)
        (tmp / "inbox" / "environment" / "resources.yaml").write_text(
            "environment:\n  cruise: KH-26-04\n  basin: Mariana\n", encoding="utf-8"
        )
        for name in ("transect_a.svg", "transect_b.svg"):
            (tmp / "series" / name).write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 320">'
                '<rect x="0" y="0" width="500" height="320" fill="#ffffff"/>'
                '<path d="M20 80 L460 180" fill="none" stroke="#0066cc" stroke-width="2"/>'
                '<text x="40" y="40" font-size="12" fill="#111111">Kuroshio CTD Cast</text>'
                '<text x="40" y="290" font-size="10" fill="#111111">Depth 4000 m</text>'
                '</svg>\n',
                encoding="utf-8",
            )
        (tmp / "icons" / "rov_icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect x="4" y="8" width="24" height="16" fill="#cc3300" stroke="#111111"/>'
            '</svg>\n',
            encoding="utf-8",
        )
        # Explicit spec selects ONLY transect_a.svg and overrides primary_data
        spec_path = tmp / "explicit_spec.json"
        spec_path.write_text(
            json.dumps(
                {
                    "case_id": "probe-precedence-05",
                    "series_svgs": ["series/transect_a.svg"],
                    "palette": {"primary_data": "#123456"},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        work_dir = tmp / "work"
        out_dir = tmp / "out"
        rc, stdout_txt, _ = _run_cli(
            [
                "sync",
                "--root",
                str(tmp),
                "--spec",
                str(spec_path),
                "--out-dir",
                str(out_dir),
                "--work-dir",
                str(work_dir),
                "--emit-locks",
            ]
        )
        assert rc == 0
        rep = json.loads(stdout_txt)
        assert rep["files_processed"] == 1, "Auto-discovery overwrote explicit series_svgs!"
        assert rep["precedence_trace"]["series_svgs"] == "explicit_spec"
        synced_text = (out_dir / "transect_a.svg").read_text(encoding="utf-8")
        assert "#123456" in synced_text, "Explicit palette override lost"

        # Immutable inherit run (must pass and leave lock files byte-identical)
        sl_path = work_dir / "style_lock.json"
        sr_path = work_dir / "symbol_registry.json"
        pre_sl_hash = file_sha256(sl_path)
        pre_sr_hash = file_sha256(sr_path)
        inh_out = tmp / "inh_out"
        rc2, out2, _ = _run_cli(
            [
                "inherit",
                "--root",
                str(tmp),
                "--style-lock",
                str(sl_path),
                "--symbol-registry",
                str(sr_path),
                "--out-dir",
                str(inh_out),
            ]
        )
        assert rc2 == 0
        rep2 = json.loads(out2)
        assert rep2["lock_files_immutable"] is True
        assert file_sha256(sl_path) == pre_sl_hash
        assert file_sha256(sr_path) == pre_sr_hash
        assert "#123456" in (inh_out / "transect_b.svg").read_text(encoding="utf-8")

        # Tamper 1 character in style_lock.json -> must fail with LOCK_INTEGRITY_ERROR
        tampered = sl_path.read_text(encoding="utf-8").replace("#123456", "#654321")
        sl_path.write_text(tampered, encoding="utf-8")
        try:
            load_and_verify_style_lock(sl_path)
            raise AssertionError("Tampered style_lock.json was not rejected!")
        except LockIntegrityError as exc:
            assert "LOCK_INTEGRITY_ERROR" in str(exc)

        rc3, _, err3 = _run_cli(
            [
                "inherit",
                "--root",
                str(tmp),
                "--style-lock",
                str(sl_path),
                "--symbol-registry",
                str(sr_path),
                "--out-dir",
                str(tmp / "inh_fail"),
            ]
        )
        assert rc3 != 0 and "LOCK_INTEGRITY_ERROR" in err3
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def probe_6_dual_output_contract_finalize_and_path_escape() -> None:
    """Strict allowlist needs_agent_mapping, finalize case_id/key refusal, path escape, atomic idempotent rerun."""
    tmp = _make_temp_dir("transect_probe6_")
    try:
        (tmp / "series").mkdir()
        (tmp / "series" / "raw_panel.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 300">'
            '<rect x="0" y="0" width="480" height="300" fill="#f7fafc"/>'
            '<text x="30" y="40" font-size="12" fill="#0f172a">Mariana Trench CTD</text>'
            '<text x="30" y="80" font-size="11" fill="#0f172a">Station M8</text>'
            '</svg>\n',
            encoding="utf-8",
        )
        out_dir = tmp / "out"
        work_dir = tmp / "work"

        # (a) Strict allowlist with unmapped filename -> needs_agent_mapping: True, contract_valid: False
        unmapped_spec = tmp / "spec_unmapped.json"
        unmapped_spec.write_text(
            json.dumps(
                {
                    "case_id": "mariana-contract-06",
                    "series_svgs": ["series/raw_panel.svg"],
                    "output_contract": {"mode": "strict_allowlist", "allowed_files": ["fig1_mariana.svg"]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rc, out_txt, _ = _run_cli(
            ["sync", "--root", str(tmp), "--spec", str(unmapped_spec), "--out-dir", str(out_dir), "--work-dir", str(work_dir)]
        )
        assert rc == 0
        rep = json.loads(out_txt)
        assert rep["contract_valid"] is False
        assert rep["output_contract_check"]["needs_agent_mapping"] is True

        # Clean unmapped file and rerun with explicit output_map
        (out_dir / "raw_panel.svg").unlink()
        mapped_spec = tmp / "spec_mapped.json"
        mapped_spec.write_text(
            json.dumps(
                {
                    "case_id": "mariana-contract-06",
                    "series_svgs": ["series/raw_panel.svg"],
                    "output_map": {"series/raw_panel.svg": "fig1_mariana.svg"},
                    "output_contract": {"mode": "strict_allowlist", "allowed_files": ["fig1_mariana.svg"]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rc_m1, out_m1, _ = _run_cli(
            ["sync", "--root", str(tmp), "--spec", str(mapped_spec), "--out-dir", str(out_dir), "--work-dir", str(work_dir)]
        )
        assert rc_m1 == 0
        rep_m1 = json.loads(out_m1)
        assert rep_m1["contract_valid"] is True
        hash1 = file_sha256(out_dir / "fig1_mariana.svg")

        # Idempotent rerun must yield byte-identical output
        rc_m2, _, _ = _run_cli(
            ["sync", "--root", str(tmp), "--spec", str(mapped_spec), "--out-dir", str(out_dir), "--work-dir", str(work_dir)]
        )
        assert rc_m2 == 0
        assert file_sha256(out_dir / "fig1_mariana.svg") == hash1

        # (b) --finalize-values rejects case_id mismatch & missing mandatory keys
        bad_case = tmp / "bad_case.json"
        bad_case.write_text(
            json.dumps({"case_id": "WRONG-ID", "status": "completed", "outputs": ["fig1_mariana.svg"]}) + "\n",
            encoding="utf-8",
        )
        rc_bc, _, err_bc = _run_cli(
            [
                "finalize",
                "--root",
                str(tmp),
                "--out-dir",
                str(out_dir),
                "--spec",
                str(mapped_spec),
                "--finalize-values",
                str(bad_case),
            ]
        )
        assert rc_bc != 0 and "CASE_ID_MISMATCH" in err_bc

        missing_key = tmp / "missing_key.json"
        missing_key.write_text(json.dumps({"case_id": "mariana-contract-06", "status": "completed"}) + "\n", encoding="utf-8")
        rc_mk, _, err_mk = _run_cli(
            [
                "finalize",
                "--root",
                str(tmp),
                "--out-dir",
                str(out_dir),
                "--spec",
                str(mapped_spec),
                "--finalize-values",
                str(missing_key),
            ]
        )
        assert rc_mk != 0 and "MISSING_MANDATORY_KEY" in err_mk

        # (c) Path escape rejection ('../escape.svg')
        try:
            validate_safe_output_path(out_dir, "../escape.svg")
            raise AssertionError("Path escape was not rejected!")
        except ContractError as exc:
            assert "PATH_ESCAPE_REJECTED" in str(exc)

        # (d) Valid finalize succeeds and keeps strict out_dir free of unallowed manifest
        good_vals = tmp / "good_values.json"
        good_vals.write_text(
            json.dumps({"case_id": "mariana-contract-06", "status": "completed", "outputs": ["fig1_mariana.svg"]}) + "\n",
            encoding="utf-8",
        )
        rc_ok, out_ok, _ = _run_cli(
            [
                "finalize",
                "--root",
                str(tmp),
                "--out-dir",
                str(out_dir),
                "--work-dir",
                str(work_dir),
                "--spec",
                str(mapped_spec),
                "--finalize-values",
                str(good_vals),
            ]
        )
        assert rc_ok == 0
        fin_rep = json.loads(out_ok)
        assert fin_rep["contract_valid"] is True
        assert sorted(p.name for p in out_dir.iterdir()) == ["fig1_mariana.svg"]
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def main() -> int:
    probes: List[Tuple[str, Callable[[], None]]] = [
        ("probe_1_css_var_hsl_alpha_and_fill_stroke_collision", probe_1_css_var_hsl_alpha_and_fill_stroke_collision),
        ("probe_2_cross_tspan_prefix_safe_terms", probe_2_cross_tspan_prefix_safe_terms),
        ("probe_3_nested_g_transform_label_collision", probe_3_nested_g_transform_label_collision),
        ("probe_4_icon_label_ancestor_binding_and_required_counts", probe_4_icon_label_ancestor_binding_and_required_counts),
        ("probe_5_spec_precedence_and_immutable_inherit_tamper", probe_5_spec_precedence_and_immutable_inherit_tamper),
        ("probe_6_dual_output_contract_finalize_and_path_escape", probe_6_dual_output_contract_finalize_and_path_escape),
    ]
    passed = 0
    for name, fn in probes:
        try:
            fn()
            passed += 1
            sys.stdout.write("[PASS] {}\n".format(name))
        except Exception as exc:
            sys.stdout.write("[FAIL] {}: {}\n".format(name, exc))
    sys.stdout.write("OCEAN PROBES: {}/{} passed\n".format(passed, len(probes)))
    return 0 if passed == len(probes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
