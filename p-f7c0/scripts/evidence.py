import sys; sys.dont_write_bytecode = True
"""Write an evidence table, row ledger and a self-contained offline replay."""
import csv
import io
from pathlib import Path
from workflow import save, snapshot


def program(spec, plan, commands, src):
    tools = {p.name:p.read_text(encoding="utf-8") for p in sorted(Path(__file__).parent.glob("*.py"))}
    header = ("import sys; sys.dont_write_bytecode = True\n"
              "import argparse, json, secrets, tempfile, shutil, subprocess, hashlib\nfrom pathlib import Path\n"
              f"tools={tools!r}\nspec={spec!r}\nplan={plan!r}\ncommands={commands!r}\ninputs={snapshot(src)!r}\n")
    return (header+r'''
cli = argparse.ArgumentParser(description="Rebuild verified evidence from the original input tree")
cli.add_argument("-i", "--input", dest="i", type=Path, default=Path("/input"))
cli.add_argument("-o", "--output", dest="o", type=Path, default=Path("replayed"))
args = cli.parse_args()
for name, checksum in inputs.items():
    if hashlib.sha256((args.i/name).read_bytes()).hexdigest() != checksum:
        cli.error("Input changed: "+name)
root = Path(tempfile.gettempdir())/("replay-"+secrets.token_hex(6))
root.mkdir(mode=0o700)
try:
    for name, source in tools.items():
        (root/name).write_bytes(source.encode("utf-8"))
    work = root/"work"
    work.mkdir()
    (work/spec).write_bytes(json.dumps(plan, ensure_ascii=False).encode("utf-8"))
    for command in commands:
        result = subprocess.run([sys.executable, "-B", root/command[0], *command[1:],
                                 "-i", args.i, "-w", work, "-o", args.o])
        if result.returncode:
            raise SystemExit(2)
finally:
    shutil.rmtree(root, ignore_errors=True)
''').encode()


def evidence(args, spec, plan, verified, create):
    if spec == "figure.json":
        commands = [["draw.py"], ["calibrate.py"]]
        title = "Plot evidence"
        text = (args.o/"caption.md").read_text(encoding="utf-8")
        if "auto_selection" in plan:
            choice = plan["auto_selection"]
            text += "\nSelected " + plan["kind"] + ". " + choice["reason"] + "\n"
            text += "".join("- " + note + "\n" for note in choice["warnings"])
        labels = ["Source row", "Group", "Plotted x", "Response", "Decision"]
        rows = [[number,g["label"],x,y,"included"] for g in verified["groups"] for number,x,y in g["points"]]
        rows.extend([number,"","","","missing coordinate or group"] for number in verified["excluded"])
        rows.sort(key=lambda r:r[0])
    else:
        commands = [["compose.py"] + (["-n"] if verified["rendering"] == "wireframe" else []), ["trace.py"]]
        title = "Paper briefing evidence"
        text = "Preview method — "+verified["rendering"]+".\n"
        labels = ["Slide","Paper page","Claim","Source passage","Seconds"]
        rows = [[v[k] for k in ("position","page","claim","passage","seconds")] for v in verified["pages"]]
    def line(row):
        return "| "+" | ".join(str(v).replace("|",r"\|").replace("\n"," ") for v in row)+" |\n"
    report = "# "+title+"\n\n"+text+"\n"+line(labels)+line(["---"]*len(labels))
    report += "".join(line(row) for row in rows)
    table = io.StringIO(newline="")
    csv.writer(table, lineterminator="\n").writerows([labels, *rows])
    for name, data in (("report.md", report.encode()), ("audit.csv", table.getvalue().encode()),
                       ("reproduce.py", program(spec, plan, commands, args.i))):
        path = args.o/name
        if create:
            save(path, data)
        if path.read_bytes() != data:
            raise ValueError("Evidence differs from source: "+name)
