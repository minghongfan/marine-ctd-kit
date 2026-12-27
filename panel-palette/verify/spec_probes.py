import sys; sys.dont_write_bytecode = True
"""Six local fault injections against one synthetic reaction panel."""
import json
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import workflow
finally:
    sys.path.pop(0)

PANEL = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 160">
<defs><marker id="head" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
<path d="M0 0L8 4L0 8Z"/></marker></defs>
<rect x="16" y="16" width="180" height="120" fill="teal"/>
<g><circle id="site" cx="42" cy="52" r="12"/><text x="65" y="56">Ni foam</text></g>
<path data-effect="activation" marker-end="url(#head)" d="M210 75 H280" fill="none"/>
<text x="290" y="76">CO2 at 320 K</text></svg>"""


def main():
    with workflow.scratch() as temp:
        src, work, out = (temp.resolve()/name for name in ("src", "work", "delivery"))
        src.mkdir()
        work.mkdir()
        workflow.save(src/"case.json", dict(case_id="Ni-73", output_contract={"figures":"array"}))
        workflow.save(src/"style.json", dict(palette=["navy"]))
        workflow.save(src/"assets_map.json", {"assets":{"site":"mesh.svg"}, "required_counts":{"site":1}})
        (src/"mesh.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
                                     b'<circle fill="#238811" cx="5" cy="5" r="4"/></svg>')
        (src/"reaction.svg").write_bytes(PANEL.encode())
        (src/"terms.csv").write_bytes(b"from,to\nNi foam,nickel support\n")
        before = workflow.snapshot(src)
        def run(script, expected):
            command = [sys.executable, "-B", SCRIPTS/script, "-i", src, "-w", work, "-o", out]
            proc = subprocess.run(command, capture_output=True)
            result = json.loads((out/"result.json").read_bytes())
            if proc.returncode != expected or result["status"] != ("partial" if expected else "completed"):
                raise AssertionError((proc.stderr, result))
            return result
        run("style_panels.py", 0)
        target = out/"reaction.svg"
        original = target.read_bytes()
        receipt = (out/"result.json").read_bytes()
        for label, old, new in (
                ("changed reaction temperature", b"320 K", b"390 K"),
                ("reversed activation path", b"M210 75 H280", b"M280 75 H210"),
                ("missing arrowhead", b"url(#head)", b"url(#ghost)"),
                ("changed catalyst asset", b"#238811", b"#CC7777"),
                ("off-palette node", b"#000080", b"#FF0000"),
                ("lost terminology", b"nickel support", b"nickel")):
            if old not in original:
                raise AssertionError("Missing injection target "+label)
            target.write_bytes(original.replace(old, new, 1))
            result = run("audit.py", 2)
            if "reaction.svg" not in str(result["uncertainty"]):
                raise AssertionError("An unrelated failure obscured the injected change")
            target.write_bytes(original)
            (out/"result.json").write_bytes(receipt)
            print("PASS", label)
        run("audit.py", 0)
        if workflow.snapshot(src) != before:
            raise AssertionError("Input changed")
    print("SPEC PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
