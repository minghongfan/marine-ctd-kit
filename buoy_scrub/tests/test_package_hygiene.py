import sys; sys.dont_write_bytecode = True
"""Package hygiene, Python 3.9+ AST compatibility, and pure-stdlib isolation tests."""

import ast
import os
import subprocess
import unittest
from pathlib import Path
from typing import List


_SKILL_ROOT = Path(__file__).resolve().parent.parent
_ALLOWED_EXTENSIONS = frozenset({".md", ".py", ".json", ".txt", ".csv"})
_FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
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
)
_FORBIDDEN_TEMPDIR_TOKENS = (
    "Temporary" + "Directory",
    "mk" + "dtemp",
)


def _iter_package_files() -> List[Path]:
    files = []  # type: List[Path]
    for root, dirs, filenames in os.walk(str(_SKILL_ROOT)):
        for fname in sorted(filenames):
            files.append(Path(root) / fname)
    return sorted(files)


class TestPackageHygiene(unittest.TestCase):
    def test_skill_md_frontmatter_and_line_count_under_105(self) -> None:
        skill_md = _SKILL_ROOT / "SKILL.md"
        self.assertTrue(skill_md.exists())
        lines = skill_md.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 50, "SKILL.md too short: %d lines" % len(lines))
        self.assertLessEqual(len(lines), 105, "SKILL.md too long: %d lines" % len(lines))
        self.assertEqual(lines[0], "---")
        self.assertIn("name: buoy-table-scrub", "\n".join(lines[:6]))
        self.assertIn("description:", "\n".join(lines[:6]))

    def test_skill_md_has_full_five_stage_closed_loop(self) -> None:
        text = (_SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8").lower()
        for stage in ("inspect", "plan", "build", "verify", "finalize"):
            self.assertIn(stage, text)
        self.assertIn("reproduce.py", text)
        self.assertIn("resources.yaml", text)

    def test_submission_md_has_three_sections_and_no_fabricated_scores(self) -> None:
        text = (_SKILL_ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
        self.assertIn("## Good Task", text)
        self.assertIn("## Good Artifact", text)
        self.assertIn("## Good Results", text)
        self.assertIn("selftest/ocean_probes.py", text)
        self.assertNotIn("official leaderboard score", text.lower())

    def test_no_benchmark_files_or_dirs(self) -> None:
        self.assertFalse((_SKILL_ROOT / "BENCHMARK.md").exists())
        self.assertFalse((_SKILL_ROOT / "benchmarks").exists())
        self.assertTrue((_SKILL_ROOT / "LICENSE.txt").exists())
        self.assertFalse((_SKILL_ROOT / "LICENSE").exists())

    def test_allowed_extensions_only_and_no_extensionless_or_symlinks(self) -> None:
        for root, dirs, filenames in os.walk(str(_SKILL_ROOT)):
            self.assertNotIn("__pycache__", dirs, "Found __pycache__ under " + root)
            for d in dirs:
                dp = Path(root) / d
                self.assertFalse(os.path.islink(str(dp)), "Symlink dir found: " + str(dp))
            for fname in filenames:
                fp = Path(root) / fname
                self.assertFalse(os.path.islink(str(fp)), "Symlink file found: " + str(fp))
                ext = fp.suffix.lower()
                self.assertNotEqual(ext, "", "Extensionless file forbidden: " + str(fp))
                self.assertIn(ext, _ALLOWED_EXTENSIONS, "Disallowed extension on: " + str(fp))

    def test_file_count_and_total_size_limits(self) -> None:
        files = _iter_package_files()
        self.assertLessEqual(len(files), 45, "Too many files: %d" % len(files))
        total_bytes = sum(f.stat().st_size for f in files)
        self.assertLess(total_bytes, 1_500_000, "Package exceeds 1.5 MB: %d bytes" % total_bytes)

    def test_utf8_no_bom_and_lf_only_every_file(self) -> None:
        for fp in _iter_package_files():
            raw = fp.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM found in: " + str(fp))
            self.assertNotIn(b"\r\n", raw, "CRLF found in: " + str(fp))
            self.assertNotIn(b"\r", raw, "CR found in: " + str(fp))
            raw.decode("utf-8")  # Must decode cleanly as UTF-8

    def test_every_py_file_line_one_dont_write_bytecode(self) -> None:
        py_files = [f for f in _iter_package_files() if f.suffix == ".py"]
        self.assertGreater(len(py_files), 0)
        for fp in py_files:
            lines = fp.read_text(encoding="utf-8").splitlines()
            self.assertGreater(len(lines), 0, "Empty .py file: " + str(fp))
            self.assertEqual(
                lines[0],
                "import sys; sys.dont_write_bytecode = True",
                "Line 1 mismatch in: " + str(fp),
            )

    def test_zero_forbidden_imports_across_package(self) -> None:
        for fp in [f for f in _iter_package_files() if f.suffix == ".py"]:
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, _FORBIDDEN_IMPORT_ROOTS, "Forbidden import in %s: %s" % (fp, top))
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, _FORBIDDEN_IMPORT_ROOTS, "Forbidden from-import in %s: %s" % (fp, top))

    def test_zero_forbidden_tempdir_tokens_across_package(self) -> None:
        for fp in _iter_package_files():
            text = fp.read_text(encoding="utf-8")
            for tok in _FORBIDDEN_TEMPDIR_TOKENS:
                self.assertNotIn(tok, text, "Forbidden temp-dir token found in: " + str(fp))

    def test_python_39_ast_compatibility_guard(self) -> None:
        match_cls = getattr(ast, "Match", None)
        for fp in [f for f in _iter_package_files() if f.suffix == ".py"]:
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in ast.walk(tree):
                if match_cls is not None and isinstance(node, match_cls):
                    self.fail("Python 3.10+ match/case syntax found in: " + str(fp))
                if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                    for alias in node.names:
                        self.assertNotEqual(
                            alias.name,
                            "annotations",
                            "from __future__ import annotations forbidden in: " + str(fp),
                        )
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance":
                    if len(node.args) >= 2:
                        for sub in ast.walk(node.args[1]):
                            if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                                self.fail("X | Y inside isinstance() found in: " + str(fp))

    def test_pure_stdlib_cli_help_with_optional_libs_blocked(self) -> None:
        blocker = (
            "import sys, runpy\n"
            "sys.dont_write_bytecode = True\n"
            "BLOCKED = {'yaml', 'numpy', 'pandas', 'scipy', 'chardet', 'charset_normalizer'}\n"
            "class _Blocker:\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name.split('.')[0] in BLOCKED:\n"
            "            raise ImportError('Blocked optional module: ' + name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _Blocker())\n"
            "target = sys.argv[1]\n"
            "sys.argv = [target, '--help']\n"
            "runpy.run_path(target, run_name='__main__')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", blocker, str(_SKILL_ROOT / "tools" / "scrub_buoy.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("inspect", proc.stdout)
        self.assertIn("scrub", proc.stdout)
        self.assertIn("verify", proc.stdout)
        self.assertIn("finalize", proc.stdout)


if __name__ == "__main__":
    unittest.main()
