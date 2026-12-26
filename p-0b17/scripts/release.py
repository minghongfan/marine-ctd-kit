import sys; sys.dont_write_bytecode = True
import json
from pathlib import Path


def replay(plan, kind, hashes):
    """Freeze the exact offline tools and work plan, never the user's inputs or credentials."""
    tools = {p.name: p.read_text(encoding="utf-8") for p in sorted(Path(__file__).parent.glob("*.py"))}
    head = ("import sys; sys.dont_write_bytecode = True\n"
            "import argparse, hashlib, json, shutil, subprocess, tempfile\nfrom pathlib import Path\n"
            f"tools = {tools!r}\nplan = {plan!r}\nkind = {kind!r}\nhashes = {hashes!r}\n")
    return (head + r'''
import secrets, shutil
from contextlib import contextmanager

@contextmanager
def replay_scratch():
    folder = Path(tempfile.gettempdir())/("replay-"+secrets.token_hex(6))
    folder.mkdir(mode=0o700)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)

cli = argparse.ArgumentParser(description="Replay this run from the original read-only inputs into a new folder")
cli.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
cli.add_argument("-o", "--output", dest="o", type=Path, default=Path("replayed"))
cli.add_argument("--evidence", type=Path, default=Path(__file__).resolve().parent)
cli.add_argument("--prior", type=Path)
args = cli.parse_args()
for name, expected in hashes.items():
    path = args.i/name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        cli.error("Input differs from the reviewed source: " + name)
out = args.o.resolve()
if args.i.resolve() in (out, *out.parents):
    cli.error("Keep output outside the source tree")
out.mkdir(exist_ok=True, parents=True)
with replay_scratch() as tmp:
    root = Path(tmp)
    work = root/"work"
    work.mkdir()
    for name, text in tools.items():
        (root/name).write_bytes(text.encode("utf-8"))
    def run(name, *options):
        subprocess.run([sys.executable, "-B", root/name, "-i", args.i, "-w", work, "-o", out, *options],
                       check=True)
    (work/kind).write_bytes(json.dumps(plan, ensure_ascii=False).encode("utf-8"))
    if kind == "recipe.json":
        run("normalize.py")
        run("reconcile.py")
    else:
        if plan["route"] == "P":
            if not args.prior:
                cli.error("Supply the pre-repair PNG via --prior")
            shutil.copyfile(args.prior, work/"before.png")
        run("measure.py", "-p")
        for name in ("figure.png", "labels_check.json"):
            shutil.copyfile(args.evidence/name, out/name)
        run("proofread.py", "-z")
        run("proofread.py")
print(out/"result.json")
''').encode("utf-8")


def table(headers, rows):
    def cell(value):
        return str(value).replace("|", r"\|").replace("\r", " ").replace("\n", "<br>")
    def line(values):
        return "| " + " | ".join(map(cell, values)) + " |\n"
    return line(headers) + line(["---"]*len(headers)) + "".join(line(row) for row in rows)
