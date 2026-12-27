import sys; sys.dont_write_bytecode = True
"""Check TTC selection without relying on a locally installed CJK collection."""
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    import pil_touchup as touch
finally:
    sys.path.pop(0)


class CollectionFaces(unittest.TestCase):
    folder = Path(__file__).resolve().parent
    filename = "NotoSansCJK-Regular.ttc"
    label = "\u8f6c\u5316\u7387 80%"

    def check_loader(self, action, filename, size, expected):
        # Intercept the actual Pillow call before it opens a collection on disk.
        with patch.object(Path, "is_file", return_value=True), \
                patch.object(touch.ImageFont, "truetype", side_effect=OSError("test face")) as load:
            with self.assertRaisesRegex(OSError, "test face"):
                action()
            load.assert_called_once_with(str(self.folder/filename), size, index=expected)

    def test_simplified_chinese_default_is_specific_to_noto_sans_cjk_collections(self):
        for name, text, index in ((self.filename, self.label, 2),
                                  ("fonts/NOTOSANSCJK-Bold.TTC", "Ni \u7387", 2),
                                  (self.filename, "Rate 80%", 0),
                                  ("NotoSerifCJK-Regular.ttc", self.label, 0),
                                  ("NotoSansCJKsc-Regular.otf", self.label, 0)):
            with self.subTest(name=name, text=text):
                self.check_loader(lambda: touch.approved_font(self.folder, name, 17, {}, text=text),
                                  name, 17, index)

    def test_local_touchup_and_clean_plate_both_honor_explicit_zero(self):
        plate = touch.Image.new("RGB", (480, 180), "white")
        mark = dict(tag="yield", box=[12, 10, 150, 32], font=self.filename, size=16, text=self.label)
        for options, rules, expected in (({}, {}, 2), ({}, {"font_index":1}, 1),
                                         ({"font_index":0}, {"font_index":3}, 0)):
            item = dict(mark, **options)
            with self.subTest(options=options, rules=rules):
                self.check_loader(lambda: touch.touchup(plate, item, self.folder, rules),
                                  self.filename, 16, expected)
                self.check_loader(lambda: touch.clean_plate(plate, [item], self.folder, rules),
                                  self.filename, 16, expected)

    def test_frozen_chinese_lines_drive_the_index_when_source_is_english(self):
        plate = touch.Image.new("RGB", (480, 180), "white")
        item = {"tag":"yield", "was":"Yield 80%", "size":18}
        rules = {"font_file":self.filename}
        breaks = {"yield":{"lines":[self.label], "box":[20, 12, 128, 35]}}
        self.check_loader(lambda: touch.clean_plate(plate, [item], self.folder, rules, breaks),
                          self.filename, 18, 2)

    def test_invalid_explicit_face_never_silently_selects_another(self):
        with patch.object(Path, "is_file", return_value=True), patch.object(touch.ImageFont, "truetype") as load:
            for invalid in (-1, True, "2", 1.5, None):
                with self.subTest(index=invalid), self.assertRaisesRegex(ValueError, "font_index"):
                    touch.approved_font(self.folder, self.filename, 12, {"font_index":invalid}, text=self.label)
            load.assert_not_called()
