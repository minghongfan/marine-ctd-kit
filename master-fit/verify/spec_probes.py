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
    with case_scratch() as temp:
        paths = demo.setup(Path(temp))
        demo.invoke(paths, "migrate")
        file = paths[2]/"adapted.pptx"
        baseline = demo.unpack(file)
        member = "ppt/slides/slide1.xml"
        for fault, expected in (("master","Protected template"), ("temperature","Source text"),
                                ("geometry","explicit geometry"), ("size","14-28 pt"),
                                ("alignment","wrapping"), ("number","slide-number")):
            parts = dict(baseline)
            slide = demo.ET.fromstring(parts[member])
            title = next(s for s in slide.iter(demo.P+"sp") if "320 K" in "".join(s.itertext()))
            if fault == "master":
                parts["ppt/slideMasters/slideMaster1.xml"] += b"\n"
            elif fault == "temperature":
                label = next(title.iter(demo.A+"t"))
                label.text = label.text.replace("320 K", "370 K")
            elif fault == "geometry":
                frame = title.find(demo.P+"spPr/"+demo.A+"xfrm")
                frame.getparent().remove(frame)
            elif fault == "size":
                next(title.iter(demo.A+"rPr")).set("sz", "1300")
            elif fault == "alignment":
                next(title.iter(demo.A+"bodyPr")).set("anchor", "t")
            else:
                field = next(slide.iter(demo.A+"fld"))
                field.getparent().remove(field)
            parts[member] = demo.ET.tostring(slide)
            demo.pack(file, parts)
            result = demo.invoke(paths, "preflight", good=False)
            if expected.lower() not in str(result["uncertainty"]).lower():
                raise AssertionError((fault, result["uncertainty"]))
    print("SPEC PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
