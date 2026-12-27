import sys; sys.dont_write_bytecode = True
import json
from pathlib import Path


def replay(plan, kind, hashes):
    """Freeze the exact offline tools and work plan, never the user's inputs or credentials."""
    tools = {p.name: p.read_text(encoding="utf-8") for p in sorted(Path(__file__).parent.glob("*.py"))}
    head = ("import sys; sys.dont_write_bytecode = True\n"
            "import argparse, hashlib, json, secrets, shutil, subprocess, tempfile\nfrom pathlib import Path\n"
            f"tools = {tools!r}\nplan = {plan!r}\nkind = {kind!r}\nhashes = {hashes!r}\n")
    return (head + r'''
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
if any(p.is_symlink() for p in (args.o, *args.o.parents, *args.o.rglob("*"))):
    cli.error("Use a release directory without links")
if args.i.resolve() in (out, *out.parents):
    cli.error("Keep output outside the source tree")
out.mkdir(exist_ok=True, parents=True)
root = Path(tempfile.gettempdir())/("label-replay-"+secrets.token_hex(6))
root.mkdir(mode=0o700)
try:
    work = root/"work"
    work.mkdir()
    for name, text in tools.items():
        (root/name).write_bytes(text.encode("utf-8"))
    def run(name, *options):
        subprocess.run([sys.executable, "-B", root/name, "-i", args.i, "-w", work, "-o", out, *options],
                       check=True)
    (work/kind).write_bytes(json.dumps(plan, ensure_ascii=False).encode("utf-8"))
    if plan.get("route") == "P":
        if not args.prior:
            cli.error("Supply the pre-repair PNG via --prior")
        shutil.copyfile(args.prior, work/"before.png")
    run("measure.py", "-p")
    sys.path.insert(0, str(root))
    import measure
    figure, labels = measure.file_names(measure.read_case(args.i))
    # Replay validates the delivered pixels. Reapplying restoration would feather twice.
    for name in (figure, labels):
        source = args.evidence/name
        if source.resolve() != (out/name).resolve():
            measure.save(out/name, source.read_bytes())
    if not figure.lower().endswith(".svg"):
        run("proofread.py", "-z")
    run("proofread.py")
finally:
    shutil.rmtree(root, ignore_errors=True)
print(out/"result.json")
''').encode("utf-8")


def table(headers, rows):
    def cell(value):
        return str(value).replace("|", r"\|").replace("\r", " ").replace("\n", "<br>")
    def line(values):
        return "| " + " | ".join(map(cell, values)) + " |\n"
    return line(headers) + line(["---"]*len(headers)) + "".join(line(row) for row in rows)


def verify_release():
    """Reopen a completed delivery using the frozen plan, original inputs and paired views."""
    import argparse
    import measure
    from proofread import EXTRAS, audit, release_paths
    args = measure.roots(argparse.ArgumentParser(description="Verify an existing label-proof delivery"))
    case = measure.checkpoint(args, "Release verification pending")
    spec = measure.load(args.w / "lettering.json")
    _, _, permitted = release_paths(case, spec)
    if permitted is not None:
        clutter = sorted(name for name in EXTRAS if name not in permitted and (args.o / name).is_file())
        measure.demand(not clutter, "Unexpected unrequested files in output: " + ", ".join(clutter))
    audit(args, case)
    return 0


if __name__ == "__main__":
    from guard import protect
    sys.exit(2 if protect(verify_release, rewrite=False) else 0)
