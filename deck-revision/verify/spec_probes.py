import sys; sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
try:
    from workflow import scratch as case_scratch
finally:
    sys.path.pop(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"samples"))
try:
    import run_sample as demo
finally:
    sys.path.pop(0)


def main():
    cases = (
        ("Unsupported yield", lambda slide: slide["points"][0].update(value=99.8), "lacks support"),
        ("Repeated chart coordinate", lambda slide: slide["points"][1].update(point=1), "Ambiguous chart update"),
        ("Absent copper observation", lambda slide: slide["points"][1].update(point=3), "outside cached range"),
        ("Wrong speaking time", lambda slide: slide.update(seconds=61), "duration"),
        ("Missing catalyst label", lambda slide: slide["revise"][0].update(find="Platinum"), "missing"),
        ("Case identifier on cover", lambda slide: slide["revise"][0].update(write="FUEL-DEMO"), "cover"),
    )
    for label, fault, expected in cases:
        with case_scratch() as temp:
            paths = demo.setup(Path(temp))
            demo.invoke(paths, "edit")
            before = (paths[2]/"presentation.pptx").read_bytes()
            fault(paths[3]["sequence"][0])
            demo.save(paths[1]/"sequence.json", paths[3])
            result = demo.invoke(paths, "edit", good=False)
            if expected.lower() not in str(result["uncertainty"]).lower():
                raise AssertionError((label, result["uncertainty"]))
            if (paths[2]/"presentation.pptx").read_bytes() != before:
                raise AssertionError("Failed revision changed the verified deck")
    print("SPEC PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
