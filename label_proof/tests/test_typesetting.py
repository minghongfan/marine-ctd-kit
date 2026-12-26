import sys; sys.dont_write_bytecode = True
import unittest
import xml.etree.ElementTree as ET
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import measure as m
    import proofread as p
except ImportError as exc:
    raise RuntimeError("Both label-proof scripts are required") from exc
finally:
    sys.path.pop(0)


class Typography(unittest.TestCase):
    def test_only_harmless_equivalences(self):
        expected = "CO₂ at −6 μA and 18 ℃"
        proof = {"edition": "en", "breaks": {"current": {"lines": [expected]}}}
        reading = {"tag": "current", "via": "vlm", "observed_text": "CO₂ at −6 μA and 18 °C"}
        record = {"digest": "sample", "edition": "en", "canvas_review": "vlm", "readings": [reading]}
        p.readings(record, proof, "sample")
        for wrong in ("CO2", "Co₂", "CO²", "CO₃"):
            reading["observed_text"] = expected.replace("CO₂", wrong)
            with self.assertRaises(ValueError):
                p.readings(record, proof, "sample")

    def test_confusable_code_points_do_not_match_target_readings(self):
        for left, right in (("µ", "μ"), ("−", "-"), ("′", "'"), ("×", "x")):
            for target, wrong in ((left, right), (right, left)):
                with self.subTest(target=target, wrong=wrong):
                    self.assertNotEqual(m.canonical(target), m.canonical(wrong))
                    proof = {"route":"G", "edition":"en", "breaks":{"axis":{"lines":["A "+target+" B"]}}}
                    row = {"tag":"axis", "via":"human", "observed_text":"A "+wrong+" B"}
                    record = {"digest":"signed", "edition":"en", "canvas_review":"human", "readings":[row]}
                    with self.assertRaisesRegex(ValueError, "Spelling"):
                        p.readings(record, proof, "signed")
                    record["canvas_review"] = row["via"] = "ocr"
                    with self.assertRaisesRegex(ValueError, "Spelling"):
                        p.readings(record, proof, "signed")
                    record["canvas_review"] = row["via"] = "vlm"
                    self.assertEqual(p.readings(record, proof, "signed"), ["axis"])
                    row["observed_text"] = "A "+target+" B"
                    self.assertEqual(p.readings(record, proof, "signed"), [])

    def test_protected_science_survives_planning(self):
        for condition in ("320 K", "n = 6.", "pH 7.4.", "10 mA cm⁻²", "30 min",
                          "8.1 ± 0.5 %", "R² = 0.98", "9 LMH/bar", "CO₂", "100 rpm", "η", "α", "Δ"):
            with self.subTest(condition=condition), self.assertRaises(ValueError):
                m.lettering({"was": "Ni yield " + condition, "print": "Ni yield"}, "en")
        with self.assertRaises(ValueError):
            m.lettering({"was": "Ni 320 K vs Pt 320 K", "print": "Ni vs Pt 320 K"}, "en")
        for clause in ("pH 7.4", "n = 6"):
            with self.assertRaises(ValueError):
                m.lettering({"was": "\u94dc" + clause, "print": "\u94dc"}, "zh")

    def test_wrap_and_width(self):
        fitted = m.lettering({"was": "Flux", "print": "\u901a\u91cf Flux", "limit": 4}, "bilingual")
        self.assertEqual(fitted, {"lines": ["\u901a\u91cf", "Flux"], "width_ratio": 2.25})
        self.assertEqual(m.arrange("CO₂ rate at 320 K", 9, []), ["CO₂ rate", "at 320 K"])
        self.assertEqual(m.arrange("\u819c\u901a\u91cf\u6d4b\u8bd5", 6, []), ["\u819c\u901a", "\u91cf\u6d4b\u8bd5"])
        for text, limit in (("FE n = 6.", 4), ("pH 7.4", 3), ("320 K", 4),
                            ("XPS Ni 2p", 6), ("5 ± 1 mV", 5)):
            with self.subTest(text=text), self.assertRaises(ValueError):
                m.arrange(text, limit, ["XPS Ni 2p"] if text.startswith("XPS") else [])

    def test_only_the_requested_edition(self):
        for edition, text in (("en", "\u9009\u62e9\u6027"), ("preserve", "\u9009\u62e9\u6027"), ("zh", "Selectivity"),
                              ("bilingual", "Selectivity"), ("bilingual", "\u9009\u62e9\u6027")):
            with self.subTest(edition=edition, text=text), self.assertRaises(ValueError):
                m.lettering({"was": "Selectivity", "print": text}, edition)
        self.assertEqual(m.lettering({"was": "CO2", "print": "CO₂"}, "zh")["lines"], ["CO₂"])


class VectorCase(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        temp = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        base = temp
        self.args = Namespace(i=base / "materials", w=base / "layout")
        self.args.i.mkdir()
        self.args.w.mkdir()
        self.src = self.args.i / "original.svg"
        self.art = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 90">'
                    '<path id="trace" d="M0 80 L100 14" stroke="#146083"/>'
                    '<text x="6" y="20" id="flux" font-size="12">Flux</text>'
                    '<text id="guide">Cu guide</text><text id="scale">LMH/bar</text></svg>')
        self.src.write_bytes(self.art.encode())
        m.save(self.args.i / "case.json", {"case_id": "membrane-04"})
        m.save(self.args.i / "font_rules.json", {"minimum_px": 11})
        (self.args.i / "task.md").write_bytes("\u4fee\u6b63\u901a\u91cf\uff0c\u79fb\u9664\u94dc\u6807\u7ebf\u3002".encode())
        self.scope = self.args.i / "capability_scope.json"
        m.save(self.scope, {"target_language": "bilingual"})
        self.terms = self.args.i / "terms.json"
        m.save(self.terms, {"Flux": "\u901a\u91cf"})
        self.spec = {"route": "V", "marks": [
            {"tag": "flux", "was": "Flux", "print": "\u901a\u91cf Flux", "limit": 4},
            {"tag": "guide", "was": "Cu guide", "print": None}]}

    def compile_sheet(self):
        m.save(self.args.w / "lettering.json", self.spec)
        return m.prepare(self.args, *m.inventory(self.args.i, {}))

    def test_preserve_trace_and_font(self):
        proof, _, data = self.compile_sheet()
        self.assertEqual(proof["canvas"], [180, 90])
        tree = ET.fromstring(data)
        original = ET.parse(self.src).getroot()
        self.assertEqual(tree[0].attrib, original[0].attrib)
        self.assertEqual(tree[1].attrib, original[1].attrib)
        self.assertEqual([line.text for line in tree[1]], ["\u901a\u91cf", "Flux"])
        self.assertEqual([node.get("id") for node in tree], ["trace", "flux", "scale"])
        self.assertEqual(tree[2].text, "LMH/bar")
        self.assertEqual(self.src.read_bytes(), self.art.encode())
        self.assertEqual(self.compile_sheet()[2], data)

    def test_missing_mapping_and_wrong_label(self):
        for glossary in ({"Flux": "\u900f\u8fc7\u7387"}, {"Flux": "\u901a\u91cf", "Retention": "\u622a\u7559\u7387"}):
            m.save(self.terms, glossary)
            with self.assertRaises(ValueError):
                self.compile_sheet()
        self.terms.unlink()
        self.spec["marks"][0]["was"] = "XRD"
        with self.assertRaises(ValueError):
            self.compile_sheet()

    def test_no_unrequested_translation_or_surviving_han(self):
        self.spec.update(edition="zh", directive="\u4fee\u6b63\u901a\u91cf")
        self.spec["marks"][0]["print"] = "\u901a\u91cf"
        for policy in ({"target_language": "en"}, {}):
            m.save(self.scope, policy)
            with self.assertRaises(ValueError):
                self.compile_sheet()
        m.save(self.scope, {"target_language": "en"})
        self.spec["edition"] = "en"
        self.spec["marks"][0]["print"] = "Rate"
        self.src.write_bytes(self.art.replace("LMH/bar", "\u819c\u901a\u91cf").encode())
        with self.assertRaises(ValueError):
            self.compile_sheet()

    def test_explicit_task_language_when_scope_silent(self):
        m.save(self.scope, {})
        directive = "Use Chinese labels"
        (self.args.i / "task.md").write_bytes(directive.encode())
        self.spec.update(edition="zh", directive=directive)
        self.spec["marks"][0]["print"] = "\u901a\u91cf"
        self.assertEqual(self.compile_sheet()[0]["edition"], "zh")
