import sys; sys.dont_write_bytecode = True
"""Packaging, runtime hygiene, Python 3.9+ AST, and security invariant tests."""

import ast
import os
import unittest
from pathlib import Path
from typing import List

SKILL_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_EXTENSIONS = {".md", ".py", ".json", ".txt", ".csv"}
FORBIDDEN_IMPORTS = {
    "url" + "lib",
    "win" + "reg",
    "c" + "types",
    "sock" + "et",
    "ht" + "tp",
    "ftp" + "lib",
    "requ" + "ests",
    "ht" + "tpx",
    "c" + "v2",
}
FORBIDDEN_TEMP_TOKENS = [
    "Temporary" + "Directory",
    "mk" + "dtemp",
]
REQUIRED_FIRST_LINE = "import sys; sys.dont_write_bytecode = True"


def _iter_skill_files() -> List[Path]:
    found: List[Path] = []
    for root, dirs, files in os.walk(str(SKILL_ROOT)):
        for fname in sorted(files):
            found.append(Path(root) / fname)
    return sorted(found)


class TestPackageHygiene(unittest.TestCase):
    def test_required_top_level_files_and_no_forbidden_benchmark_files(self) -> None:
        for rel in (
            "SKILL.md",
            "SUBMISSION.md",
            "README.md",
            "LICENSE.txt",
            "manuals/publication_plot_rules.md",
            "manuals/palette_and_accessibility.md",
            "manuals/contract_rules.md",
            "core/__init__.py",
            "core/io_utils.py",
            "core/color_audit.py",
            "core/plot_spec.py",
            "core/contract.py",
            "tools/craft_ocean_fig.py",
            "tools/check_ocean_fig.py",
            "selftest/ocean_probes.py",
            "examples/run_ocean_demo.py",
        ):
            self.assertTrue((SKILL_ROOT / rel).is_file(), msg="Missing required file: " + rel)
        self.assertFalse((SKILL_ROOT / "LICENSE").exists())
        self.assertFalse((SKILL_ROOT / "BENCHMARK.md").exists())
        self.assertFalse((SKILL_ROOT / "benchmarks").exists())

    def test_skill_md_frontmatter_and_line_count(self) -> None:
        raw = (SKILL_ROOT / "SKILL.md").read_bytes().decode("utf-8")
        lines = raw.splitlines()
        self.assertGreaterEqual(len(lines), 50, msg="SKILL.md has {} lines (< 50)".format(len(lines)))
        self.assertLessEqual(len(lines), 105, msg="SKILL.md has {} lines (> 105)".format(len(lines)))
        self.assertEqual(lines[0], "---")
        self.assertIn("name: ocean-fig-craft", raw)
        self.assertIn("description:", raw)
        self.assertIn("inspect", raw)
        self.assertIn("finalize", raw)

    def test_submission_md_three_sections_and_factual(self) -> None:
        text = (SKILL_ROOT / "SUBMISSION.md").read_bytes().decode("utf-8")
        for heading in ("## Good Task", "## Good Artifact", "## Good Results"):
            self.assertIn(heading, text)
        self.assertIn("selftest/ocean_probes.py", text)

    def test_extensions_symlinks_pycache_and_size_budget(self) -> None:
        files = _iter_skill_files()
        self.assertLessEqual(len(files), 45, msg="Too many files: {}".format(len(files)))
        total_bytes = 0
        for f in files:
            self.assertFalse(os.path.islink(str(f)), msg="Symlink found: " + str(f))
            self.assertNotIn("__pycache__", f.parts, msg="Bytecode cache found: " + str(f))
            self.assertIn(f.suffix.lower(), ALLOWED_EXTENSIONS, msg="Disallowed extension: " + str(f))
            total_bytes += f.stat().st_size
        self.assertLess(total_bytes, int(1.5 * 1024 * 1024), msg="Package exceeds 1.5 MB")

    def test_utf8_no_bom_and_lf_only(self) -> None:
        for f in _iter_skill_files():
            data = f.read_bytes()
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"), msg="UTF-8 BOM detected in " + str(f))
            self.assertNotIn(b"\r\n", data, msg="CRLF detected in " + str(f))
            self.assertNotIn(b"\r", data, msg="CR detected in " + str(f))
            data.decode("utf-8")

    def test_pure_english_ascii_or_clean_latin_no_cjk(self) -> None:
        for f in _iter_skill_files():
            text = f.read_bytes().decode("utf-8")
            for ch in text:
                code = ord(ch)
                is_cjk = (0x4E00 <= code <= 0x9FFF) or (0x3400 <= code <= 0x4DBF) or (0x3000 <= code <= 0x303F)
                self.assertFalse(is_cjk, msg="Non-English CJK character found in " + str(f))

    def test_every_python_file_line1_dont_write_bytecode(self) -> None:
        for f in _iter_skill_files():
            if f.suffix.lower() != ".py":
                continue
            lines = f.read_bytes().decode("utf-8").splitlines()
            self.assertTrue(len(lines) >= 1, msg="Empty Python file: " + str(f))
            self.assertEqual(lines[0], REQUIRED_FIRST_LINE, msg="Line 1 mismatch in " + str(f))

    def test_no_forbidden_imports_or_tempdir_tokens(self) -> None:
        for f in _iter_skill_files():
            text = f.read_bytes().decode("utf-8")
            for tok in FORBIDDEN_TEMP_TOKENS:
                self.assertNotIn(tok, text, msg="Forbidden temp token {} found in {}".format(tok, f))
            if f.suffix.lower() != ".py":
                continue
            tree = ast.parse(text, filename=str(f))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, FORBIDDEN_IMPORTS, msg="Forbidden import {} in {}".format(top, f))
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, FORBIDDEN_IMPORTS, msg="Forbidden from-import {} in {}".format(top, f))

    def test_python_39_ast_compatibility(self) -> None:
        match_cls = getattr(ast, "Match", None)
        for f in _iter_skill_files():
            if f.suffix.lower() != ".py":
                continue
            text = f.read_bytes().decode("utf-8")
            tree = ast.parse(text, filename=str(f))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                    for alias in node.names:
                        self.assertNotEqual(alias.name, "annotations", msg="Forbidden future annotations import in " + str(f))
                if match_cls is not None:
                    self.assertFalse(isinstance(node, match_cls), msg="Python 3.10+ match statement in " + str(f))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance":
                    if len(node.args) >= 2:
                        self.assertFalse(isinstance(node.args[1], ast.BinOp), msg="PEP 604 X|Y isinstance in " + str(f))
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    ann_nodes = [node.returns] + [a.annotation for a in node.args.args + node.args.kwonlyargs]
                    for ann in ann_nodes:
                        if ann is not None:
                            for sub in ast.walk(ann):
                                if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                                    self.fail("PEP 604 X|Y annotation in " + str(f))

    def test_reproduce_script_executes_and_matches_data_hash(self) -> None:
        from core.io_utils import atomic_write_text, cleanup_temp_dir, make_temp_dir
        from core.plot_spec import craft_figure
        import json
        import subprocess

        tmp = make_temp_dir("ocean_repro_")
        try:
            csv_p = atomic_write_text(tmp / "d.csv", "station,val\nS1,1.0\nS1,1.2\nS2,2.0\nS2,2.3\n")
            out = tmp / "out"
            spec = {
                "chart_type": "bar",
                "x_col": "station",
                "y_col": "val",
                "show_error_bars": True,
                "error_type": "CI95",
                "output_stem": "repro_fig",
            }
            man1 = craft_figure(spec, csv_p, out)
            # Point reproduce.py to real craft CLI and execute
            repro_txt = (out / "reproduce.py").read_text(encoding="utf-8")
            repro_txt = repro_txt.replace(
                "Path(__file__).resolve().parents[1] / 'tools' / 'craft_ocean_fig.py'",
                "Path({!r})".format(str(SKILL_ROOT / "tools" / "craft_ocean_fig.py")),
            )
            atomic_write_text(out / "reproduce.py", repro_txt)
            proc = subprocess.run([sys.executable, "-B", str(out / "reproduce.py")], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            man2 = json.loads((out / "figure_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(man1["data_hash"], man2["data_hash"])
        finally:
            cleanup_temp_dir(tmp)


if __name__ == "__main__":
    unittest.main()
