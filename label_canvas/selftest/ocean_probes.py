import sys; sys.dont_write_bytecode = True
"""Offline synthetic adversarial fault-injection probes for reef-label-studio."""

import contextlib
import io
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.canvas_audit import HAS_PIL, normalize_label_text, run_audit_only
from core.contract import managed_temp_dir
from core.prompt_engine import balance_two_line_title, extract_qualifiers, has_cjk
from tools import reef_labels, reef_pil_fix

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore


def _run_cli(func: Callable[[List[str]], int], argv: List[str]) -> Tuple[int, Any]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = func(argv)
    out = buf.getvalue().strip()
    try:
        parsed = json.loads(out) if out else {}
    except Exception:
        parsed = {"raw_stdout": out}
    return (rc, parsed)


def _draw_reef_figure(
    path: Path,
    width: int = 800,
    height: int = 500,
    with_draft_ghost: bool = False,
    with_salinty_typo: bool = False,
    top_edge_clip: bool = False,
    invert_palette: bool = False,
) -> None:
    if not HAS_PIL:
        raise RuntimeError("Pillow is required to synthesize raster probe figures.")
    img = Image.new("RGB", (width, height), (245, 250, 253))
    px = img.load()
    # Gentle ocean-depth vertical gradient in plot interior
    for y in range(height):
        t = float(y) / float(max(1, height - 1))
        r = int(round(244 - 30 * t))
        g = int(round(250 - 18 * t))
        b = int(round(253 - 8 * t))
        if invert_palette:
            r, g, b = 255 - r, max(0, 120 - g // 2), max(0, 60 - b // 4)
        for x in range(width):
            px[x, y] = (r, g, b)

    draw = ImageDraw.Draw(img)
    # Plot axes and reef aragonite profile curve
    ax0, ay0, ax1, ay1 = int(width * 0.12), int(height * 0.16), int(width * 0.88), int(height * 0.84)
    axis_col = (240, 210, 60) if invert_palette else (15, 45, 78)
    curve_col = (230, 80, 190) if invert_palette else (14, 116, 144)
    draw.rectangle([ax0, ay0, ax1, ay1], outline=axis_col, width=2)
    pts = []
    for i in range(12):
        fx = ax0 + int((ax1 - ax0) * i / 11.0)
        fy = ay0 + int((ay1 - ay0) * (0.18 + 0.65 * (i / 11.0) ** 1.4))
        pts.append((fx, fy))
    draw.line(pts, fill=curve_col, width=4)

    # Coral benthic reef band
    draw.rectangle([ax0 + 4, ay1 - 36, ax1 - 4, ay1 - 4], fill=(186, 224, 236) if not invert_palette else (90, 20, 40))

    if with_draft_ghost:
        draw.text((int(width * 0.68), int(height * 0.06)), "DRAFT", fill=(160, 40, 40))
    if with_salinty_typo:
        draw.rectangle([100, 220, 270, 260], fill=(214, 238, 248))
        draw.text((125, 233), "Salinty (psu)", fill=(11, 31, 58))
    if top_edge_clip:
        draw.rectangle([int(width * 0.2), 0, int(width * 0.8), 2], fill=(10, 15, 25))

    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), format="PNG")


def probe_1_language_leak_and_formula_fidelity() -> None:
    """Adversarial Probe 1: CJK leak guard, wide-banner alert, CO2 != CO_2, and repair locking."""
    with managed_temp_dir("ocean_probe1_") as root:
        # Part A: targeted_typo English figure with injected CJK noise in input note
        in_a = root / "case_a" / "input"
        work_a = root / "case_a" / "work"
        in_a.mkdir(parents=True, exist_ok=True)
        _draw_reef_figure(in_a / "reef_typo.png", 800, 500)
        (in_a / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "probe1-typo-en",
                    "scenario": "targeted_typo",
                    "target_language": "en",
                    "artwork": "reef_typo.png",
                    "labels": [
                        {"tag": "L1", "action": "replace", "before": "Aragonte", "after": "Aragonite \u73ca\u745a"},
                        {"tag": "L2", "action": "replace", "before": "Salinty", "after": "Salinity"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc, _ = _run_cli(reef_labels.main, ["inspect", "--input-dir", str(in_a), "--work-dir", str(work_a)])
        assert rc == 0, "inspect must always exit 0"
        prompt_a = (work_a / "locked_prompt.txt").read_text(encoding="utf-8")
        assert not has_cjk(prompt_a), "CJK leaked into English targeted_typo prompt!"

        # Part B: formula_fix wide banner (W/H = 2.5 >= 1.8) + folding vs CO2 != CO_2 + repair lock
        in_b = root / "case_b" / "input"
        work_b = root / "case_b" / "work"
        in_b.mkdir(parents=True, exist_ok=True)
        _draw_reef_figure(in_b / "carbonate_banner.png", 1200, 480)
        (in_b / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "probe1-formula-wide",
                    "target_language": "en",
                    "artwork": "carbonate_banner.png",
                    "labels": [
                        {"tag": "F1", "action": "formula", "before": "pCO2", "after": "pCO\u2082"},
                        {"tag": "F2", "action": "formula", "before": "umol kg-1", "after": "\u03bcmol kg\u207b\u00b9"},
                        {"tag": "F3", "action": "formula", "before": "24.5 C", "after": "24.5 \u00b0C"},
                        {"tag": "F4", "action": "formula", "before": "-1.8", "after": "-1.8"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc_b, info_b = _run_cli(reef_labels.main, ["inspect", "--input-dir", str(in_b), "--work-dir", str(work_b)])
        assert rc_b == 0 and info_b["scenario"] == "formula_fix" and info_b["wide_banner_alert"] is True
        prompt_b = (work_b / "locked_prompt.txt").read_text(encoding="utf-8")
        assert "WIDE-BANNER ALERT" in prompt_b, "Missing wide-banner alert for W/H >= 1.8"
        assert "U+2082" in prompt_b, "Missing character-by-character subscript codepoint guide"

        # Attestation folding: micro==mu, degC==degree+C, minus==hyphen PASS; ASCII CO2 != CO_2 FAILS
        assert normalize_label_text("\u00b5mol") == normalize_label_text("\u03bcmol")
        assert normalize_label_text("24.5 \u2103") == normalize_label_text("24.5 \u00b0C")
        assert normalize_label_text("\u22121.8") == normalize_label_text("-1.8")
        assert normalize_label_text("pCO2") != normalize_label_text("pCO\u2082")

        attest_path = work_b / "reading_r1.json"
        attest_path.write_text(
            json.dumps(
                [
                    {"tag": "F1", "observed": "pCO2"},
                    {"tag": "F2", "observed": "\u00b5mol kg\u207b\u00b9"},
                    {"tag": "F3", "observed": "24.5 \u2103"},
                    {"tag": "F4", "observed": "\u22121.8"},
                ]
            ),
            encoding="utf-8",
        )
        rc_rep, rep = _run_cli(
            reef_labels.main,
            [
                "repair-prompt",
                "--plan", str(work_b / "plan.starter.json"),
                "--attest", str(attest_path),
                "--work-dir", str(work_b),
                "--round", "1",
            ],
        )
        assert rc_rep == 0
        assert rep["failed_tags"] == ["F1"], "Only ASCII-degraded pCO2 should fail: " + str(rep)
        assert set(rep["locked_tags"]) == {"F2", "F3", "F4"}, "Folded valid tags must lock verbatim"
        f1_entry = [x for x in rep["verification"]["labels"] if x["tag"] == "F1"][0]
        assert f1_entry["reason"] == "SUBSCRIPT_OR_SUPERSCRIPT_DEGRADATION"


def probe_2_non_destructive_audit_and_pixel_faults() -> None:
    """Adversarial Probe 2: audit-only isolation + color shift, aspect drift, 2px edge-clipping."""
    with managed_temp_dir("ocean_probe2_") as root:
        work = root / "work"
        out_dir = root / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        orig = root / "orig.png"
        clean_edit = root / "clean_edit.png"
        color_bad = root / "color_bad.png"
        aspect_bad = root / "aspect_bad.png"
        clip_bad = root / "clip_bad.png"

        _draw_reef_figure(orig, 800, 500)
        _draw_reef_figure(clean_edit, 800, 500)
        _draw_reef_figure(color_bad, 800, 500, invert_palette=True)
        _draw_reef_figure(aspect_bad, 960, 500)  # +20% aspect ratio drift (> 5%)
        _draw_reef_figure(clip_bad, 800, 500, top_edge_clip=True)

        # Clean edit passes and emits heatmap, 2x2 tiles, 3x strip strictly in work/
        rc_ok, r_ok = _run_cli(
            reef_labels.main,
            ["audit-only", "--original", str(orig), "--edited", str(clean_edit), "--work-dir", str(work)],
        )
        assert rc_ok == 0 and r_ok["pixel_guard_pass"] is True
        assert r_ok["grid_corr"] >= 0.88 and r_ok["color_cos"] >= 0.92 and r_ok["aspect_ok"] is True
        assert r_ok["changed_ratio"] == 0.0
        assert Path(r_ok["artifacts"]["diff_heatmap"]).exists()
        assert Path(r_ok["artifacts"]["strip_3x_compare"]).exists()
        assert Path(r_ok["artifacts"]["tiles_2x2_sheet"]).exists()
        assert len(r_ok["artifacts"]["tiles_2x2"]) == 4
        assert list(out_dir.iterdir()) == [], "audit-only must NEVER touch output_dir"

        # Fault A: palette inversion fails color_cos and grid_corr
        r_col = run_audit_only(orig, color_bad, work / "fault_color")
        assert r_col["pixel_guard_pass"] is False and r_col["color_cos_ok"] is False

        # Fault B: +20% aspect ratio fails 5% tolerance
        r_asp = run_audit_only(orig, aspect_bad, work / "fault_aspect")
        assert r_asp["pixel_guard_pass"] is False and r_asp["aspect_ok"] is False

        # Fault C: 2px top edge clipping recorded accurately as NON-BLOCKING soft warning
        r_clip = run_audit_only(orig, clip_bad, work / "fault_clip")
        assert r_clip["pixel_guard_pass"] is True, "2px edge clipping must be non-blocking warning"
        assert r_clip["failures"] == []
        assert r_clip["edge_clip_ok"] is False
        assert r_clip["edge_clipping"]["detected"] is True
        assert "top" in r_clip["edge_clipping"]["clipped_edges"]
        assert any("EDGE_CLIPPING_2PX" in w for w in r_clip["warnings"])
        assert list(out_dir.iterdir()) == [], "output_dir must stay untouched across all audits"


def probe_3_bilingual_glossary_and_long_title_delete() -> None:
    """Adversarial Probe 3: EN->ZH glossary without qualifier false-fail + 2-line wrap & ghost reject."""
    with managed_temp_dir("ocean_probe3_") as root:
        # Part A: glossary_translate EN->ZH fixture
        in_g = root / "gloss" / "input"
        work_g = root / "gloss" / "work"
        out_g = root / "gloss" / "output"
        in_g.mkdir(parents=True, exist_ok=True)
        _draw_reef_figure(in_g / "ctd_gloss.png", 800, 500)
        (in_g / "terms.json").write_text(
            json.dumps(
                [
                    {
                        "tag": "G1",
                        "source": "Aragonite saturation (deep water)",
                        "target": "\u6587\u77f3\u9971\u548c\u5ea6\uff08\u6df1\u5c42\u6c34\uff09",
                    },
                    {
                        "tag": "G2",
                        "source": "CTD salinity (psu)",
                        "target": "CTD\u76d0\u5ea6 (psu)",
                    },
                    {
                        "tag": "G3",
                        "source": "Benthic depth transect (0-4000 m)",
                        "target": "\u5e95\u6816\u6df1\u5ea6\u65ad\u9762 (0-4000 m)",
                    },
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (in_g / "case.json").write_text(
            json.dumps({"case_id": "probe3-gloss", "source_language": "en", "target_language": "zh"}),
            encoding="utf-8",
        )
        rc_i, info_i = _run_cli(reef_labels.main, ["inspect", "--input-dir", str(in_g), "--work-dir", str(work_g)])
        assert rc_i == 0 and info_i["scenario"] == "glossary_translate"
        prompt_g = (work_g / "locked_prompt.txt").read_text(encoding="utf-8")
        assert "1. [G1]" in prompt_g and "2. [G2]" in prompt_g and "3. [G3]" in prompt_g

        attest_g = work_g / "attest_g.json"
        attest_g.write_text(
            json.dumps(
                {
                    "case_id": "probe3-gloss",
                    "labels": {
                        "G1": "\u6587\u77f3\u9971\u548c\u5ea6\uff08\u6df1\u5c42\u6c34\uff09",
                        "G2": "CTD\u76d0\u5ea6 (psu)",
                        "G3": "\u5e95\u6816\u6df1\u5ea6\u65ad\u9762 (0-4000 m)",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rc_fg, fin_g = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_g / "plan.starter.json"),
                "--native-edit", str(in_g / "ctd_gloss.png"),
                "--attest", str(attest_g),
                "--output-dir", str(out_g),
                "--work-dir", str(work_g),
            ],
        )
        assert rc_fg == 0 and fin_g["all_verified"] is True, "EN->ZH qualifier false-fail occurred!"

        # Part B: long_title_and_delete
        long_title = "South China Sea Coral Reef Aragonite Saturation (\u03a9_arag) Across 0-4000 m Depth (RV Tan Kah Kee 2025)"
        l1, l2 = balance_two_line_title(long_title)
        assert l1 and l2 and abs(len(l1) - len(l2)) < 25
        orig_q = extract_qualifiers(long_title)
        wrapped_q = extract_qualifiers(l1 + " " + l2)
        assert orig_q == wrapped_q, "Balanced 2-line wrap dropped a qualifier!"

        in_t = root / "title" / "input"
        work_t = root / "title" / "work"
        out_t = root / "title" / "output"
        in_t.mkdir(parents=True, exist_ok=True)
        _draw_reef_figure(in_t / "transect.png", 900, 520)
        (in_t / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "probe3-title-del",
                    "labels": [
                        {"tag": "T1", "action": "title_wrap", "before": "Old Title", "after": long_title},
                        {"tag": "D1", "action": "delete", "before": "DRAFT", "after": ""},
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc_it, info_it = _run_cli(reef_labels.main, ["inspect", "--input-dir", str(in_t), "--work-dir", str(work_t)])
        assert rc_it == 0 and info_it["scenario"] == "long_title_and_delete"

        # Ghost present must FAIL
        ghost_attest = work_t / "ghost.json"
        ghost_attest.write_text(json.dumps({"T1": long_title, "D1": "DRAFT"}), encoding="utf-8")
        rc_rep, rep = _run_cli(
            reef_labels.main,
            ["repair-prompt", "--plan", str(work_t / "plan.starter.json"), "--attest", str(ghost_attest), "--work-dir", str(work_t)],
        )
        assert rc_rep == 0 and rep["failed_tags"] == ["D1"] and rep["recommend_pil_fix"] is True

        # Erased via erased=true passes
        clean_attest = work_t / "clean.json"
        clean_attest.write_text(
            json.dumps([{"tag": "T1", "observed": long_title}, {"tag": "D1", "erased": True}]),
            encoding="utf-8",
        )
        rc_ft, fin_t = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_t / "plan.starter.json"),
                "--native-edit", str(in_t / "transect.png"),
                "--attest", str(clean_attest),
                "--output-dir", str(out_t),
                "--work-dir", str(work_t),
            ],
        )
        assert rc_ft == 0 and fin_t["all_verified"] is True


def probe_4_pil_surgical_touchup_and_wcag() -> None:
    """Adversarial Probe 4: zero-OpenCV reef_pil_fix ghost infill + WCAG >= 3.0 auto-correction."""
    with managed_temp_dir("ocean_probe4_") as root:
        src = root / "edited_with_defects.png"
        clean_ref = root / "clean_ref.png"
        erased = root / "after_erase.png"
        final_png = root / "after_typo.png"
        font_rules = root / "font_rules.json"

        _draw_reef_figure(clean_ref, 800, 500, with_draft_ghost=False, with_salinty_typo=False)
        _draw_reef_figure(src, 800, 500, with_draft_ghost=True, with_salinty_typo=True)
        font_rules.write_text(
            json.dumps(
                {
                    "family": "DejaVu Sans",
                    "min_font_size_px": 11,
                    "max_font_size_px": 28,
                    "min_contrast_ratio": 3.0,
                    "fallback_colors": ["#0B1F3A", "#000000", "#FFFFFF"],
                }
            ),
            encoding="utf-8",
        )

        # Erase residual DRAFT watermark
        rc_e, tel_e = _run_cli(
            reef_pil_fix.main,
            ["--in", str(src), "--out", str(erased), "--mode", "erase", "--box", "530,22,630,52"],
        )
        assert rc_e == 0 and tel_e["status"] == "patched"
        # Verify ghost pixels closely match clean gradient background
        with Image.open(str(erased)) as im_e, Image.open(str(clean_ref)) as im_c:
            patch_e = im_e.crop((540, 28, 610, 46)).convert("RGB")
            patch_c = im_c.crop((540, 28, 610, 46)).convert("RGB")
            pe_fn = getattr(patch_e, "get_flattened_data", None)
            pc_fn = getattr(patch_c, "get_flattened_data", None)
            pe_px = pe_fn() if callable(pe_fn) else patch_e.getdata()
            pc_px = pc_fn() if callable(pc_fn) else patch_c.getdata()
            diffs = [
                abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])
                for a, b in zip(pe_px, pc_px)
            ]
            mean_channel_diff = sum(diffs) / float(len(diffs) * 3)
            assert mean_channel_diff < 8.0, "Ghost infill left residual error: " + str(mean_channel_diff)

        # Replace residual typo with intentionally failing low-contrast color #CFE8F3 on pale cyan
        rc_r, tel_r = _run_cli(
            reef_pil_fix.main,
            [
                "--in", str(erased),
                "--out", str(final_png),
                "--mode", "replace",
                "--box", "105,222,265,258",
                "--text", "Salinity (psu)",
                "--color", "#CFE8F3",
                "--font-rules", str(font_rules),
            ],
        )
        assert rc_r == 0
        assert tel_r["contrast_auto_adjusted"] is True, "Low-contrast color must auto-adjust"
        assert tel_r["wcag_contrast_ratio"] >= 3.0 and tel_r["wcag_compliant"] is True
        aud = run_audit_only(clean_ref, final_png, root / "work_audit")
        assert aud["pixel_guard_pass"] is True


def probe_5_dual_mode_contract_security_and_finalize_values() -> None:
    """Adversarial Probe 5: open vs strict contract, --finalize-values case_id guard, idempotency, path escape."""
    with managed_temp_dir("ocean_probe5_") as root:
        in_dir = root / "input"
        work_dir = root / "work"
        out_dir = root / "output"
        in_dir.mkdir(parents=True, exist_ok=True)
        _draw_reef_figure(in_dir / "reef.png", 800, 500)
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "probe5-ctd-open",
                    "labels": [{"tag": "L1", "action": "replace", "before": "Aragonte", "after": "Aragonite"}],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                        "fields": {"aragonite_omega_min": {"type": "number", "required": True}},
                        "report": {"summary": True},
                        "artifacts": {"primary": "figure.png"},
                    },
                }
            ),
            encoding="utf-8",
        )
        _run_cli(reef_labels.main, ["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
        attest = work_dir / "attest.json"
        attest.write_text(json.dumps({"case_id": "probe5-ctd-open", "labels": {"L1": "Aragonite"}}), encoding="utf-8")

        # 1. Open contract missing custom key -> non-self-destructive completed delivery with honest needs_agent_mapping + contract_valid=false
        rc_miss, res_miss = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_dir / "plan.starter.json"),
                "--native-edit", str(in_dir / "reef.png"),
                "--attest", str(attest),
                "--output-dir", str(out_dir),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc_miss == 0 and res_miss["status"] == "completed"
        occ = res_miss["output_contract_check"]
        assert occ["contract_valid"] is False and "aragonite_omega_min" in occ["needs_agent_mapping"]
        rjson = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        assert "fields" in rjson and "report" in rjson and "artifacts" in rjson, "Open contract hid fields/report/artifacts"

        # 2. Mismatched case_id in --finalize-values -> strictly refused
        bad_vals = work_dir / "bad_vals.json"
        bad_vals.write_text(json.dumps({"case_id": "WRONG-ID", "aragonite_omega_min": 2.41}), encoding="utf-8")
        rc_bad, res_bad = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_dir / "plan.starter.json"),
                "--native-edit", str(in_dir / "reef.png"),
                "--attest", str(attest),
                "--finalize-values", str(bad_vals),
                "--output-dir", str(out_dir),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc_bad == 2 and "CASE_ID_MISMATCH" in str(res_bad.get("message", ""))

        # 3. Valid --finalize-values overlays arbitrary JSON types atomically over existing output (idempotent rerun!)
        good_vals = work_dir / "good_vals.json"
        good_vals.write_text(
            json.dumps(
                {
                    "case_id": "probe5-ctd-open",
                    "aragonite_omega_min": 2.41,
                    "station_codes": ["STN-01", "STN-04"],
                    "cruise_meta": {"vessel": "RV Tan Kah Kee", "year": 2025},
                }
            ),
            encoding="utf-8",
        )
        rc_ok, res_ok = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_dir / "plan.starter.json"),
                "--native-edit", str(in_dir / "reef.png"),
                "--attest", str(attest),
                "--finalize-values", str(good_vals),
                "--output-dir", str(out_dir),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc_ok == 0 and res_ok["status"] == "completed"
        assert res_ok["output_contract_check"]["contract_valid"] is True
        assert sorted(p.name for p in out_dir.iterdir()) == ["figure.png", "labels_check.json", "result.json"]
        final_res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        assert final_res["aragonite_omega_min"] == 2.41
        assert final_res["station_codes"] == ["STN-01", "STN-04"]
        assert final_res["cruise_meta"]["vessel"] == "RV Tan Kah Kee"

        # 4. Strict allowlist mode diverts non-allowlisted result.json to work/diverted_output/
        strict_plan = json.loads((work_dir / "plan.starter.json").read_text(encoding="utf-8"))
        strict_plan["output_contract"] = {
            "figure": {"type": "path", "required": True, "value": "figure.png"},
            "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
            "allowed_files": ["figure.png", "labels_check.json"],
        }
        strict_plan_path = work_dir / "plan_strict.json"
        strict_plan_path.write_text(json.dumps(strict_plan), encoding="utf-8")
        out_strict = root / "output_strict"
        rc_st, res_st = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(strict_plan_path),
                "--native-edit", str(in_dir / "reef.png"),
                "--attest", str(attest),
                "--output-dir", str(out_strict),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc_st == 0 and sorted(p.name for p in out_strict.iterdir()) == ["figure.png", "labels_check.json"]
        assert (work_dir / "diverted_output" / "result.json").exists()

        # 5. Path-escape in contract strictly rejected (rc=3)
        esc_plan = json.loads((work_dir / "plan.starter.json").read_text(encoding="utf-8"))
        esc_plan["output_contract"] = {"figure": {"type": "path", "required": True, "value": "../escape.png"}}
        esc_plan_path = work_dir / "plan_escape.json"
        esc_plan_path.write_text(json.dumps(esc_plan), encoding="utf-8")
        rc_esc, _ = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(esc_plan_path),
                "--native-edit", str(in_dir / "reef.png"),
                "--attest", str(attest),
                "--output-dir", str(root / "output_esc"),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc_esc == 3, "Path escape must fail with security exit code 3"


def probe_6_three_path_resources_svg_and_text_only() -> None:
    """Adversarial Probe 6: 3-path resources.yaml, graceful text_only delivery, and native SVG."""
    with managed_temp_dir("ocean_probe6_") as root:
        # Check all 3 canonical path patterns for resources.yaml
        for idx, rel in enumerate(
            [
                Path("app") / "environment" / "resources.yaml",
                Path("input") / "environment" / "resources.yaml",
                Path("inbox") / "environment" / "resources.yaml",
            ],
            start=1,
        ):
            case_root = root / "res_{}".format(idx)
            in_dir = case_root / "input"
            work_dir = case_root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            res_file = case_root / rel
            res_file.parent.mkdir(parents=True, exist_ok=True)
            res_file.write_text("environment: marine_lab\nvision: true\n", encoding="utf-8")
            rc, info = _run_cli(reef_labels.main, ["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
            assert rc == 0 and info["resources_yaml"] is not None, "Failed to discover resources.yaml at " + str(rel)

        # Graceful text_only mode declared in capability_scope.json (no --attest)
        to_in = root / "text_only" / "input"
        to_work = root / "text_only" / "work"
        to_out = root / "text_only" / "output"
        to_in.mkdir(parents=True, exist_ok=True)
        _draw_reef_figure(to_in / "ctd.png", 800, 500)
        (to_in / "capability_scope.json").write_text(json.dumps({"text_only": True}), encoding="utf-8")
        (to_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "probe6-text-only",
                    "labels": [{"tag": "L1", "action": "replace", "before": "Salinty", "after": "Salinity"}],
                }
            ),
            encoding="utf-8",
        )
        rc_ti, info_ti = _run_cli(reef_labels.main, ["inspect", "--input-dir", str(to_in), "--work-dir", str(to_work)])
        assert rc_ti == 0 and info_ti["text_only"] is True
        rc_tf, fin_t = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(to_work / "plan.starter.json"),
                "--native-edit", str(to_in / "ctd.png"),
                "--output-dir", str(to_out),
                "--work-dir", str(to_work),
            ],
        )
        assert rc_tf == 0 and fin_t["status"] == "completed" and fin_t["visual_verified"] is False
        assert "UNVERIFIABLE_BITMAP_OCR" in fin_t["warnings"]
        lcheck = json.loads((to_out / "labels_check.json").read_text(encoding="utf-8"))
        for req_key in ("case_id", "scenario", "target_language", "all_verified", "visual_verified", "total_labels", "verified_count", "pixel_guard", "labels"):
            assert req_key in lcheck, "Missing required labels_check.json key: " + req_key

        # Native editable SVG delivery (default figure.svg)
        svg_in = root / "svg_case" / "input"
        svg_work = root / "svg_case" / "work"
        svg_out = root / "svg_case" / "output"
        svg_in.mkdir(parents=True, exist_ok=True)
        svg_src = (
            '<svg xmlns="urn:marine:svg" width="600" height="320">'
            '<text x="40" y="60">Aragonite \u03a9_arag</text>'
            '<text x="40" y="120">Dissolved CO\u2082</text>'
            "</svg>\n"
        )
        (svg_in / "reef.svg").write_text(svg_src, encoding="utf-8")
        (svg_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "probe6-svg",
                    "artwork": "reef.svg",
                    "labels": [
                        {"tag": "S1", "action": "formula", "before": "Aragonite Omega", "after": "Aragonite \u03a9_arag"},
                        {"tag": "S2", "action": "formula", "before": "Dissolved CO2", "after": "Dissolved CO\u2082"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        _run_cli(reef_labels.main, ["inspect", "--input-dir", str(svg_in), "--work-dir", str(svg_work)])
        rc_sf, fin_s = _run_cli(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(svg_work / "plan.starter.json"),
                "--native-edit", str(svg_in / "reef.svg"),
                "--output-dir", str(svg_out),
                "--work-dir", str(svg_work),
            ],
        )
        assert rc_sf == 0 and fin_s["all_verified"] is True and (svg_out / "figure.svg").exists()


def main() -> int:
    probes = [
        ("probe_1_language_leak_and_formula_fidelity", probe_1_language_leak_and_formula_fidelity),
        ("probe_2_non_destructive_audit_and_pixel_faults", probe_2_non_destructive_audit_and_pixel_faults),
        ("probe_3_bilingual_glossary_and_long_title_delete", probe_3_bilingual_glossary_and_long_title_delete),
        ("probe_4_pil_surgical_touchup_and_wcag", probe_4_pil_surgical_touchup_and_wcag),
        ("probe_5_dual_mode_contract_security_and_finalize_values", probe_5_dual_mode_contract_security_and_finalize_values),
        ("probe_6_three_path_resources_svg_and_text_only", probe_6_three_path_resources_svg_and_text_only),
    ]
    passed = 0
    for name, fn in probes:
        try:
            fn()
            passed += 1
            print("[PASS] {}".format(name))
        except Exception as exc:
            print("[FAIL] {}: {}".format(name, str(exc)))
            return 1
    print("OCEAN PROBES: {}/{} passed".format(passed, len(probes)))
    return 0 if passed == len(probes) else 1


if __name__ == "__main__":
    sys.exit(main())
