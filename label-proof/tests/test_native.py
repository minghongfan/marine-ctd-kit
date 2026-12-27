import sys; sys.dont_write_bytecode = True
import subprocess
import os
from argparse import Namespace
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise RuntimeError("Install Pillow to test indexed PNG and JPEG") from exc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    import proofread as p
    import measure as m
finally:
    sys.path.pop(0)


class NativeReader(unittest.TestCase):
    def test_rgb_equivalence_and_real_jpeg(self):
        with case_scratch() as tmp:
            folder = Path(tmp)
            base = Image.new("RGB", (200, 100), "white")
            ImageDraw.Draw(base).rectangle((15, 20, 150, 60), fill="black")
            base.save(folder/"baseline.png")
            reference = p.pixels(folder/"baseline.png", [200, 100])
            for mode in ("RGBA", "L", "P", "LA"):
                variant = base.convert(mode)
                if mode == "P":
                    variant.info["transparency"] = variant.getpixel((0, 0))
                variant.save(folder/"test.png")
                self.assertEqual(p.pixels(folder/"test.png", [200, 100]), reference)
            base.save(folder/"original.jpg", quality=95)
            self.assertEqual(m.artwork(folder, "G")[1], [200, 100])
            p.model_fidelity(reference, p.pixels(folder/"original.jpg", [200, 100]), [])

    def test_five_percent_resize_and_wrong_aspect(self):
        with case_scratch() as tmp:
            f = Path(tmp)/"chart.png"
            base = Image.new("RGB", (200, 100), "white")
            ImageDraw.Draw(base).line((10, 10, 180, 50), fill="black", width=5)
            base.save(f)
            ref = p.pixels(f, [200, 100])
            for size in ((190, 95), (210, 105), (212,106), (400,200)):
                notes = []
                base.resize(size).save(f)
                result = p.pixels(f, [200, 100], resize=True, notes=notes)
                self.assertIn("bilinear", notes[0])
                p.model_fidelity(ref, result, [])
                with self.assertRaises(ValueError):
                    p.pixels(f, [200, 100])
            base.resize((210, 100)).save(f)
            self.assertEqual(len(p.pixels(f, [200, 100], resize=True)[1]), 100)
            for size in ((210, 99), (212, 100)):
                base.resize(size).save(f)
                with self.assertRaises(ValueError):
                    p.pixels(f, [200, 100], resize=True)

    def test_prompt_modes_and_qualifier_lock(self):
        marks = [{"tag": str(i), "was": "CO2", "print": "CO₂", "mode": kind}
                 for i, kind in enumerate(("typo", "translation", "formula", "layout"))]
        proof = dict(art="a.png", edition="en", sheet="abc", inputs={"a.png":"xyz"}, canvas=[300,200],
                     breaks={item["tag"]: {"lines":["CO₂"]} for item in marks})
        request = m.edit_request(proof, {"marks":marks})
        self.assertEqual(len({item["rule"] for item in request["replacements"]}), 4)
        self.assertIn("locked to en", request["instructions"])
        for text in ("dry rate", "rate ≤ 25", "initial rate", "rate after exposure"):
            with self.assertRaises(ValueError):
                m.lettering(dict(was=text, **{"print":"rate 25"}), "en")
        with self.assertRaises(ValueError):
            m.lettering({"was":"Ni foam rate", "print":"rate", "qualifiers":["Ni foam"]}, "en")


class NativeWorkflow(unittest.TestCase):
    def setUp(self):
        _scope = case_scratch()
        scratch = _scope.__enter__()
        self.addCleanup(_scope.__exit__, None, None, None)
        self.src, self.work, self.out = [scratch/name for name in ("input","work","out")]
        self.src.mkdir()
        self.work.mkdir()
        self.case = {"case_id":"Ni-012","target_language":"en", "output_contract":{
            "figure":{"value":"/app/output/rate.png"}, "labels_check":{"value":"labels_check.json"}}}
        m.save(self.src/"case.json", self.case)
        m.save(self.src/"capability_scope.json", {})
        m.save(self.src/"font_rules.json", {"minimum_px":9})
        (self.src/"task.md").write_bytes(b"Correct Rate, retaining 320 K.")
        self.plan = {"route":"G","scenario":"targeted_typo","marks":[
            {"tag":"rate","was":"Rtae at 320 K","print":"Rate at 320 K"}]}
        m.save(self.work/"lettering.json", self.plan)
        for path, label in ((self.src/"original.png","Rtae at 320 K"), (self.work/"edited.png","Rate at 320 K")):
            chart = Image.new("RGB",(420,200),"white")
            ink = ImageDraw.Draw(chart)
            ink.line([(18,165),(105,122),(235,87),(390,61)],width=5,fill="#106076")
            ink.text((35,18),label,fill="black")
            chart.save(path)
        self.record = {"digest":m.stamp(self.work/"edited.png"),"edition":"en","canvas_review":"human",
                       "readings":[{"tag":"rate","via":"human","observed_text":"Rate at 320 K"}]}
        m.save(self.work/"observations.json", self.record)

    def invoke(self, *args, want=0, tool="proofread.py"):
        path = Path(__file__).resolve().parents[1]/"scripts"/tool
        cmd = [sys.executable,"-B",path,"-i",self.src,"-w",self.work,"-o",self.out,*args]
        run = subprocess.run(cmd, capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(run.returncode, want, (cmd,run.stdout,run.stderr))

    def test_inspection_does_not_create_or_modify_output(self):
        (self.src/"environment").mkdir()
        (self.src/"environment/resources.yaml").write_bytes(
            b"model_env: FIGURE_EDITOR\ntools: [image_gen]\nregion: local\n"
            b"api_Key: hidden-a\nTOKEN: hidden-b\nsecret: |\n  hidden-c\n"
            b"env:\n  - name: API_KEY\n    value: hidden-d\n  - name: REGION\n    value: east\nformat: PNG\n"
            b"auth:\n  name: API_TOKEN\n  value: hidden-e\nsecret_list:\n- hidden-f\ncolor: RGB\n")
        (self.src/"terms.csv").write_bytes(b"from,to\nReactant,Feed\n")
        self.invoke("--inspect", tool="measure.py")
        self.assertFalse(self.out.exists())
        self.assertEqual(m.load(self.work/"lettering.starter.json")["marks"], [])
        self.assertEqual(m.load(self.work/"inventory.json")["glossary_size"], 1)
        for name in ("figure_digest.md", "lettering_digest.md"):
            digest = (self.work/name).read_text(encoding="utf8")
            for public in ("resources.yaml", "FIGURE_EDITOR", "tools: [image_gen]", "region: local",
                           "format: PNG", "value: east", "color: RGB"):
                self.assertIn(public, digest)
            self.assertNotRegex(digest, r"(?i)hidden-")
            self.assertIn("API_KEY", digest)
            self.assertIn("API_TOKEN", digest)
        self.out.mkdir()
        (self.out/"result.json").write_bytes(b"original")
        (self.src/"case.json").unlink()
        self.invoke("--inspect")
        self.assertTrue(m.load(self.work/"inventory.json")["warnings"])
        self.assertEqual((self.out/"result.json").read_bytes(), b"original")

    def test_read_only_audit_repair_prompt_and_tiles(self):
        self.invoke("--audit-only")
        self.assertFalse(self.out.exists())
        result = m.load(self.work/"pixel_audit.json")
        self.assertTrue(result["ok"])
        self.assertEqual(len(list((self.work/"tiles").glob("*.png"))),4)
        self.assertTrue((self.work/"diff_heatmap.png").is_file())
        self.assertTrue(list((self.work/"strips-3x").glob("*.png")))
        self.invoke("--repair-prompt","Keep the Ni rate axis intact","--round","3")
        self.assertEqual(m.load(self.work/"repair_request.json")["round"], 3)
        self.invoke("--grid")
        self.assertTrue((self.work/"grid.png").is_file())
        with Image.open(self.work/"edited.png") as image:
            changed = image.copy()
        ImageDraw.Draw(changed).rectangle((100,0,108,1), fill="black")
        changed.save(self.work/"edited.png")
        self.invoke("--audit-only")
        self.assertIn("top", m.load(self.work/"pixel_audit.json")["metrics"]["edge_clip_2px"])
        self.assertFalse(self.out.exists())

    def test_attest_native_contract_and_rerun(self):
        for _ in range(2):
            self.invoke("--native-edit","--attest")
            result = m.load(self.out/"result.json")
            self.assertEqual(result["status"],"completed")
            self.assertTrue(result["visual_verified"])
            self.assertEqual(result["figure"],"/app/output/rate.png")
            self.assertEqual({p.name for p in self.out.iterdir()}, {"rate.png","labels_check.json","result.json"})
            self.assertTrue((self.work/"evidence/reproduce.py").is_file())
        target = self.work.parent/"replayed"
        rerun = [sys.executable,"-B",self.work/"evidence/reproduce.py","-i",self.src,"-o",target,
                 "--evidence",self.out]
        for _ in range(2):
            subprocess.run(rerun, check=True, capture_output=True)
        self.assertEqual(m.stamp(target/"rate.png"),self.record["digest"])

    def test_text_only_scoped_verdict_and_explicit_prohibition(self):
        (self.work/"observations.json").unlink()
        m.save(self.src/"capability_scope.json", {"tools":["read_image"],"allow_text_only":False})
        self.invoke("--native-edit","--text-only")
        pending = m.load(self.out/"result.json")
        self.assertIn("Visual review is required", str(pending["warnings"]))
        self.assertFalse(pending["all_verified"])
        self.assertEqual(pending["status"], "needs_review")
        self.assertTrue(pending["all_present"])
        m.save(self.src/"capability_scope.json", {"visual_review":{"enabled":False}})
        self.invoke("-p", tool="measure.py")
        self.invoke("--native-edit","--text-only")
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"],"completed")
        self.assertFalse(result["visual_verified"])
        self.assertNotIn("UNVERIFIABLE_BITMAP_OCR", str(result))
        evidence = m.load(self.out/"labels_check.json")
        self.assertEqual(evidence["readings"], [])
        self.assertEqual((evidence["verified_count"], evidence["total_labels"]), (1,1))
        self.assertTrue(evidence["all_verified"])
        self.assertEqual(evidence["labels"], evidence["checks"])
        check = evidence["checks"][0]
        self.assertIsNone(check["issue"])
        self.assertEqual(check["status"], "passed")
        self.assertEqual(check["planned_text"], "Rate at 320 K")
        self.assertIsNone(check["actual_text"])
        self.assertEqual(check["actual_text_source"], "semantic_plan")
        self.assertIsNone(check["observed_text"])
        self.assertFalse(evidence["visual_verified"])
        self.assertNotIn("UNVERIFIABLE_BITMAP_OCR", str(evidence))
        self.assertEqual(m.load(self.work/"ocr_review.json")["diagnostic"], "UNVERIFIABLE_BITMAP_OCR")
        self.invoke()
        self.invoke("--native-edit","--attest")
        self.assertIn("No observation file", str(m.load(self.out/"result.json")["warnings"]))

    def test_permission_is_independent_of_installed_tools_and_yaml_library(self):
        scope = self.src/"capability_scope.json"
        with patch.object(m, "resource_documents", return_value=[]):
            self.assertTrue(m.text_only_permission(self.src, {}))
            scope.unlink()
            self.assertTrue(m.text_only_permission(self.src, {}))
        for parser in (m.yaml, None):
            for name in ("image_edit", "edit_image", "imagegen", "image_gen"):
                raw = f"tools:\n  - name: {name}\n    enabled: true\n    description: vision\n"
                with self.subTest(editor=name, parser=bool(parser)), patch.object(m, "yaml", parser), \
                        patch.object(m, "resource_documents", return_value=[(None, raw)]):
                    self.assertTrue(m.text_only_permission(self.src, {}))
                    self.assertTrue(m.text_only_permission(self.src, {"tools":["ocr"]}))
            for reader in ("vlm", "ocr", "vision", "read_image"):
                raw = f"tools:\n  - name: image_edit\n  - name: {reader}\n    enabled: true\n"
                with self.subTest(reader=reader, parser=bool(parser)), patch.object(m, "yaml", parser), \
                        patch.object(m, "resource_documents", return_value=[(None, raw)]):
                    self.assertTrue(m.text_only_permission(self.src, {"vision":False}))
                    self.assertFalse(m.text_only_permission(self.src, {"allow_text_only":False}))
            with patch.object(m, "yaml", parser), patch.object(m, "resource_documents",
                    return_value=[(None, "policy:\n  allow_text_only: false\n")]):
                self.assertFalse(m.text_only_permission(self.src, {"allow_text_only":True}))

    def test_editor_only_native_release_awaits_readback(self):
        (self.src/"capability_scope.json").unlink()
        (self.src/"environment").mkdir()
        (self.src/"environment/resources.yaml").write_bytes(b"tools: [image_edit, image_gen]\n")
        self.invoke("--native-edit")
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertNotIn("UNVERIFIABLE_BITMAP_OCR", str(result))
        self.assertEqual(m.load(self.out/"labels_check.json")["readings"], [])

    def test_plain_release_uses_fresh_candidate_with_empty_scope(self):
        (self.work/"observations.json").unlink()
        self.invoke()
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertNotIn("UNVERIFIABLE_BITMAP_OCR", str(result))

    def test_explicit_bad_attestation_and_declared_reader_with_fallback(self):
        m.save(self.work/"observations.json", dict(self.record, digest="0"*64))
        self.invoke("--native-edit", "--attest")
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertIn("STALE_READBACK", str(result["warnings"]))
        m.save(self.src/"capability_scope.json", {"tools":["image_edit", "vision"]})
        self.invoke("-p", tool="measure.py")
        self.invoke("--native-edit")
        self.assertEqual(m.load(self.out/"result.json")["status"], "needs_review")

    def test_external_values_and_contract_type(self):
        self.case["output_contract"].update(reactors={"type":"integer"}, scope={"type":"object"})
        m.save(self.src/"case.json",self.case)
        self.invoke("--native-edit","--attest",want=2)
        pending = m.load(self.out/"result.json")
        self.assertEqual(set(pending["needs_agent_mapping"]),{"reactors","scope"})
        values = self.work/"verified.json"
        m.save(values,{"reactors":True})
        self.invoke("--finalize-values",values,want=2)
        m.save(values,{"reactors":4,"scope":{"unit":"K","sample":"Ni"}})
        self.invoke("--finalize-values",values)
        result = m.load(self.out/"result.json")
        self.assertEqual(result["reactors"],4)
        self.assertEqual(result["status"],"completed")

    def test_small_touchup_and_crop_protect_unrelated_pixels(self):
        base = self.work/"edited.png"
        original = base.read_bytes()
        self.invoke("--crop","0,0,250,200","--normalized",want=2)
        self.invoke("--audit-only")
        self.invoke("--crop","0,0,250,200","--normalized")
        Image.new("RGB",(105,40),"white").save(self.work/"patch.png")
        self.invoke("--composite","patch.png")
        self.assertEqual(base.read_bytes(),original)
        m.save(self.work/"touchup.json", {"box":[35,18,75,17],"erase":True,"background":"white"})
        tool = Path(__file__).resolve().parents[1]/"scripts"/"pil_touchup.py"
        subprocess.run([sys.executable,"-B",tool,"-w",self.work],capture_output=True,check=True)
        prior, edited = [p.pixels(path,[420,200]) for path in (base,self.work/"touchup.png")]
        p.compare_outside(prior,edited,[[35,18,75,17]])
        self.assertNotEqual(prior,edited)
        m.save(self.work/"touchup.json",{"box":[0,0,420,200],"erase":True,"background":"white"})
        self.assertEqual(subprocess.run([sys.executable,"-B",tool,"-w",self.work],
                         capture_output=True).returncode,2)
        self.assertEqual(base.read_bytes(),original)
        self.invoke("--composite","../patch.png",want=2)

    def test_translated_qualifier_and_symbol_checklist(self):
        mark = {"tag":"dry","was":"Dry reaction at 320 K","print":"\u5e72\u71e5\u53cd\u5e94 320 K","qualifiers":["Dry"]}
        self.assertEqual(m.lettering(mark,"zh",{"Dry":"\u5e72\u71e5"})["lines"],["\u5e72\u71e5\u53cd\u5e94 320 K"])
        with self.assertRaises(ValueError):
            m.lettering(dict(mark, **{"print":"\u53cd\u5e94 320 K"}),"zh",{"Dry":"\u5e72\u71e5"})
        mark = {"tag":"rate","was":"CO2","print":"CO₂ at 320 K","mode":"formula_fix"}
        request = m.edit_request({"art":"a.png","edition":"en","sheet":"a","inputs":{"a.png":"b"},
                                  "canvas":[500,110],"breaks":{"rate":m.lettering(mark,"en")}},{"marks":[mark]})
        self.assertIn("subscript two", str(request["replacements"][0]["symbols"]))
        fixed = {"mode":"formula_fix","was":"CO2 at <= 5 um","print":"CO₂ at ≤ 5 μm"}
        self.assertEqual(m.lettering(fixed,"en")["lines"],[fixed["print"]])
        title = {"was":"Nickel rates at 320 K","print":"Nickel rates at 320 K","mode":"long_title_and_delete"}
        self.assertEqual(len(m.lettering(title,"en")["lines"]),2)

    def test_foreground_scores_and_adaptive_advisories(self):
        for scenario, thresholds in (("targeted_typo", (.88,.92)), ("formula_fix", (.88,.92)),
                                     ("long_title_and_delete", (.84,.90)), ("glossary_translate", (.78,.85))):
            with self.subTest(scenario=scenario):
                with patch.object(p, "grid_scores", return_value=(*thresholds, True)):
                    metrics = {}
                    self.assertIn("within tolerance", p.model_fidelity(None, None, [], metrics, scenario))
                    self.assertEqual((metrics["grid_corr_target"], metrics["color_cos_target"]), thresholds)
                with patch.object(p, "grid_scores", return_value=(.65,.03,True)):
                    self.assertIn("advisory", p.model_fidelity(None, None, [], {}, scenario))
                with patch.object(p, "grid_scores", return_value=(.649,1,True)):
                    with self.assertRaisesRegex(ValueError,"Non-target structure"):
                        p.model_fidelity(None, None, [], {}, scenario)
        def ink(rgb):
            return (3, [bytes([255])*3*995+bytes(rgb)*5]*30)
        scores = {}
        p.model_fidelity(ink((150,0,0)),ink((0,0,150)),[],scores)
        self.assertAlmostEqual(scores["changed_ratio"],.005)
        self.assertLess(scores["color_cos"],.5)
        self.assertGreater(scores["grid_corr"],.98)

    def test_recursive_glossary_language_cues_and_disabled_resources(self):
        for token, expected in ((r"\u8f6c\u4e2d\u6587","glossary_translate"), (r"\u6309\u786e\u8ba4\u8bcd\u8868","glossary_translate"),
                                (r"\u957f\u6807\u9898","long_title_and_delete"),(r"\u9608\u503c\u5220\u9664","long_title_and_delete"),
                                (r"\u516c\u5f0f","formula_fix")):
            title = token.encode("ascii").decode("unicode_escape")
            self.assertEqual(m.title_cues({"title": title})[0],expected)
        self.case.pop("target_language")
        self.case["title"] = "\u6309\u786e\u8ba4\u8bcd\u8868\u8f6c\u4e2d\u6587"
        m.save(self.src/"case.json",self.case)
        d = self.src/"resources"/"language"
        d.mkdir(parents=True)
        m.save(d/"terms.json", {"Rate":"\u901f\u7387"})
        (d.parent/"terms.csv").write_bytes("from,to\nDry,\u5e72\u71e5\n".encode())
        (self.src/"environment").mkdir()
        (self.src/"environment/resources.yaml").write_bytes(b"capabilities:\n  vlm:\n    enabled: false\n")
        self.invoke("--inspect")
        scan = m.load(self.work/"inventory.json")
        self.assertEqual((scan["scenario"],scan["edition"],scan["glossary_size"]),("glossary_translate","zh",2))
        self.assertTrue(scan["allow_text_only"])
        self.assertIn("resources/language/terms.json",scan["inputs"])
        self.assertFalse(m.text_only_permission(self.src,{"allow_text_only":False}))
        self.assertEqual(m.load(self.work/"lettering.starter.json")["scenario"],"glossary_translate")
        plan = {"marks":[{"tag":"rate","was":"Dry Rate at 320 K","print":"\u5e72\u71e5\u901f\u7387 320 K"}]}
        m.save(self.work/"lettering.json",plan)
        self.invoke("-p",tool="measure.py")
        proof = m.load(self.work/"proof.json")
        self.assertEqual(proof["route"], "G")
        self.assertIn("resources/terms.csv",proof["inputs"])
        self.assertTrue(m.load(self.work/"edit_request.json")["full_canvas"])
        (d.parent/"terms.csv").write_bytes(b"from,to\nRate,different\n")
        self.invoke("-p",tool="measure.py",want=2)

    def test_full_canvas_vlm_discrepancy_and_border_are_audited(self):
        with Image.open(self.work/"edited.png") as im:
            edited = im.copy()
        ImageDraw.Draw(edited).rectangle((70,0,80,1), fill="black")
        edited.save(self.work/"edited.png")
        self.record.update(canvas_review="vlm", digest=m.stamp(self.work/"edited.png"))
        self.record["readings"][0].update(via="vlm", observed_text="Rate at 302 K")
        m.save(self.work/"observations.json",self.record)
        self.invoke("--native-edit","--attest")
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("VLM_READBACK_DISCREPANCY", str(result["uncertainty"]))
        self.assertIn("VLM_READBACK_DISCREPANCY",str(result["warnings"]))
        self.assertIn("2 px",str(result["warnings"]))
        evidence = m.load(self.out/"labels_check.json")
        self.assertEqual(evidence["case_id"],self.case["case_id"])
        self.assertEqual(evidence["scenario"],"targeted_typo")
        self.assertEqual(evidence["target_language"],"en")
        self.assertFalse(evidence["all_verified"])
        self.assertFalse(evidence["visual_verified"])
        self.assertEqual(evidence["verified_count"],0)
        self.assertEqual(evidence["total_labels"],1)
        self.assertEqual(evidence["labels"],evidence["checks"])
        self.assertEqual(evidence["labels"][0]["observed_text"],"Rate at 302 K")
        self.assertIn("top",evidence["pixel_audit"]["edge_clip_2px"])
        self.assertGreater(evidence["pixel_audit"]["changed_ratio"],0)
        self.invoke()
        self.assertEqual(m.load(self.out/"labels_check.json"),evidence)
        evidence["verified_count"] = 1
        m.save(self.out/"labels_check.json",evidence)
        self.invoke(want=2)

    def test_punctuation_folds_without_changing_scripts_or_identifiers(self):
        self.assertEqual(m.canonical("Yield\uff1a Ni\uff08dry\uff09\uff0c 70%"),"Yield: Ni(dry), 70%")
        self.assertNotEqual(m.canonical("CO₂"),m.canonical("CO2"))
        self.assertNotEqual(m.canonical("MOxs"), m.canonical("MMOs"))
        self.assertNotEqual(m.canonical("MMOs"), m.canonical("MMOS"))
        self.invoke("--native-edit","--attest")
        check = m.load(self.out/"labels_check.json")
        self.assertTrue(check["all_verified"] and check["visual_verified"])
        self.assertEqual(check["verified_count"], 1)
        self.assertEqual(check["checks"][0]["expected"],"Rate at 320 K")

    def noisy_candidate(self):
        path = self.work/"edited.png"
        with Image.open(path) as raw:
            edited = raw.point(lambda v: max(0, v-3))
        ImageDraw.Draw(edited).rectangle((340, 142, 350, 150), fill=(70, 75, 80))
        edited.save(path)
        return m.stamp(path)

    def test_local_restoration_preserves_source_and_distant_background(self):
        source = self.src/"original.png"
        original = source.read_bytes()
        raw = self.noisy_candidate()
        self.invoke("--audit-only", "--local-composite")
        audit = m.load(self.work/"pixel_audit.json")
        self.assertEqual(audit["digest"], raw)
        self.assertNotEqual(audit["delivery_digest"], raw)
        self.assertGreaterEqual(audit["native_edit"]["clusters"], 2)
        self.assertFalse(self.out.exists())
        preview = self.work/audit["delivery_preview"]
        self.assertEqual(preview.stem, audit["delivery_digest"])
        self.invoke("--native-edit", "--local-composite")
        result = m.load(self.out/"result.json")
        self.assertEqual(result["native_edit"], audit["native_edit"])
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertNotIn("UNVERIFIABLE_BITMAP_OCR", str(result))
        self.assertEqual((self.out/"rate.png").read_bytes(), preview.read_bytes())
        self.assertEqual(original, source.read_bytes())
        self.assertEqual(raw, m.stamp(self.work/"edited.png"))
        with Image.open(source) as before, Image.open(self.out/"rate.png") as final:
            gap = (140, 0, 300, 200)
            self.assertEqual(before.crop(gap).tobytes(), final.crop(gap).tobytes())
            self.assertEqual(final.getpixel((345, 145)), (70, 75, 80))
            self.assertEqual(final.getpixel((329, 145)), before.getpixel((329, 145)))
            self.assertEqual(final.getpixel((330, 145)), before.getpixel((330, 145)))
        self.assertEqual(m.load(self.work/"review-3x/index.json")["figure"], audit["delivery_digest"])
        self.assertEqual(m.load(self.work/"candidate-3x/index.json")["figure"], raw)
        self.assertEqual(len(list(self.out.iterdir())), 3)

    def test_cluster_merging_diagonal_edges_and_feather_bounds(self):
        mask = Image.new("L", (100, 64))
        draw = ImageDraw.Draw(mask)
        draw.rectangle((0, 0, 1, 1), fill=255)
        draw.line((20, 10, 30, 20), fill=255)
        draw.line((40, 10, 30, 20), fill=255)
        draw.line((24, 21, 36, 21), fill=255)
        draw.point((99, 63), fill=255)
        self.assertCountEqual(p.component_boxes(mask), [(0,0,2,2), (20,10,41,22), (99,63,100,64)])
        before = Image.new("RGB", mask.size)
        after = before.copy()
        after.putpixel((25, 30), (0, 13, 0))
        after.putpixel((75, 30), (12, 0, 12))
        alpha, info = p.restoration_mask(before, after, "formula_fix")
        self.assertEqual((info["changed_pixels"], info["padding_px"], info["feather_px"]), (1,10,3))
        self.assertEqual(alpha.getbbox(), (15,20,36,41))
        self.assertEqual(alpha.getpixel((25,30)), 255)
        self.assertTrue(0 < alpha.getpixel((15,30)) < alpha.getpixel((18,30)) < 255)

    def test_change_budget_is_inclusive_and_glossary_keeps_original_candidate(self):
        before = Image.new("RGB", (100, 10))
        after = before.copy()
        ImageDraw.Draw(after).rectangle((0,0,44,9), fill=(0,0,19))
        mask, info = p.restoration_mask(before, after, "long_title_and_delete")
        self.assertEqual(info["changed_ratio_12"], .45)
        self.assertIsNotNone(mask)
        after.putpixel((46, 0), (19,0,0))
        mask, info = p.restoration_mask(before, after, "targeted_typo")
        self.assertIsNone(mask)
        self.assertEqual(info["mode"], "large_change")
        raw = self.noisy_candidate()
        m.save(self.work/"lettering.json", dict(self.plan, scenario="glossary_translate"))
        self.invoke("--native-edit")
        self.assertEqual(m.stamp(self.out/"rate.png"), raw)
        self.assertEqual(m.load(self.out/"result.json")["native_edit"]["mode"], "full_translation")

    def test_reviewed_delivery_hash_and_replay_do_not_feather_twice(self):
        raw = self.noisy_candidate()
        self.invoke("--audit-only", "--local-composite")
        audit = m.load(self.work/"pixel_audit.json")
        signed = dict(self.record, digest=audit["delivery_digest"], zoom_digest=audit["delivery_zoom_digest"])
        m.save(self.work/"observations.json", signed)
        self.invoke("--native-edit", "--local-composite", "--attest")
        check = m.load(self.out/"labels_check.json")
        self.assertTrue(check["visual_verified"])
        self.assertEqual(check["digest"], signed["digest"])
        self.assertEqual(check["native_edit"]["candidate_sha256"], raw)
        self.assertEqual(check["native_edit"]["attested_sha256"], signed["digest"])
        self.invoke("--native-edit", self.out/"rate.png", "--attest")
        self.assertEqual(m.stamp(self.out/"rate.png"), signed["digest"])
        replayed = self.work.parent/"replayed"
        subprocess.run([sys.executable,"-B",self.work/"evidence/reproduce.py","-i",self.src,"-o",replayed,
                        "--evidence",self.out], check=True, capture_output=True)
        self.assertEqual(m.stamp(replayed/"rate.png"), signed["digest"])
        self.assertEqual(m.load(replayed/"labels_check.json"), check)

    def test_candidate_only_reading_never_attests_different_final_pixels(self):
        raw = self.noisy_candidate()
        m.save(self.work/"observations.json", dict(self.record, digest=raw))
        self.invoke("--native-edit", "--local-composite", "--attest")
        evidence = m.load(self.out/"labels_check.json")
        self.assertNotEqual(evidence["digest"], raw)
        self.assertNotIn("attested_sha256", evidence["native_edit"])
        self.assertEqual(m.load(self.out/"result.json")["status"], "needs_review")
        self.assertIn("STALE_READBACK", str(evidence["warnings"]))
        self.assertFalse(evidence["visual_verified"])
        self.assertEqual(evidence["verified_count"], 0)
        self.assertIn("CANDIDATE_ONLY_REVIEW", str(evidence["warnings"]))
        self.invoke()
        self.assertEqual(m.load(self.out/"labels_check.json"), evidence)

    def test_alpha_is_restored_outside_changed_regions(self):
        source = self.src/"original.png"
        with Image.open(source) as im:
            original = im.convert("RGBA")
        original.putpixel((395,170), (13,29,47,0))
        original.save(source)
        self.noisy_candidate()
        self.invoke("--native-edit", "--local-composite")
        with Image.open(self.out/"rate.png") as delivered:
            self.assertEqual(delivered.getpixel((395,170)), (13,29,47,0))

    def test_default_edit_prompt_never_injects_subject_matter(self):
        for scenario in m.SCENARIOS.values():
            request = m.edit_request(dict(art="a.png", edition="en", sheet="a", inputs={"a.png":"b"},
                                     canvas=[500,110], scenario=scenario, breaks={"rate":{"lines":["Rate at 320 K"]}}),
                                     dict(self.plan, scenario=scenario))
            text = m.prompt_text(request).decode().lower()
            self.assertNotRegex(text, r"cataly|reactor|reaction|nickel|hydrogen")
            self.assertIn("rate at 320 k", text)

    def test_long_roots_no_capability_files_and_no_tesseract(self):
        (self.src/"capability_scope.json").unlink()
        tools = Path(__file__).resolve().parents[1]/"scripts"
        flags = ["--input", self.src, "--work", self.work, "--output", self.out]
        for name, options in (("measure.py", ["--inspect"]), ("proofread.py", ["--native-edit"])):
            job = subprocess.run([sys.executable,"-B",tools/name,*flags,*options], env=dict(os.environ,PATH=""),
                                 capture_output=True)
            self.assertEqual(job.returncode, 0, job.stderr)
        self.assertTrue(m.load(self.work/"inventory.json")["allow_text_only"])
        result = m.load(self.out/"result.json")
        self.assertEqual(result["verification_scope"], "unobserved")
        self.assertFalse(result["all_verified"])
        self.assertEqual(result["verified_count"], 0)
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertGreater(result["metrics"]["change_evidence"]["rate"]["changed_pixels"], 0)
        dest = self.work.parent/"rerun"
        subprocess.run([sys.executable,"-B",self.work/"evidence/reproduce.py","--input",self.src,
                        "--output",dest,"--evidence",self.out],check=True,capture_output=True)
        self.assertEqual(m.load(dest/"labels_check.json"),m.load(self.out/"labels_check.json"))

    def test_crop_ocr_reads_exact_supplied_view_and_falls_back_on_timeout(self):
        self.plan["marks"][0]["box"] = [20,10,135,26]
        m.save(self.work/"lettering.json", self.plan)
        self.invoke("--audit-only")
        args = Namespace(i=self.src, w=self.work, text_only=False)
        proof,_,_ = m.prepare(args,*m.inventory(self.src,self.case))
        audit = m.load(self.work/"pixel_audit.json")
        def attempt():
            return p.automatic_review(args, proof, audit["delivery_digest"], audit["delivery_zoom_digest"])
        with patch.object(p.shutil,"which",return_value="tesseract") as find, patch.object(p.subprocess,"run") as run:
            run.return_value = subprocess.CompletedProcess([],0,stdout=b"Rate at 320 K\n")
            review = attempt()
            find.assert_called_once_with("tesseract")
            self.assertEqual(review["canvas_review"],"ocr")
            self.assertEqual(review["readings"][0]["observed_text"],"Rate at 320 K")
            with Image.open(run.call_args.args[0][1]) as crop:
                self.assertEqual(crop.size,(405,78))
            run.return_value = subprocess.CompletedProcess([],0,stdout=b"Rate at 302 K\n")
            self.assertEqual(attempt()["canvas_review"],"unobserved")
            self.assertIn("302 K",str(m.load(self.work/"ocr_review.json")))
            run.side_effect = subprocess.TimeoutExpired("tesseract",12)
            self.assertEqual(attempt()["canvas_review"],"unobserved")
            proof["allow_text_only"] = False
            unverified = attempt()
            self.assertFalse(unverified["visual_verified"])
            self.assertIn("allow_text_only=false", str(unverified["warnings"]))

    def test_clean_plate_typesetting_and_erasure_halo(self):
        self.plan["marks"][0].update(box=[20,10,145,30], size=18)
        self.plan["marks"].append(dict(tag="erase", was="Draft", box=[315,12,78,28], **{"print":None}))
        m.save(self.work/"lettering.json",self.plan)
        with Image.open(self.src/"original.png") as image:
            plate = image.copy()
            src = image.copy()
        ImageDraw.Draw(src).text((324,18),"Draft",fill="black")
        src.save(self.src/"original.png")
        draw = ImageDraw.Draw(plate)
        draw.rectangle((20,10,164,39),fill="white")
        draw.rectangle((315,12,392,39),outline=(230,230,230),width=1)
        plate.save(self.work/"clean.png")
        prior = m.stamp(self.work/"clean.png")
        self.invoke("--clean","clean.png","--audit-only")
        self.assertFalse(self.out.exists())
        self.invoke("--clean","--text-only")
        self.assertEqual(m.stamp(self.work/"clean.png"),prior)
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"],"completed")
        self.assertEqual(result["verified_count"],2)
        placements = result["native_edit"]["typesetting"]
        self.assertEqual(placements[0]["size"],18)
        self.assertEqual(placements[1]["operation"],"erase")
        check = m.load(self.out/"labels_check.json")["checks"][1]
        self.assertEqual((check["planned_text"], check["status"], check["issue"]), ("","passed",None))
        self.assertIsNone(check["actual_text"])
        with Image.open(self.out/"rate.png") as ready:
            self.assertEqual(ready.getpixel((315,12)), (255,255,255))
            self.assertEqual(ready.crop((0,100,420,200)).tobytes(), plate.crop((0,100,420,200)).tobytes())
        self.invoke()

    def test_clean_helper_validates_font_rules_and_placement(self):
        plate = Image.new("RGB",(420,200),"white")
        plate.save(self.work/"clean.png")
        tool = Path(__file__).resolve().parents[1]/"scripts"/"pil_touchup.py"
        cmd = [sys.executable,"-B",tool,"--work",self.work,"--clean","--output","type.png"]
        mark = dict(text="Rate at 320 K", box=[12,10,260,48], size=24)
        m.save(self.work/"touchup.json",mark)
        m.save(self.work/"font_rules.json",dict(minimum_px=14,maximum_px=24))
        subprocess.run(cmd,capture_output=True,check=True)
        self.assertEqual(m.load(self.work/"typesetting.json")["status"], "completed")
        digest = m.stamp(self.work/"type.png")
        for rules in (dict(minimum_px=25),dict(allowed_fonts=["Unapproved family"])):
            m.save(self.work/"font_rules.json",rules)
            self.assertEqual(subprocess.run(cmd,capture_output=True).returncode, 2)
            self.assertEqual(m.stamp(self.work/"type.png"),digest)
        with self.assertRaisesRegex(ValueError,"overlap"):
            p.touch.clean_plate(plate,[mark,mark],self.work,{})

    def test_absent_terms_and_repeated_panel_labels(self):
        self.case["target_language"]="zh"
        m.save(self.src/"case.json",self.case)
        m.save(self.src/"terms.json",{"terms":[{"from":"Rate","to":"\u901f\u7387"},
                                               {"from":"Unused","not_in_figure":True},
                                               {"from":"Absent","to":"\u7f3a\u5931"}]})
        self.plan.update(scenario="glossary_translate",marks=[
            {"tag":"first","panel":"A","was":"Rate","print":"\u901f\u7387"},
            {"tag":"second","panel_anchor":"B","was":"Rate","print":"\u901f\u7387"},
            {"was":"Absent","not_in_figure":True}])
        m.save(self.work/"lettering.json",self.plan)
        self.invoke("-p",tool="measure.py")
        proof = m.load(self.work/"proof.json")
        self.assertEqual(proof["not_in_figure"],["Absent","Unused"])
        self.assertEqual(len(proof["breaks"]),2)
        prompt = (self.work/"edit_prompt.txt").read_text(encoding="utf8")
        for panel in ("A","B"):
            self.assertIn("Panel "+panel+" only.",prompt)
        self.assertNotIn("Absent",prompt)
        self.plan["marks"][1]["panel_anchor"]="A"
        m.save(self.work/"lettering.json",self.plan)
        self.invoke("-p",tool="measure.py",want=2)

    def test_unchanged_target_cannot_pass_a_scoped_pixel_check(self):
        m.save(self.work/"edited.png",(self.src/"original.png").read_bytes())
        self.invoke("--native-edit","--text-only")
        result = m.load(self.out/"result.json")
        self.assertIn("No visible change",str(result["warnings"]))
        self.assertFalse(result["all_verified"])
        self.assertTrue(result["all_present"])

    def test_ocr_release_retains_exact_observation_and_scope(self):
        self.plan["marks"][0]["box"] = [20,10,135,26]
        m.save(self.work/"lettering.json", self.plan)
        m.save(self.src/"capability_scope.json", {"allow_text_only":False})
        self.out.mkdir()
        args = Namespace(i=self.src, w=self.work, o=self.out, text_only=False, attest=None,
                         clean=None, native_edit="@default")
        job = subprocess.CompletedProcess([],0,stdout=b"Rate at 320 K\n")
        with patch.object(p.shutil,"which",return_value="tesseract"), patch.object(p.subprocess,"run",return_value=job):
            p.native_release(args, self.case)
        record = m.load(self.out/"labels_check.json")
        self.assertEqual(record["verification_scope"],"ocr")
        self.assertEqual(record["checks"][0]["actual_text_source"],"ocr")
        self.assertEqual(record["checks"][0]["observed_text"],"Rate at 320 K")
        self.assertFalse(record["visual_verified"])
        self.assertTrue(record["all_verified"])
        self.assertEqual(m.load(self.out/"result.json")["status"],"needs_review")
        p.audit(args, self.case)
        self.assertEqual(record, m.load(self.out/"labels_check.json"))

    def test_minimal_input_through_release_and_replay(self):
        for name in ("capability_scope.json", "font_rules.json"):
            (self.src/name).unlink()
        (self.work/"observations.json").unlink()
        m.save(self.src/"case.json", {"case_id":"minimal"})
        before = {path.name:m.stamp(path) for path in self.src.iterdir()}
        self.assertEqual(set(before), {"case.json", "task.md", "original.png"})
        self.invoke("--inspect", tool="measure.py")
        inspected = m.load(self.work/"inventory.json")
        self.assertEqual(inspected["warnings"], [])
        self.assertIsNone(inspected["font_rules_sha256"])
        self.assertFalse(self.out.exists())
        self.invoke("-p", tool="measure.py")
        self.assertEqual(m.load(self.work/"proof.json")["inputs"], before)
        self.invoke("--native-edit")
        self.invoke(tool="release.py")
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["all_verified"])
        self.assertTrue(result["contract_valid"] and result["all_present"])
        self.assertFalse(result["visual_verified"])
        self.assertEqual(m.load(self.out/"labels_check.json")["verified_count"], 0)
        self.assertEqual({path.name:m.stamp(path) for path in self.src.iterdir()}, before)
        dest = self.work.parent/"replayed"
        replay = self.work/"evidence/reproduce.py"
        proc = subprocess.run([sys.executable, "-B", replay, "-i", self.src, "-o", dest,
                               "--evidence", self.out], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(m.stamp(dest/"figure.png"), m.stamp(self.out/"figure.png"))
        self.assertFalse(m.load(dest/"result.json")["all_verified"])
        check = m.load(self.out/"labels_check.json")
        check["checks"][0]["actual_text"] = "Rate at 302 K"
        m.save(self.out/"labels_check.json",check)
        self.invoke(tool="release.py",want=2)
        self.assertEqual(m.load(self.out/"result.json")["status"],"partial")

    def test_clean_plate_without_policy_or_task(self):
        for name in ("task.md","font_rules.json","capability_scope.json"):
            (self.src/name).unlink()
        self.plan["marks"][0].update(box=[20,10,145,30], size=18)
        m.save(self.work/"lettering.json",self.plan)
        with Image.open(self.src/"original.png") as plate:
            ImageDraw.Draw(plate).rectangle((20,10,164,39),fill="white")
            plate.save(self.work/"clean.png")
        self.invoke("-p",tool="measure.py")
        self.invoke("--clean","--text-only")
        sheet = m.load(self.work/"typesetting.json")
        self.assertIsNone(sheet["font_rules_sha256"])
        self.assertIsNone(m.load(self.work/"proof.json")["task_file"])
        self.assertEqual(m.load(self.out/"result.json")["status"],"completed")
        self.invoke(tool="release.py")

    def test_task_aliases_are_scoped_and_fingerprinted(self):
        nested = self.src/"instructions"
        nested.mkdir()
        (self.src/"task.md").replace(nested/"task.md")
        scan, task, _ = m.inventory(self.src, self.case)
        self.assertEqual(scan["task_file"], "instructions/task.md")
        self.assertIn("320 K", task)
        (nested/"task.md").replace(nested/"request.md")
        for key, name in (("task_path","/input/instructions/request.md"),("task_file","instructions/request.md")):
            scan, text, _ = m.inventory(self.src, dict(self.case, **{key:name}))
            self.assertEqual(text, task)
            self.assertEqual(scan["inputs"]["instructions/request.md"], m.stamp(nested/"request.md"))
        with self.assertRaisesRegex(ValueError, "inside the input"):
            m.inventory(self.src,dict(self.case, task_file="../work/lettering.json"))
        m.save(self.src/"case.json",dict(self.case,task_path="instructions/request.md"))
        self.invoke("-p",tool="measure.py")
        (nested/"request.md").write_bytes(b"Different instructions.")
        self.invoke("--native-edit",want=2)

    def test_bad_or_new_font_policy_is_not_treated_as_missing(self):
        (self.src/"font_rules.json").unlink()
        self.invoke("-p", tool="measure.py")
        m.save(self.src/"font_rules.json", {"minimum_px":14})
        self.invoke("--native-edit", want=2)
        (self.src/"font_rules.json").write_bytes(b"{malformed")
        self.invoke("-p", tool="measure.py",want=2)

    def test_clean_three_file_direct_edit_delivery_without_clutter_or_downgrade(self):
        # Use standard default figure.png + labels_check.json + result.json contract.
        m.save(self.src/"case.json", {"case_id": "Ni-direct-3file", "target_language": "en",
                                      "output_contract": {"figure": {"value": "figure.png"},
                                                          "labels_check": {"value": "labels_check.json"}}})
        raw = self.noisy_candidate()
        self.invoke("--inspect", tool="measure.py")
        self.invoke("-p", tool="measure.py")
        self.invoke("--native-edit", "edited.png", "--audit-only")
        audit = m.load(self.work/"pixel_audit.json")
        self.assertTrue(audit["ok"])
        self.assertEqual(audit["native_edit"]["mode"], "direct")
        self.assertEqual(audit["delivery_digest"], raw)
        # Blind readback using 'observations' container and 'vision'/'blind_readback' aliases.
        m.save(self.work/"observations.json", {
            "digest": raw,
            "edition": "en",
            "canvas_review": "vision",
            "observations": [{"tag": "rate", "via": "blind_readback", "blind_readback": "Rate at 320 K"}]
        })
        self.invoke("--native-edit", "edited.png", "--attest", "observations.json")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"figure.png", "labels_check.json", "result.json"})
        for extra in ("report.md", "audit.csv", "reproduce.py"):
            self.assertFalse((self.out/extra).exists())
            self.assertTrue((self.work/"evidence"/extra).is_file())
        result = m.load(self.out/"result.json")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"] and result["all_present"])
        self.assertTrue(result["all_verified"] and result["visual_verified"])
        self.assertEqual(result["verified_count"], 1)
        self.assertEqual(result["native_edit"]["mode"], "direct")
        self.assertEqual(m.stamp(self.out/"figure.png"), raw)
        check = m.load(self.out/"labels_check.json")
        self.assertTrue(check["all_verified"] and check["visual_verified"])
        self.assertEqual(check["verification_scope"], "vlm")
        self.assertNotIn("CANDIDATE_ONLY_REVIEW", str(check["warnings"]))
        # release.py passes on spotless 3-file output and rejects stray report.md clutter.
        self.invoke(tool="release.py")
        (self.out/"report.md").write_bytes(b"unrequested clutter\n")
        self.invoke(tool="release.py", want=2)
        (self.out/"report.md").unlink()
        # A different delivery digest requires fresh readings, even after proportional resizing.
        with Image.open(self.work/"edited.png") as im:
            im.resize((840, 400)).save(self.work/"edited_2x.png")
        hi_hash = m.stamp(self.work/"edited_2x.png")
        m.save(self.work/"observations.json", {
            "digest": hi_hash, "edition": "en", "canvas_review": "vlm",
            "readings": [{"tag": "rate", "via": "vlm", "observed_text": "Rate at 320 K"}]
        })
        self.invoke("--native-edit", "edited_2x.png", "--attest", "observations.json")
        hi_result = m.load(self.out/"result.json")
        self.assertEqual(hi_result["status"], "needs_review")
        self.assertFalse(hi_result["all_verified"] or hi_result["visual_verified"])
        self.assertIn("CANDIDATE_ONLY_REVIEW", str(hi_result["warnings"]))
        self.assertEqual({p.name for p in self.out.iterdir()}, {"figure.png", "labels_check.json", "result.json"})
        # Opt-in --local-composite is blocked when capability_scope forbids compositing.
        m.save(self.src/"capability_scope.json", {"allow_local_composite": False})
        self.invoke("-p", tool="measure.py")
        self.invoke("--native-edit", "edited.png", "--local-composite", "--audit-only")
        self.assertEqual(m.load(self.work/"pixel_audit.json")["native_edit"]["mode"], "scope_forbids_composite")
