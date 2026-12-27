"""Offline, single-fault edits of one two-panel catalyst / XPS reaction figure."""
import sys
sys.dont_write_bytecode = True

import math
import os
import random
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
try:
    import measure as m
    import observations
    import pil_touchup as touch
    from workflow import scratch
finally:
    sys.path.pop(0)


SIZE = 960, 420
PAPER = (225, 231, 234)
BLUE = (22, 69, 112)
INK = (23, 32, 46)
BOXES = {"oxide": [44, 27, 102, 35], "other": [544, 27, 102, 35], "xps": [775, 27, 88, 35],
         "gas": [175, 27, 90, 35], "power": [292, 27, 90, 35],
         "node1": [84, 316, 124, 38], "node2": [365, 316, 124, 38],
         "threshold": [295, 138, 175, 70]}
ORIGINAL = {"oxide": "MOxs", "other": "MOxs", "xps": "XPS", "gas": "CO2", "power": "10^-3",
            "node1": "Support", "node2": "Support", "threshold": "Threshold < 12"}
CORRECT = dict(ORIGINAL, oxide="MMOs", gas="CO₂", power="10⁻³", node1="载体", node2="载体", threshold=None)


def lettering(draw, place, text, color=INK):
    """Lay out scripts explicitly so the fixture also works without a local science font."""
    x, y, _, _ = BOXES[place]
    x, y = x+8, y+6
    face = ImageFont.load_default(size=20)
    small = ImageFont.load_default(size=14)
    if text == "CO₂":
        draw.text((x, y), "CO", font=face, fill=color)
        draw.text((x+30, y+9), "2", font=small, fill=color)
    elif text in ("10⁻³", "10³"):
        draw.text((x, y), "10", font=face, fill=color)
        draw.text((x+24, y-4), "-3" if text == "10⁻³" else "3", font=small, fill=color)
    elif text == "载体":
        # Stroke outlines for the two node glyphs keep the fixture independent of CJK font files.
        strokes = [[(1,4),(11,4)],[(6,1),(6,7)],[(0,7),(20,7)],[(0,11),(12,11)],
                   [(5,8),(2,15),(12,15)],[(7,12),(7,21)],[(1,19),(12,17)],
                   [(13,0),(14,11),(16,18),(20,21),(21,17)],[(17,2),(19,4)],[(20,10),(12,21)],
                   [(29,1),(24,10)],[(27,6),(27,21)],[(30,6),(45,6)],[(37,1),(37,21)],
                   [(37,6),(33,13),(29,17)],[(37,6),(41,13),(45,17)],[(32,16),(42,16)]]
        for segment in strokes:
            draw.line([(x+30+a, y+2+b) for a,b in segment], fill=color, width=2)
    elif text:
        draw.text((x, y), text, font=face, fill=color)


def chart(labels, arrow_shift=0):
    image = Image.new("RGB", SIZE, PAPER)
    draw = ImageDraw.Draw(image)
    for x in (30, 520):
        draw.line([(x, 84), (x, 270), (x+400, 270)], fill=INK, width=4)
        for t in range(0, 191, 20):
            draw.line((x-9, 270-t, x, 270-t), fill=INK, width=3)
        for t in range(0, 401, 40):
            draw.line((x+t, 270, x+t, 281), fill=INK, width=3)
        for pos, color in ((123, BLUE), (187, (158, 60, 35))):
            points = [(x+i, round(246-139*math.exp(-((i-pos)/34)**2))) for i in range(4, 397)]
            draw.polygon([(x+4, 246), *points, (x+396, 246)], fill=(147, 175, 196) if color == BLUE else (194, 151, 133))
            draw.line(points, fill=color, width=6)
    draw.line([(258, 203), (350, 192), (491, 183)], fill=BLUE, width=3)
    for x in (76, 357):
        draw.rounded_rectangle((x, 308, x+139, 361), radius=7, outline=BLUE, width=3)
    y = 335+arrow_shift
    draw.line((253, y, 304, y), fill=INK, width=2)
    draw.polygon([(304, y-5), (316, y), (304, y+5)], fill=INK)
    for tag, value in labels.items():
        lettering(draw, tag, value, BLUE if tag == "oxide" else INK)
    return image


def shifted_noisy(image, offset):
    """Shift all marks and background together, then add independent bounded RGB noise."""
    shifted = ImageChops.offset(image, offset, offset)
    rng = random.Random(100+offset)
    noisy = bytes(max(0, min(255, value+rng.randrange(-18, 19))) for value in shifted.tobytes())
    return Image.frombytes("RGB", image.size, noisy)


class CatalystFaults(unittest.TestCase):
    def setUp(self):
        pool = scratch(dir=ROOT, prefix="catalyst-")
        root = pool.__enter__()
        self.addCleanup(pool.__exit__, None, None, None)
        self.src, self.work, self.out = [root/name for name in ("in", "work", "out")]
        self.src.mkdir()
        self.work.mkdir()
        self.case = {"case_id":"oxide-XPS", "target_language":"zh", "output_contract":{
            "required_files":["figure.png","labels_check.json"],
            "allowed_files":["result.json", "figure.png", "labels_check.json"]}}
        m.save(self.src/"case.json", self.case)
        m.save(self.src/"terms.json", {"keep_as_english":["MOxs","XPS"],
                                      "confirmed_translations":{"Support":"载体", "Zeolite":"沸石"}})
        marks = []
        for tag, value in CORRECT.items():
            item = dict(tag=tag, was=ORIGINAL[tag], box=BOXES[tag])
            if tag == "xps":
                item["action"] = "retain"
            else:
                item["print"] = value
            if tag in ("gas", "power"):
                item["mode"] = "formula_fix"
            if tag == "oxide":
                item.update(panel="A", override_protected=True)
            marks.append(item)
        marks.append({"was":"Zeolite", "not_in_figure":True})
        self.plan = {"route":"G", "scenario":"targeted_typo", "marks":marks}
        m.save(self.work/"lettering.json", self.plan)
        self.source = chart(ORIGINAL)
        self.source.save(self.src/"original.png")
        self.clean = chart(CORRECT)

    def cli(self, *flags, tool="proofread.py", code=0):
        job = subprocess.run([sys.executable, "-B", ROOT/"scripts"/tool, "-i", self.src, "-w", self.work,
                              "-o", self.out, *flags], env=dict(os.environ, PATH=""), capture_output=True)
        self.assertEqual(job.returncode, code, (job.stdout, job.stderr))
        if code == 2 or "--audit-only" in flags or tool == "measure.py":
            return
        result = m.load(self.out/"result.json")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"figure.png", "result.json", "labels_check.json"})
        self.assertTrue(result["contract_valid"] and result["all_present"])
        self.check = m.load(self.out/"labels_check.json")
        self.assertEqual(self.check["digest"], m.stamp(self.out/"figure.png"))
        self.assertEqual(self.check["blocking_defects"], result["blocking_defects"])
        return result

    def deliver(self, image, *flags, read=None, omit=False):
        image.save(self.work/"candidate.png")
        if omit:
            (self.work/"observations.json").unlink(missing_ok=True)
            return self.cli("--native-edit", *flags)
        rows = []
        for tag, text in (read or CORRECT).items():
            row = {"tag":tag, "via":"human"}
            if tag == "threshold":
                row["erased"] = text is None
                if text is not None:
                    row["observed_text"] = text
            else:
                row["observed_text"] = text
            rows.append(row)
        m.save(self.work/"observations.json", {"canvas_review":"human", "readings":rows})
        return self.cli("--native-edit", "--attest", *flags)

    def pending(self, result, *codes):
        self.assertEqual(result["status"], "needs_review", result)
        self.assertFalse(result["all_verified"] or result["visual_verified"])
        self.assertTrue(result["uncertainty"])
        for code in codes:
            self.assertIn(code, result["blocking_defects"])
            self.assertIn(code, str(self.check["discrepancies"]))
            self.assertIn(code, str(result["uncertainty"]))

    def passed(self, result):
        self.assertEqual(result["blocking_defects"], [], result["metrics"]["pixel_defects"])
        self.assertEqual(result["status"], "completed", result["uncertainty"])
        self.assertTrue(result["all_verified"] and result["visual_verified"])
        self.assertEqual(result["verified_count"], len(CORRECT))

    def test_clean_control_scoped_override_and_blank_template(self):
        self.clean.save(self.work/"candidate.png")
        self.cli("--inspect", tool="measure.py")
        self.assertTrue(m.load(self.work/"inventory.json")["wide_banner"])
        self.cli("-p", tool="measure.py")
        self.cli("--native-edit", "--audit-only")
        plan = m.load(self.work/"proof.json")
        self.assertEqual(plan["scoped_overrides"], {"oxide":["MOxs"]})
        self.assertEqual(plan["breaks"]["xps"]["action"], "retain")
        self.assertEqual(plan["breaks"]["other"]["action"], "retain")
        request = m.load(self.work/"edit_request.json")
        self.assertEqual({r["tag"] for r in request["replacements"]}, set(CORRECT)-{"xps","other"})
        prompt = (self.work/"edit_prompt.txt").read_text(encoding="utf-8")
        self.assertIn("keep_as_english (except explicitly targeted [oxide]", prompt)
        self.assertIn("every other occurrence of “MOxs” pixel-identical", prompt)
        self.assertNotIn("Zeolite", prompt)
        audit = m.load(self.work/"pixel_audit.json")
        self.assertEqual(audit["metrics"]["grid_size"], [96,42])
        self.assertEqual(audit["metrics"]["margin_strips"], ["margin-left.png","margin-right.png"])
        for margin in audit["metrics"]["margin_strips"]:
            with Image.open(self.work/"audit_strips"/margin) as image:
                self.assertEqual(image.size, (288,2522))
        with Image.open(next((self.work/"audit_strips").glob("strip-*-27-44.png"))) as strip:
            self.assertEqual(strip.size, ((102+24)*3, (35+24)*6+2))
        views = self.work/"review-3x"
        index = m.load(views/"index.json")
        with Image.open(views/index["views"]["oxide"]["file"]) as crop:
            self.assertEqual(crop.size, (102*3,35*3))
        template = m.load(self.work/"observations.template.json")
        self.assertEqual(template["digest"], audit["delivery_digest"])
        self.assertEqual(template["zoom_digest"], m.stamp(views/"index.json"))
        self.assertEqual((template["edition"], template["canvas_review"]), ("zh","vlm"))
        self.assertEqual([r["tag"] for r in template["readings"]], list(CORRECT))
        for row in template["readings"]:
            tag = row["tag"]
            key = "erased" if tag == "threshold" else "observed_text"
            self.assertEqual(row, {"tag":tag, "via":"vlm", "action":plan["breaks"][tag]["action"], key:None})
            row[key] = True if key == "erased" else CORRECT[tag]
        m.save(self.work/"observations.json", template)
        self.passed(self.cli("--native-edit", "--attest"))
        self.assertEqual(self.check["not_in_figure"], ["Zeolite"])
        self.assertEqual(self.check["native_edit"]["attested_sha256"], template["digest"])
        self.passed(self.cli(tool="release.py"))

    def test_override_must_be_authorized_and_anchored(self):
        mark = self.plan["marks"][0]
        mark["override_protected"] = False
        m.save(self.work/"lettering.json", self.plan)
        self.cli("-p", tool="measure.py", code=2)
        mark["override_protected"] = True
        del mark["panel"], mark["box"]
        m.save(self.work/"lettering.json", self.plan)
        self.cli("-p", tool="measure.py", code=2)
        self.assertIn("Anchor", str(m.load(self.out/"result.json")["uncertainty"]))

    def test_wrong_occurrence_is_not_a_successful_correction(self):
        trial = chart(dict(CORRECT, oxide="MOxs", other="MMOs"))
        result = self.deliver(trial)
        self.pending(result, "NO_VISIBLE_CHANGE", "EXTERIOR_DRIFT")
        self.assertEqual(self.check["labels"][0]["issue"], "NO_VISIBLE_CHANGE")

    def test_missed_node_hallucinated_glossary_and_mutated_xps(self):
        self.pending(self.deliver(chart(dict(CORRECT, node2="Support"))), "NO_VISIBLE_CHANGE")
        hallucination = self.clean.copy()
        ImageDraw.Draw(hallucination).text((625, 319), "Zeolite", fill=INK, font=ImageFont.load_default(size=21))
        self.pending(self.deliver(hallucination), "EXTERIOR_DRIFT")
        self.pending(self.deliver(chart(dict(CORRECT, xps="XRD"))), "RETAINED_LABEL_MUTATED")

    def test_formula_readback_and_missing_observations(self):
        for tag, damaged in (("power", "10³"), ("power", "10-3"), ("gas", "CO2")):
            with self.subTest(damaged=damaged):
                actual = dict(CORRECT, **{tag:damaged})
                self.pending(self.deliver(chart(actual), read=actual))
                check = next(c for c in self.check["labels"] if c["tag"] == tag)
                self.assertEqual(check["actual_text"], damaged)
                self.assertEqual(check["issue"], "HUMAN_READBACK_DISCREPANCY")
        result = self.deliver(self.clean, omit=True)
        self.pending(result)
        self.assertEqual(result["verified_count"], 0)
        for check in self.check["checks"]:
            self.assertEqual(check["planned_text"], CORRECT[check["tag"]] or "")
            self.assertIsNone(check["actual_text"])
            self.assertIsNone(check["observed_text"])
            self.assertFalse(check["verified"])
            self.assertEqual((check["actual_text_source"], check["status"], check["issue"]),
                             ("unobserved", "unverified", "MISSING_READBACK"))

    def test_ghost_cut_and_denied_erasure(self):
        ghost = self.clean.copy()
        lettering(ImageDraw.Draw(ghost), "threshold", ORIGINAL["threshold"], tuple(c-40 for c in PAPER))
        self.pending(self.deliver(ghost), "RESIDUAL_ERASE_INK")
        cut = self.clean.copy()
        cut.paste(PAPER, touch.box_edges(BOXES["threshold"], SIZE))
        self.pending(self.deliver(cut), "ERASE_CUT_LINE")
        self.pending(self.deliver(self.clean, read=dict(CORRECT, threshold="")))
        self.assertIn("UNCONFIRMED_ERASURE", str(self.check["discrepancies"]))

    def test_shifted_arrow_with_high_global_correlation(self):
        result = self.deliver(chart(CORRECT, arrow_shift=6))
        self.assertGreater(result["metrics"]["grid_corr"], .99)
        self.pending(result, "EXTERIOR_DRIFT")

    def test_direct_whole_canvas_jitter_noise_and_tint(self):
        for offset in (1, -2):
            with self.subTest(offset=offset):
                edited = shifted_noisy(self.clean, offset)
                for tag in ("threshold", "xps"):
                    edges = touch.box_edges(BOXES[tag], SIZE)
                    self.assertNotEqual(edited.crop(edges).tobytes(), self.clean.crop(edges).tobytes())
                result = self.deliver(edited)
                self.assertFalse(result["metrics"]["strict_exterior"])
                self.passed(result)
        self.passed(self.deliver(self.clean.point(lambda v: v+20)))

    def test_strict_retained_tint_and_candidate_only_review(self):
        trial = self.clean.copy()
        edges = touch.box_edges(BOXES["xps"], SIZE)
        trial.paste(trial.crop(edges).point(lambda v: v+15), edges)
        self.passed(self.deliver(trial))
        result = self.deliver(trial, "--local-composite")
        self.assertTrue(result["metrics"]["strict_exterior"])
        self.pending(result, "RETAINED_LABEL_MUTATED", "EXTERIOR_DRIFT")
        raw = self.clean.point(lambda v:v-3)
        raw.save(self.work/"candidate.png")
        self.cli("--native-edit", "--local-composite", "--audit-only")
        audit = m.load(self.work/"pixel_audit.json")
        self.assertNotEqual(audit["digest"], audit["delivery_digest"])
        data = m.load(self.work/"observations.json")
        for key in ("digest", "candidate_sha256"):
            m.save(self.work/"observations.json", dict(data, **{key:audit["digest"]}))
            result = self.cli("--native-edit", "--local-composite", "--attest")
            self.pending(result)
            self.assertIn("CANDIDATE_ONLY_REVIEW", str(result["warnings"]))
            self.assertIn("STALE_READBACK", str(result["warnings"]))
        m.save(self.work/"observations.json", data)
        self.passed(self.cli("--native-edit", "--local-composite", "--attest"))
        self.assertEqual(self.check["native_edit"]["attested_sha256"], audit["delivery_digest"])

    def test_clean_plate_overlapping_erase_area_cannot_recolor_xps(self):
        # One overly broad clean region would admit a tinted patch over the protected term.
        m.save(self.src/"case.json", dict(self.case, target_language="en"))
        oxide = dict(self.plan["marks"][0], erase=[44, 27, 819, 35])
        m.save(self.work/"lettering.json", {"marks":[oxide, self.plan["marks"][2]]})
        plate = self.source.copy()
        plate.paste(PAPER, touch.box_edges(BOXES["oxide"], SIZE))
        edges = touch.box_edges(BOXES["xps"], SIZE)
        plate.paste(plate.crop(edges).point(lambda v:v+15), edges)
        plate.save(self.work/"clean.png")
        m.save(self.work/"observations.json", {"canvas_review":"human", "readings":[
            {"tag":"xps","observed_text":"XPS"}, {"tag":"oxide","observed_text":"MMOs"}]})
        result = self.cli("--clean", "--attest")
        self.assertTrue(result["metrics"]["strict_exterior"])
        self.assertEqual(result["native_edit"]["mode"], "clean")
        self.pending(result, "RETAINED_LABEL_MUTATED", "EXTERIOR_DRIFT")

    def test_colored_ink_sampling_and_fallback_faces(self):
        image = self.source.copy()
        edges = touch.box_edges(BOXES["oxide"], SIZE)
        image.paste(PAPER, edges)
        # Use enough solid lettering to make the foreground median independent of hinting.
        src = image.copy()
        ImageDraw.Draw(src).text((50, 31), "MOxs", font=ImageFont.load_default(size=26), fill=BLUE, stroke_width=1)
        src.save(self.src/"original.png")
        mark = self.plan["marks"][0]
        for override, rules, expected in (({}, {}, BLUE), ({}, {"color":"#881122"}, (136,17,34)),
                                          ({"color":[16,40,60]}, {"color":"red"}, (16,40,60))):
            actual, _, _ = touch.locked_plate(self.src/"original.png", image, [dict(mark, **override)], self.work, rules)
            self.assertIn(expected, {color for _, color in actual.crop(edges).getcolors(5000)})
        with patch.object(touch, "font_path", return_value=True), \
                patch.object(touch, "approved_font", side_effect=[OSError("missing"), ("face","family")]) as load:
            faces = touch.faces_for(self.work, {"fallback_fonts":["bad.ttf","ok.ttf","ok.ttf"]}, 15, {}, "XPS")
            self.assertEqual(next(faces), ("face","family"))
            self.assertEqual(load.call_count, 2)
            with patch.object(touch, "font_path", return_value=None):
                self.assertEqual(list(faces), [])
            self.assertEqual(load.call_count, 2)

    def test_literal_retain_and_contradictory_erasure(self):
        design = {"breaks":{"xps":{"lines":["XPS"],"action":"retain"}, "old":{"lines":[],"action":"delete"}}}
        for text, erased in ((" XPS", False), ("XPS", True)):
            record = {"observation_review":{"flags":{}}, "readings":[
                {"tag":"xps","via":"vlm","observed_text":text,"erased":erased},
                {"tag":"old","via":"human","erased":True,"observed_text":"< 12"}]}
            self.assertEqual(observations.issues(record, design),
                             {"xps":"VLM_READBACK_DISCREPANCY", "old":"UNCONFIRMED_ERASURE"})

    def test_pending_mapping_and_hard_failure_rollback(self):
        self.case["output_contract"]["required_fields"] = ["panel_count", "visual_verified", "all_verified"]
        m.save(self.src/"case.json", self.case)
        self.clean.save(self.work/"candidate.png")
        self.cli("--native-edit", code=2)
        self.assertEqual(m.load(self.out/"result.json")["needs_agent_mapping"], ["panel_count"])
        values = self.work/"values.json"
        before = m.stamp(self.out/"result.json")
        m.save(values, {"panel_count":2, "visual_verified":True, "all_verified":True})
        self.cli("--finalize-values", values, code=2)
        self.assertEqual(m.stamp(self.out/"result.json"), before)
        m.save(values, {"panel_count":2})
        result = self.cli("--finalize-values", values)
        self.pending(result)
        self.assertEqual(result["panel_count"], 2)
        saved = {name:m.stamp(self.out/name) for name in ("figure.png", "labels_check.json")}
        (self.work/"candidate.png").write_bytes(b"invalid PNG")
        self.cli("--native-edit", code=2)
        self.assertEqual(m.load(self.out/"result.json")["status"], "partial")
        self.assertEqual(saved, {name:m.stamp(self.out/name) for name in saved})


if __name__ == "__main__":
    unittest.main()
