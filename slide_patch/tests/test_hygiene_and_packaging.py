import sys; sys.dont_write_bytecode = True
"""Packaging, runtime hygiene, Python 3.9+ AST safety, and pure-stdlib tests for sonar-slide-patch."""

import ast
import subprocess
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
ALLOWED_EXTENSIONS = {".md", ".py", ".json", ".txt", ".csv"}
FORBIDDEN_IMPORTS = {"urllib", "winreg", "ctypes", "socket", "http", "ftplib", "requests", "httpx", "cv2"}
EXPECTED_LINE1 = "import sys; sys.dont_write_bytecode = True"


class TestHygieneAndPackaging(unittest.TestCase):
    def _all_files(self):
        return [p for p in sorted(SKILL_ROOT.rglob("*")) if p.is_file() or p.is_symlink()]

    def test_allowed_extensions_no_symlinks_no_pycache_no_benchmarks(self) -> None:
        files = self._all_files()
        self.assertGreater(len(files), 10)
        self.assertLessEqual(len(files), 45)
        for p in files:
            rel = str(p.relative_to(SKILL_ROOT)).replace("\\", "/")
            self.assertFalse(p.is_symlink(), "Symlink forbidden: " + rel)
            self.assertNotIn("__pycache__", p.parts, "__pycache__ forbidden: " + rel)
            self.assertNotIn("benchmarks", p.parts, "benchmarks/ forbidden: " + rel)
            self.assertNotEqual(p.name, "BENCHMARK.md", "BENCHMARK.md forbidden")
            self.assertNotEqual(p.name, "LICENSE", "Extensionless LICENSE forbidden; use LICENSE.txt")
            self.assertIn(p.suffix.lower(), ALLOWED_EXTENSIONS, "Disallowed extension: " + rel)

    def test_total_package_size_under_1_5_mb(self) -> None:
        total_bytes = sum(p.stat().st_size for p in self._all_files() if p.is_file())
        self.assertLess(total_bytes, int(1.5 * 1024 * 1024))

    def test_all_files_utf8_no_bom_and_lf_only(self) -> None:
        for p in self._all_files():
            raw = p.read_bytes()
            rel = str(p.relative_to(SKILL_ROOT))
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM forbidden in " + rel)
            self.assertNotIn(b"\r\n", raw, "CRLF forbidden in " + rel)
            self.assertNotIn(b"\r", raw, "CR forbidden in " + rel)
            raw.decode("utf-8")

    def test_every_py_file_line_one_disables_bytecode(self) -> None:
        py_files = sorted(SKILL_ROOT.rglob("*.py"))
        self.assertGreater(len(py_files), 8)
        for p in py_files:
            lines = p.read_text(encoding="utf-8").split("\n")
            self.assertEqual(lines[0], EXPECTED_LINE1, "Bad line 1 in " + str(p.relative_to(SKILL_ROOT)))

    def test_no_forbidden_imports_anywhere(self) -> None:
        for p in sorted(SKILL_ROOT.rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, FORBIDDEN_IMPORTS, "Forbidden import in " + str(p))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, FORBIDDEN_IMPORTS, "Forbidden import-from in " + str(p))

    def test_no_forbidden_tempdir_calls_and_py39_ast_compatibility(self) -> None:
        for p in sorted(SKILL_ROOT.rglob("*.py")):
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(p))
            for node in ast.walk(tree):
                # Reject match/case (Python 3.10+)
                self.assertNotEqual(type(node).__name__, "Match", "match/case forbidden in " + str(p))
                # Reject from __future__ import annotations
                if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                    names = [a.name for a in node.names]
                    self.assertNotIn("annotations", names, "future annotations forbidden in " + str(p))
                # Reject forbidden tempfile factory calls
                if isinstance(node, ast.Attribute) and node.attr in ("Temporary" + "Directory", "mkd" + "temp"):
                    self.fail("Forbidden tempdir call " + node.attr + " in " + str(p))
                # Reject isinstance(x, A | B)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance":
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.BinOp) and isinstance(node.args[1].op, ast.BitOr):
                        self.fail("PEP 604 isinstance union forbidden in " + str(p))

    def test_skill_md_frontmatter_line_budget_and_closed_loop(self) -> None:
        skill_md = SKILL_ROOT / "SKILL.md"
        self.assertTrue(skill_md.exists())
        text = skill_md.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertGreaterEqual(len(lines), 80, "SKILL.md must be >= 80 lines; got " + str(len(lines)))
        self.assertLessEqual(len(lines), 105, "SKILL.md must be <= 105 lines; got " + str(len(lines)))
        self.assertEqual(lines[0], "---")
        self.assertIn("name: sonar-slide-patch", text)
        self.assertIn("description:", text)
        for token in ("inspect", "patch", "verify", "finalize", "--finalize-values"):
            self.assertIn(token, text)

    def test_submission_md_has_three_factual_sections(self) -> None:
        sub_md = SKILL_ROOT / "SUBMISSION.md"
        self.assertTrue(sub_md.exists())
        text = sub_md.read_text(encoding="utf-8")
        for heading in ("## Good Task", "## Good Artifact", "## Good Results"):
            self.assertIn(heading, text)
        self.assertIn("selftest/ocean_probes.py", text)

    def test_cli_help_runs_pure_stdlib_with_optional_libs_blocked(self) -> None:
        blocker = (
            "import sys; sys.dont_write_bytecode = True\n"
            "BLOCKED = {'pptx', 'openpyxl', 'lxml', 'yaml'}\n"
            "class _B:\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('blocked: ' + name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _B())\n"
            "import runpy\n"
            "target = sys.argv[1]\n"
            "sys.argv = [target, '--help']\n"
            "try:\n"
            "    runpy.run_path(target, run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    sys.exit(exc.code)\n"
        )
        cli = str(SKILL_ROOT / "tools" / "patch_sonar_deck.py")
        proc = subprocess.run([sys.executable, "-B", "-c", blocker, cli], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for subcmd in ("inspect", "patch", "verify", "finalize"):
            self.assertIn(subcmd, proc.stdout)


if __name__ == "__main__":
    unittest.main()
