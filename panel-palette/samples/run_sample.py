import sys; sys.dont_write_bytecode = True
import json
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)
from xml.etree import ElementTree

TOOLS = Path(__file__).resolve().parents[1]/"scripts"


def main():
    with case_scratch() as folder:
        source, work, final = [Path(folder)/n for n in ("input", "work", "output")]
        source.mkdir()
        def write(name, data):
            if not isinstance(data, str):
                data = json.dumps(data, ensure_ascii=False)
            (source/name).write_bytes(data.encode())
        write("case.json", {"case_id": "Ni-320", "output_contract": {"figures": "array", "total": "integer"}})
        write("task.md", "Standardize the two catalyst cards and preserve reaction kinetics.")
        write("style.json", {"palette": ["#BFDDE7"], "font_size": 14, "stroke_width": 1.8, "radius": 5})
        write("terms.csv", "from,to\nNi foam,nickel foam\n")
        write("assets_map.json", {"assets": {"Ni foam": "mesh.svg"}, "required_counts": {"Ni foam": 2}})
        write("mesh.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20">'
              '<circle cx="10" cy="10" r="9" fill="#317D9F"/><circle cx="10" cy="10" r="4" fill="#EABA4A"/></svg>')
        for gas in ("CO₂", "H₂"):
            write(gas+".svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 330 140">'
                  '<style>:root{--paper:#fff}.card{fill:var(--paper);stroke:#666}</style>'
                  '<rect class="card" x="8" y="8" width="314" height="124"/>'
                  '<g><rect x="22" y="25" width="28" height="28"/><text x="64" y="45">Ni foam</text></g>'
                  f'<text x="24" y="94">{gas} conversion at 320 K</text></svg>')
        subprocess.run([sys.executable, "-B", TOOLS/"style_panels.py", "--inspect",
                        "-i", source, "-w", work, "-o", final], check=True)
        if final.exists() or not (work/"starter.json").is_file() or not (work/"series_digest.md").is_file():
            raise RuntimeError("Inspection must write the starter and digest only in work")
        for script in ("style_panels.py", "audit.py"):
            subprocess.run([sys.executable, "-B", TOOLS/script, "-i", source, "-w", work, "-o", final], check=True)
        state = json.loads((final/"result.json").read_bytes())
        if state["status"] != "completed" or not state["all_present"] or state["total"] != 2:
            raise RuntimeError("Unexpected delivery result")
        for name in state["figures"]:
            root = ElementTree.parse(final/name).getroot()
            if len(root.findall(".//{*}use")) != 1 or "nickel foam" not in "".join(root.itertext()):
                raise RuntimeError("Asset or terminology mismatch")
        print("Verified two catalyst panels, two mounted symbols and the independent disk audit.")


if __name__ == "__main__":
    main()
