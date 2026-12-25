import sys; sys.dont_write_bytecode = True
"""End-to-end offline synthetic marine biogeochemistry workflow demo with replay verification."""

import contextlib
import io
import json
from pathlib import Path
from typing import Any, Callable, List, Tuple

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.canvas_audit import HAS_PIL
from core.contract import managed_temp_dir
from tools import reef_labels, reef_pil_fix

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore


def _invoke(fn: Callable[[List[str]], int], argv: List[str]) -> Tuple[int, Any]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(argv)
    text = buf.getvalue().strip()
    try:
        return (rc, json.loads(text) if text else {})
    except Exception:
        return (rc, {"raw": text})


def _synthesize_banner_figure(path: Path) -> None:
    if not HAS_PIL:
        raise RuntimeError("Pillow is required to run the synthetic raster ocean demo.")
    w, h = 1080, 540  # W/H = 2.0 >= 1.8 (wide banner)
    img = Image.new("RGB", (w, h), (242, 249, 253))
    draw = ImageDraw.Draw(img)
    # Ocean carbonate chemistry panel frame & curves
    draw.rectangle([90, 90, 990, 450], outline=(11, 31, 58), width=2)
    draw.line([(120, 140), (360, 210), (640, 320), (940, 410)], fill=(14, 116, 144), width=4)
    draw.line([(120, 390), (420, 340), (700, 245), (940, 170)], fill=(217, 119, 6), width=3)
    # Formula callout box containing typo 'pCO2' and residual 'DRAFT' watermark
    draw.rectangle([160, 110, 420, 165], fill=(242, 249, 253))
    draw.text((185, 130), "Dissolved pCO2 (420 uatm)", fill=(11, 31, 58))
    draw.text((820, 40), "DRAFT", fill=(180, 45, 45))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), format="PNG")


def run_demo() -> int:
    with managed_temp_dir("reef_ocean_demo_") as root:
        in_dir = root / "input"
        work_dir = root / "work"
        out_dir = root / "output"
        env_dir = root / "app" / "environment"
        in_dir.mkdir(parents=True, exist_ok=True)
        env_dir.mkdir(parents=True, exist_ok=True)

        # 1. Create synthetic marine carbonate chemistry wide-banner fixture
        src_fig = in_dir / "coral_carbonate_banner.png"
        _synthesize_banner_figure(src_fig)
        (env_dir / "resources.yaml").write_text("station: South_China_Sea_Reef_Observatory\nvision: true\n", encoding="utf-8")
        (in_dir / "font_rules.json").write_text(
            json.dumps({"family": "DejaVu Sans", "min_font_size_px": 12, "max_font_size_px": 28, "min_contrast_ratio": 3.0}),
            encoding="utf-8",
        )
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "demo-reef-omega-2026",
                    "target_language": "en",
                    "artwork": "coral_carbonate_banner.png",
                    "labels": [
                        {"tag": "F1", "action": "formula", "before": "Dissolved pCO2", "after": "Dissolved pCO\u2082"},
                        {"tag": "D1", "action": "delete", "before": "DRAFT", "after": ""},
                    ],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "labels_check": {"type": "path", "required": True, "value": "labels_check.json"},
                        "fields": {"mean_omega_arag": {"type": "number", "required": True}},
                    },
                }
            ),
            encoding="utf-8",
        )

        # 2. Phase 1: Zero-box inspect
        rc, ins = _invoke(reef_labels.main, ["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
        assert rc == 0 and ins["scenario"] == "formula_fix" and ins["wide_banner_alert"] is True
        print("[1/7] inspect OK: scenario={}, wide_banner_alert={}".format(ins["scenario"], ins["wide_banner_alert"]))

        # 3. Phase 2: Internal reference grid (work-only, never sent to model)
        rc, grd = _invoke(reef_labels.main, ["grid", "--image", str(src_fig), "--work-dir", str(work_dir)])
        assert rc == 0 and grd["send_to_model"] is False
        print("[2/7] grid OK: {}".format(Path(grd["grid_path"]).name))

        # 4. Phase 3: Padded square crop + simulated edit + feathered composite
        rc, crp = _invoke(
            reef_labels.main,
            ["crop", "--image", str(src_fig), "--box", "150,105,430,170", "--tag", "formula_f1", "--work-dir", str(work_dir)],
        )
        assert rc == 0
        edited_crop = work_dir / "crop_formula_f1_edited.png"
        # Simulate clean localized formula rendering inside crop
        with Image.open(crp["crop_path"]) as im_crop:
            patched = im_crop.copy()
            d = ImageDraw.Draw(patched)
            d.rectangle([30, 80, 260, 125], fill=(242, 249, 253))
            d.text((42, 95), "Dissolved pCO2*", fill=(11, 31, 58))
            patched.save(str(edited_crop), format="PNG")

        cand_r1 = work_dir / "candidate_r1.png"
        rc, cmp_info = _invoke(
            reef_labels.main,
            [
                "composite",
                "--original", str(src_fig),
                "--edited-crop", str(edited_crop),
                "--meta", crp["meta_path"],
                "--out", str(cand_r1),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc == 0 and Path(cmp_info["out_path"]).exists()
        print("[3/7] crop + feathered composite OK")

        # 5. Phase 4: Non-destructive audit-only + repair-prompt + surgical Pillow erase
        rc, aud1 = _invoke(
            reef_labels.main,
            ["audit-only", "--original", str(src_fig), "--edited", str(cand_r1), "--work-dir", str(work_dir)],
        )
        assert rc == 0 and aud1["pixel_guard_pass"] is True and not out_dir.exists()
        print("[4/7] audit-only OK: grid_corr={:.4f}, color_cos={:.4f}".format(aud1["grid_corr"], aud1["color_cos"]))

        reading_r1 = work_dir / "reading_r1.json"
        reading_r1.write_text(
            json.dumps({"case_id": "demo-reef-omega-2026", "labels": {"F1": "Dissolved pCO\u2082", "D1": "DRAFT"}}),
            encoding="utf-8",
        )
        rc, rep = _invoke(
            reef_labels.main,
            [
                "repair-prompt",
                "--plan", str(work_dir / "plan.starter.json"),
                "--attest", str(reading_r1),
                "--work-dir", str(work_dir),
                "--round", "1",
            ],
        )
        assert rc == 0 and rep["failed_tags"] == ["D1"] and rep["recommend_pil_fix"] is True

        cand_final = work_dir / "candidate_final.png"
        rc, pil_res = _invoke(
            reef_pil_fix.main,
            ["--in", str(cand_r1), "--out", str(cand_final), "--mode", "erase", "--box", "810,32,900,62"],
        )
        assert rc == 0 and pil_res["status"] == "patched"
        print("[5/7] repair-prompt + zero-OpenCV reef_pil_fix erase OK")

        # 6. Phase 5: Single-pass finalize with --finalize-values
        reading_final = work_dir / "reading_final.json"
        reading_final.write_text(
            json.dumps([{"tag": "F1", "observed": "Dissolved pCO\u2082"}, {"tag": "D1", "erased": True}]),
            encoding="utf-8",
        )
        fin_vals = work_dir / "contract_values.json"
        fin_vals.write_text(json.dumps({"case_id": "demo-reef-omega-2026", "mean_omega_arag": 3.18}), encoding="utf-8")
        rc, fin = _invoke(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_dir / "plan.starter.json"),
                "--native-edit", str(cand_final),
                "--attest", str(reading_final),
                "--finalize-values", str(fin_vals),
                "--output-dir", str(out_dir),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc == 0 and fin["status"] == "completed" and fin["all_verified"] is True
        assert sorted(p.name for p in out_dir.iterdir()) == ["figure.png", "labels_check.json", "result.json"]
        print("[6/7] finalize OK: clean 3-file delivery verified")

        # 7. Replay verification (idempotent atomic rerun over existing output/)
        rc2, fin2 = _invoke(
            reef_labels.main,
            [
                "finalize",
                "--plan", str(work_dir / "plan.starter.json"),
                "--native-edit", str(cand_final),
                "--attest", str(reading_final),
                "--finalize-values", str(fin_vals),
                "--output-dir", str(out_dir),
                "--work-dir", str(work_dir),
            ],
        )
        assert rc2 == 0 and fin2["status"] == "completed" and fin2["output_contract_check"]["contract_valid"] is True
        print("[7/7] idempotent replay finalize OK: demo completed cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(run_demo())
