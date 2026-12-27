"""Case discovery, symbol preservation and editable bilingual output."""
import sys
sys.dont_write_bytecode = True
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import measure as m
    from workflow import scratch, snapshot
finally:
    sys.path.pop(0)


class Intake(unittest.TestCase):
    def setUp(self):
        scope = scratch()
        tmp = scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.src, self.work, self.out = (tmp/name for name in ("src", "work", "out"))
        self.src.mkdir()
        self.work.mkdir()

    def cli(self, script, *options, rc=0):
        before = snapshot(self.src)
        proc = subprocess.run([sys.executable, "-B", "-S", SCRIPTS/(script+".py"), *options,
                               "--input", self.src, "--work", self.work, "--output", self.out],
                              capture_output=True)
        self.assertEqual(snapshot(self.src), before)
        self.assertEqual(proc.returncode, rc, (proc.stderr, proc.stdout))

    def test_empty_inspection_is_read_only(self):
        self.cli("measure", "inspect")
        self.assertFalse(self.out.exists())
        self.assertEqual(m.load(self.work/"lettering.starter.json")["marks"], [])
        m.save(self.out/"result.json", b"retain")
        self.cli("proofread", "inspect")
        self.assertEqual((self.out/"result.json").read_bytes(), b"retain")

    def test_language_fields_in_both_declarations(self):
        for field, value, edition in [
                ("requested_language_mode", "zh", "zh"), ("language_mode", "en_only", "en"),
                ("output_language", "zh-CN", "zh"), ("target_language", "English", "en"),
                ("edition", "en", "en"), ("allowed_languages", ["en"], "en"),
                ("language_order", ["en", "zh"], "bilingual"), ("bilingual_order", "en_first", "bilingual")]:
            for case, scope in (({field:value}, {}), ({}, {field:value})):
                with self.subTest(field=field, case=case):
                    settings = m.policy(case, scope, {}, "请修正催化剂标注和坐标轴", {})
                    self.assertEqual(settings["edition"], edition)
                    self.assertTrue(settings["locked"])
                    if edition == "bilingual":
                        self.assertEqual(settings["language_order"], ["en", "zh"])
        self.assertEqual(m.policy({}, {}, {}, "请修正下标，勿翻译成中文。", {})["edition"], "preserve")
        self.assertEqual(m.policy({"title":"按确认词表转中文"}, {"edition":"en"}, {}, "改为中文", {})["edition"], "en")
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            m.policy({"edition":"en"}, {"language_mode":"zh"}, {}, "", {})

    def test_multisection_glossary_absence_and_protection(self):
        m.save(self.src/"case.json", {"requested_language_mode":"zh"})
        m.save(self.src/"terms.json", {
            "confirmed_translations":{"Flux":"通量","Yield":{"zh":"收率"}}, "translations":[["Power","功率"]],
            "sections":[{"mapping":{"Pressure":"压力"}}, {"glossary_map":{"Feed":"进料"}},
                        {"terms":{"Rate":"速率"}}, {"entries":[{"en":"Time", "zh":"时间"}]},
                        {"glossary":[{"source_text":"Heat", "target_text":"热量"}]},
                        {"labels":{"Water":"水", "Absent":{"not_in_figure":True}}}],
            "keep_as_english":["BET","XRD"], "preserve_english":[{"term":"TOF"}],
            "do_not_translate":{"ICP":True}, "protected_terms":["GC-MS", "BET"]})
        self.cli("measure", "inspect")
        draft = m.load(self.work/"lettering.starter.json")
        self.assertEqual(len(draft["glossary"]), 9)
        self.assertEqual(draft["confirmed_count"], 2)
        self.assertEqual(draft["scenario"], "glossary_translate")
        self.assertEqual(draft["protected_terms"], ["BET","XRD","TOF","ICP","GC-MS"])
        self.assertIn({"was":"Absent","not_in_figure":True}, draft["marks"])
        # The header is sufficient to plan a raster with no site packages.
        import struct
        m.save(self.src/"original.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"+struct.pack(">II", 880, 180))
        m.save(self.work/"lettering.json", {"marks":draft["marks"]})
        self.cli("measure", "plan")
        prompt = (self.work/"edit_prompt.md").read_text(encoding="utf-8")
        digest = (self.work/"figure_digest.md").read_text(encoding="utf-8")
        for word in draft["protected_terms"]:
            self.assertIn(word, digest)
            self.assertIn(word, prompt)
        self.assertIn("9. Water -> 水", prompt)
        self.assertNotIn("Absent", prompt)
        self.assertIn("wide banner", prompt)
        with self.assertRaisesRegex(ValueError, "protected"):
            m.lettering({"was":"BET area", "print":"比表面积"}, "zh", m.glossary(self.src))

    def test_eight_confirmed_terms_and_explicit_english(self):
        words = m.Terms()
        m.parse_terms(words, {"confirmed_translations":[{"en":f"Gas {n}", "zh":f"气体 {n}"} for n in range(8)]})
        self.assertEqual(m.policy({}, {}, {}, "", words)["scenario"], "glossary_translate")
        settings = m.policy({}, {"requested_language_mode":"en"}, {}, "翻译成中文", words)
        self.assertEqual(settings["edition"], "en")
        self.assertFalse(m.draft_marks({}, {}, words, settings, "检查"))
        self.assertEqual(m.policy({}, {"edition":"bilingual"}, {}, "", {"A":"甲", "B":"乙"})["scenario"],
                         "glossary_translate")

    def test_resource_redaction_with_and_without_yaml(self):
        raw = """models:
  - name: layout-editor
    type: EDIT
    api_key_env: VendorKey
    token_var: ACCESS_TOKEN
    credential_name: TOOL_CREDENTIAL
    api_key: abcdef12
    token: \u0024{READ_TOKEN}
    password: abc12345678
    endpoint: https://example.invalid/edit?token=abcdABCD
  - {name: read-model, class: VISION, secret: literal_xyz}
env:
  - name: CLIENT_SECRET
    value: hide-me-123
  - name: EDITOR
    value: binary-tool
"""
        for loader in (m.yaml, None):
            with patch.object(m, "yaml", loader):
                text = m.redacted_yaml(raw)
            for public in ("layout-editor", "read-model", "EDIT", "VISION", "VendorKey", "ACCESS_TOKEN",
                           "TOOL_CREDENTIAL", "READ_TOKEN", "CLIENT_SECRET", "binary-tool", "example.invalid/edit"):
                self.assertIn(public, text)
            for private in ("abcdef12", "abc12345678", "abcdABCD", "literal_xyz", "hide-me-123"):
                self.assertNotIn(private, text)

    def test_ordered_bilingual_svg_from_scope_and_replay(self):
        src = ('<svg xmlns="http://www.w3.org/2000/svg" width="720" height="300">'
               '<text id="flux" x="15" y="30" fill="#214151">Flux at 320 K</text>'
               '<path id="curve" d="M0 10 L65 4"/></svg>')
        m.save(self.src/"original.svg", src.encode())
        m.save(self.src/"case.json", {"output_contract":["figure", "labels_check", "panel_count"]})
        m.save(self.src/"capability_scope.json", {"requested_language_mode":"bilingual", "language_order":["en","zh"]})
        m.save(self.src/"terms.json", {"labels":{"Flux at 320 K":"通量 320 K"}})
        self.cli("measure", "inspect")
        draft = m.load(self.work/"lettering.starter.json")
        self.assertEqual(draft["marks"][0]["tag"], "flux")
        self.assertEqual(draft["bind"]["figure"], "figure.svg")
        m.save(self.work/"lettering.json", {"route":"V", "marks":[dict(draft["marks"][0],
               **{"print":"通量 320 K Flux at 320 K"})]})
        self.cli("proofread", rc=2)
        self.assertEqual(m.load(self.out/"result.json")["needs_agent_mapping"], ["panel_count"])
        m.save(self.work/"values.json", {"panel_count":1})
        self.cli("proofread", "--finalize-values", self.work/"values.json")
        result = m.load(self.out/"result.json")
        self.assertTrue(result["contract_valid"] and result["all_present"])
        self.assertFalse(result["visual_verified"])
        svg = ET.parse(self.out/"figure.svg").getroot()
        self.assertEqual([t.text for t in svg[0]], ["Flux at 320 K", "通量 320 K"])
        self.assertEqual(svg[1].attrib, ET.fromstring(src)[1].attrib)
        self.assertEqual(svg[0].attrib, ET.fromstring(src)[0].attrib)
        self.cli("release")

    def test_formula_prompt_and_indivisible_spans(self):
        new = "CO₂ at 1.20×10⁻³ μm µA − ± ≤ °C Δ ×"
        item = {"was":"CO2 at 1.20×10^-3 μm µA − ± ≤ °C Δ ×", "print":new, "mode":"formula_fix", "tag":"math"}
        proof = {"edition":"en", "canvas":[1200,160], "art":"a", "inputs":{"a":"a"},
                 "sheet":"b", "breaks":{"math":m.lettering(item, "en")}}
        prompt = m.prompt_text(m.edit_request(proof, {"marks":[item]})).decode()
        self.assertIn(new, prompt)
        self.assertIn("micro sign", prompt)
        self.assertIn("Greek small mu", prompt)
        for token in ("(n = 6)", "p < 0.05", "1.20×10⁻³ mol L⁻¹", "CO₂", "10 mA cm⁻²"):
            text = "Surface rate "+token+" under illumination"
            lines = m.arrange(text, m.span(text)-1, [], semantic=True)
            self.assertEqual(len(lines), 2)
            self.assertTrue(any(token in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
