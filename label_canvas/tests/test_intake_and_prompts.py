import sys; sys.dont_write_bytecode = True
"""Tests for zero-box intake, 3-path resources.yaml, 4 scenarios, and prompt synthesis."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from typing import Any, List, Tuple

_SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(_SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(_SKILL_ROOT))

from core.canvas_audit import HAS_PIL
from core.contract import managed_temp_dir
from core.intake import (
    _minimal_stdlib_yaml_load,
    _read_png_dimensions,
    _read_svg_dimensions,
    load_terms,
    run_inspect,
)
from core.prompt_engine import (
    balance_two_line_title,
    build_char_by_char_guide,
    build_locked_prompt,
    build_repair_prompt,
    extract_qualifiers,
    has_cjk,
)
from tools import reef_labels

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore


def _make_png(path: Path, width: int = 800, height: int = 500) -> None:
    if not HAS_PIL:
        raise RuntimeError("Pillow required for PNG test fixtures.")
    img = Image.new("RGB", (width, height), (242, 249, 253))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path), format="PNG")


def _cli(argv: List[str]) -> Tuple[int, Any]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = reef_labels.main(argv)
    txt = buf.getvalue().strip()
    return (rc, json.loads(txt) if txt else {})


class TestIntakeAndPrompts(unittest.TestCase):
    def test_01_inspect_empty_dir_always_exits_zero(self) -> None:
        with managed_temp_dir("reef_t01_") as root:
            in_dir = root / "empty_in"
            work_dir = root / "work"
            out_dir = root / "output"
            in_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            rc, summary = _cli(
                ["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir), "--output-dir", str(out_dir)]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((work_dir / "inspect_digest.md").exists())
            self.assertTrue((work_dir / "plan.starter.json").exists())
            self.assertTrue((work_dir / "locked_prompt.txt").exists())
            self.assertEqual(list(out_dir.iterdir()), [])
            self.assertIn("NO_ARTWORK_DISCOVERED_IN_INPUT_DIR", summary["warnings"])

    def test_02_inspect_malformed_json_recovers_zero_exit(self) -> None:
        with managed_temp_dir("reef_t02_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            (in_dir / "case.json").write_text("{broken json", encoding="utf-8")
            rc, summary = _cli(["inspect", "--input-dir", str(in_dir), "--work-dir", str(work_dir)])
            self.assertEqual(rc, 0)
            self.assertTrue(any("Malformed JSON" in w for w in summary["warnings"]))

    def test_03_resources_yaml_app_environment_path(self) -> None:
        with managed_temp_dir("reef_t03_") as root:
            in_dir = root / "input"
            work_dir = root / "work"
            res = root / "app" / "environment" / "resources.yaml"
            in_dir.mkdir(parents=True, exist_ok=True)
            res.parent.mkdir(parents=True, exist_ok=True)
            res.write_text("site: coral_atoll\nvision: true\n", encoding="utf-8")
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(Path(summary["resources_yaml"]).resolve(), res.resolve())

    def test_04_resources_yaml_input_environment_path(self) -> None:
        with managed_temp_dir("reef_t04_") as root:
            in_dir = root / "input"
            work_dir = root / "work"
            res = in_dir / "environment" / "resources.yaml"
            res.parent.mkdir(parents=True, exist_ok=True)
            res.write_text("site: ctd_station\nvision: true\n", encoding="utf-8")
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(Path(summary["resources_yaml"]).resolve(), res.resolve())

    def test_05_resources_yaml_inbox_environment_path(self) -> None:
        with managed_temp_dir("reef_t05_") as root:
            in_dir = root / "input"
            work_dir = root / "work"
            res = root / "inbox" / "environment" / "resources.yaml"
            in_dir.mkdir(parents=True, exist_ok=True)
            res.parent.mkdir(parents=True, exist_ok=True)
            res.write_text("site: benthic_trench\ntext_only: true\n", encoding="utf-8")
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(Path(summary["resources_yaml"]).resolve(), res.resolve())
            self.assertTrue(summary["text_only"])

    def test_06_stdlib_yaml_fallback_parser(self) -> None:
        raw = "# marine config\nstation: SBE911\ndepth_m: 4000\nsalinity: 34.65\ncapabilities:\n  text_only: true\n"
        parsed = _minimal_stdlib_yaml_load(raw)
        self.assertEqual(parsed["station"], "SBE911")
        self.assertEqual(parsed["depth_m"], 4000)
        self.assertAlmostEqual(parsed["salinity"], 34.65)
        self.assertTrue(parsed["capabilities"]["text_only"])

    def test_07_stdlib_png_and_svg_dimension_readers(self) -> None:
        with managed_temp_dir("reef_t07_") as root:
            png_path = root / "ctd.png"
            _make_png(png_path, 920, 460)
            self.assertEqual(_read_png_dimensions(png_path.read_bytes()), (920, 460))
            svg_path = root / "reef.svg"
            svg_path.write_text('<svg xmlns="urn:marine:svg" viewBox="0 0 1100 500"></svg>', encoding="utf-8")
            self.assertEqual(_read_svg_dimensions(svg_path), (1100, 500))

    def test_08_terms_csv_and_glossary_translate_classification(self) -> None:
        with managed_temp_dir("reef_t08_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "ctd.png", 800, 500)
            (in_dir / "terms.csv").write_text(
                "id,en,zh\n"
                "T1,Aragonite saturation,\u6587\u77f3\u9971\u548c\u5ea6\n"
                "T2,Dissolved oxygen (umol/kg),\u6eb6\u89e3\u6c27 (umol/kg)\n",
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(summary["scenario"], "glossary_translate")
            self.assertEqual(summary["label_count"], 2)
            prompt = (work_dir / "locked_prompt.txt").read_text(encoding="utf-8")
            self.assertIn("1. [T1]", prompt)
            self.assertIn("2. [T2]", prompt)

    def test_09_targeted_typo_english_zero_cjk_leak(self) -> None:
        with managed_temp_dir("reef_t09_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "reef.png", 800, 500)
            (in_dir / "case.json").write_text(
                json.dumps(
                    {
                        "case_id": "en-typo-guard",
                        "scenario": "targeted_typo",
                        "target_language": "en",
                        "labels": [
                            {"tag": "L1", "action": "replace", "before": "Aragonte", "after": "Aragonite \u6587\u77f3"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            prompt = (work_dir / "locked_prompt.txt").read_text(encoding="utf-8")
            self.assertEqual(summary["scenario"], "targeted_typo")
            self.assertFalse(has_cjk(prompt))
            self.assertIn("SANITIZED_CJK_IN_ENGLISH_TARGET", summary["warnings"])

    def test_10_formula_fix_wide_banner_alert_triggered(self) -> None:
        with managed_temp_dir("reef_t10_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "banner.png", 1260, 600)  # W/H = 2.1 >= 1.8
            (in_dir / "case.json").write_text(
                json.dumps(
                    {
                        "case_id": "wide-formula",
                        "labels": [{"tag": "F1", "action": "formula", "before": "CaCO3", "after": "CaCO\u2083"}],
                    }
                ),
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(summary["scenario"], "formula_fix")
            self.assertTrue(summary["wide_banner_alert"])
            prompt = (work_dir / "locked_prompt.txt").read_text(encoding="utf-8")
            self.assertIn("WIDE-BANNER ALERT", prompt)
            self.assertIn("U+2083", prompt)

    def test_11_formula_fix_standard_aspect_no_wide_banner_alert(self) -> None:
        with managed_temp_dir("reef_t11_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "standard.png", 800, 600)  # W/H = 1.33 < 1.8
            (in_dir / "case.json").write_text(
                json.dumps(
                    {
                        "case_id": "std-formula",
                        "labels": [{"tag": "F1", "action": "formula", "before": "HCO3-", "after": "HCO\u2083\u207b"}],
                    }
                ),
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(summary["scenario"], "formula_fix")
            self.assertFalse(summary["wide_banner_alert"])
            prompt = (work_dir / "locked_prompt.txt").read_text(encoding="utf-8")
            self.assertNotIn("WIDE-BANNER ALERT", prompt)
            self.assertIn("U+207B", prompt)

    def test_12_char_by_char_guide_covers_sub_sup_and_greek(self) -> None:
        guide = build_char_by_char_guide("\u03a9_arag (CO\u2082, HCO\u2083\u207b, \u03bcmol kg\u207b\u00b9)")
        codepoints = {item["codepoint"] for item in guide}
        self.assertIn("U+03A9", codepoints)
        self.assertIn("U+2082", codepoints)
        self.assertIn("U+2083", codepoints)
        self.assertIn("U+207B", codepoints)
        self.assertIn("U+03BC", codepoints)
        self.assertIn("U+00B9", codepoints)

    def test_13_long_title_balanced_two_line_wrap_zero_qualifier_drop(self) -> None:
        title = "Western Pacific Deep-Sea CTD Hydrography Section Across 0-4500 m Depth (WOCE P16, 2025)"
        l1, l2 = balance_two_line_title(title)
        self.assertTrue(len(l1) > 15 and len(l2) > 15)
        self.assertEqual(" ".join((l1 + " " + l2).split()), title)
        self.assertEqual(extract_qualifiers(l1 + " " + l2), extract_qualifiers(title))
        # Parenthetical qualifier must not be broken across lines
        self.assertTrue("(WOCE P16, 2025)" in l1 or "(WOCE P16, 2025)" in l2)

    def test_14_long_title_and_delete_classification_with_omega(self) -> None:
        with managed_temp_dir("reef_t14_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "transect.png", 900, 520)
            (in_dir / "case.json").write_text(
                json.dumps(
                    {
                        "case_id": "title-del-omega",
                        "labels": [
                            {
                                "tag": "T1",
                                "action": "title_wrap",
                                "before": "Reef Transect",
                                "after": "Great Barrier Reef Aragonite Saturation (\u03a9_arag) Along 0-2000 m Slope (CTD 2026)",
                            },
                            {"tag": "D1", "action": "delete", "before": "PRELIMINARY", "after": ""},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(summary["scenario"], "long_title_and_delete")
            prompt = (work_dir / "locked_prompt.txt").read_text(encoding="utf-8")
            self.assertIn("BALANCED 2-LINE TITLE REPLACEMENT", prompt)
            self.assertIn("CLEAN ERASE", prompt)

    def test_15_task_md_regex_extraction_when_no_case_json(self) -> None:
        with managed_temp_dir("reef_t15_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "fig.png", 800, 500)
            (in_dir / "task.md").write_text(
                "Please fix typo 'Bathymtry' -> 'Bathymetry' and delete 'INTERNAL DRAFT'.\n",
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertEqual(summary["label_count"], 2)
            plan = json.loads((work_dir / "plan.starter.json").read_text(encoding="utf-8"))
            actions = [item["action"] for item in plan["labels"]]
            self.assertIn("replace", actions)
            self.assertIn("delete", actions)

    def test_16_repair_prompt_locks_passed_and_targets_only_failed(self) -> None:
        plan = {
            "scenario": "targeted_typo",
            "target_language": "en",
            "labels": [
                {"tag": "L1", "action": "replace", "before": "Salinty", "expected_text": "Salinity"},
                {"tag": "L2", "action": "replace", "before": "Aragonte", "expected_text": "Aragonite"},
                {"tag": "D1", "action": "delete", "before": "DRAFT", "expected_text": ""},
            ],
        }
        verif = {
            "labels": [
                {"tag": "L1", "action": "replace", "expected": "Salinity", "observed": "Salinity", "passed": True, "reason": "EXACT_FOLDED_MATCH"},
                {"tag": "L2", "action": "replace", "expected": "Aragonite", "observed": "Aragonite", "passed": True, "reason": "EXACT_FOLDED_MATCH"},
                {"tag": "D1", "action": "delete", "expected": "", "observed": "DRAFT", "passed": False, "reason": "DELETION_GHOST_DETECTED"},
            ]
        }
        rep = build_repair_prompt(plan, verif, round_num=1, max_rounds=3)
        self.assertEqual(rep["locked_tags"], ["L1", "L2"])
        self.assertEqual(rep["failed_tags"], ["D1"])
        self.assertTrue(rep["recommend_pil_fix"])
        self.assertIn("LOCK VERBATIM: 'Salinity'", rep["prompt"])
        self.assertIn("reef_pil_fix.py", rep["prompt"])

    def test_17_repair_prompt_bounded_round_limit_warning(self) -> None:
        plan = {"scenario": "formula_fix", "target_language": "en", "labels": []}
        verif = {
            "labels": [
                {"tag": "F1", "action": "formula", "expected": "CO\u2082", "observed": "CO2", "passed": False, "reason": "SUBSCRIPT_OR_SUPERSCRIPT_DEGRADATION"}
            ]
        }
        rep = build_repair_prompt(plan, verif, round_num=4, max_rounds=3)
        self.assertIn("BOUNDED_REPAIR_LIMIT_REACHED", rep["warnings"])
        self.assertIn("U+2082", rep["prompt"])

    def test_18_capability_scope_text_only_detection(self) -> None:
        with managed_temp_dir("reef_t18_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            in_dir.mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "sensor.png", 800, 500)
            (in_dir / "capability_scope.json").write_text(
                json.dumps({"capabilities": {"image_edit": False, "vision": False}}),
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertTrue(summary["text_only"])

    def test_19_recursive_multi_section_terms_json_parsing(self) -> None:
        with managed_temp_dir("reef_t19_") as root:
            terms_path = root / "terms.json"
            terms_path.write_text(
                json.dumps(
                    {
                        "source_language": "en",
                        "target_language": "zh",
                        "header": {
                            "Coral Reef Carbonate Chemistry": "\u73ca\u745a\u7901\u78b3\u9178\u76d0\u5316\u5b66",
                            "Depth (m)": "\u6df1\u5ea6 (m)",
                        },
                        "nodes": [
                            {"tag": "N1", "source": "Upwelling", "target": "\u4e0a\u5347\u6d41"},
                            {"id": "N2", "en": "Thermocline", "zh": "\u6e29\u8dc3\u5c42"},
                        ],
                        "legend": {
                            "mappings": {
                                "Dissolved CO\u2082": "\u6eb6\u89e3CO\u2082",
                            },
                            "pairs": [
                                ["Aragonite", "\u6587\u77f3"],
                            ],
                        },
                        "footer": {
                            "translations": [
                                {"before": "CTD Station", "after": "CTD\u7ad9\u4f4d"},
                            ]
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            entries, err = load_terms(terms_path)
            self.assertIsNone(err)
            self.assertEqual(len(entries), 7)
            mapped = {e["before"]: e["expected_text"] for e in entries}
            self.assertEqual(mapped["Coral Reef Carbonate Chemistry"], "\u73ca\u745a\u7901\u78b3\u9178\u76d0\u5316\u5b66")
            self.assertEqual(mapped["Upwelling"], "\u4e0a\u5347\u6d41")
            self.assertEqual(mapped["Thermocline"], "\u6e29\u8dc3\u5c42")
            self.assertEqual(mapped["Dissolved CO\u2082"], "\u6eb6\u89e3CO\u2082")
            self.assertEqual(mapped["Aragonite"], "\u6587\u77f3")
            self.assertEqual(mapped["CTD Station"], "CTD\u7ad9\u4f4d")
            # Metadata keys must not leak as glossary entries
            self.assertNotIn("source_language", mapped)
            self.assertNotIn("target_language", mapped)

    def test_20_chinese_case_title_g04_classification_and_bool_allow_text_only(self) -> None:
        cases = [
            ("G04-R02", "\u7b97\u6cd5\u6d41\u7a0b\u56fe\u6309\u786e\u8ba4\u8bcd\u8868\u8f6c\u4e2d\u6587", "glossary_translate", "zh"),
            ("G04-R03", "\u6a2a\u7248\u6d41\u7a0b\u56fe\u4e09\u5904\u6587\u5b57\u4e0e\u516c\u5f0f\u4fee\u6b63", "formula_fix", "en"),
            ("G04-R04", "\u6280\u672f\u8def\u7ebf\u957f\u6807\u9898\u4e0e\u9608\u503c\u5220\u9664", "long_title_and_delete", "en"),
        ]
        for cid, title, exp_scen, exp_lang in cases:
            with managed_temp_dir("reef_t20_" + cid.lower() + "_") as root:
                in_dir = root / "in"
                work_dir = root / "work"
                in_dir.mkdir(parents=True, exist_ok=True)
                _make_png(in_dir / "diagram.png", 900, 450)
                (in_dir / "case.json").write_text(
                    json.dumps({"case_id": cid, "title": title}, ensure_ascii=False),
                    encoding="utf-8",
                )
                summary = run_inspect(in_dir, work_dir)
                self.assertEqual(summary["scenario"], exp_scen, msg=cid)
                self.assertEqual(summary["target_language"], exp_lang, msg=cid)
                self.assertIs(summary["allow_text_only"], False, msg=cid)
                plan = json.loads((work_dir / "plan.starter.json").read_text(encoding="utf-8"))
                self.assertIs(plan["allow_text_only"], False, msg=cid)

        # Zero-vision tool list in resources.yaml flips allow_text_only to explicit True
        with managed_temp_dir("reef_t20_novis_") as root:
            in_dir = root / "in"
            work_dir = root / "work"
            (in_dir / "environment").mkdir(parents=True, exist_ok=True)
            _make_png(in_dir / "diagram.png", 800, 500)
            (in_dir / "environment" / "resources.yaml").write_text(
                "tools:\n  - bash\n  - python3\n",
                encoding="utf-8",
            )
            summary = run_inspect(in_dir, work_dir)
            self.assertIs(summary["allow_text_only"], True)
            self.assertIs(summary["text_only"], True)


if __name__ == "__main__":
    unittest.main()
