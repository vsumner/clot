"""Deliberate planner-output mutations against the host in the packaged CLI."""
from copy import deepcopy
from pathlib import Path
import sys


def verify(tool, workspace):
    sys.path.insert(0, str(tool.parent))
    from host import Compilation, capture, evaluate

    snapshot = capture(workspace, "frozen")
    good = evaluate(snapshot[0])

    def validate(answer):
        return Compilation(workspace, "frozen", snapshot=snapshot, answer=answer)

    assert validate(good).product == good["product"]
    checked = 0
    for key in ("os", "schema", "layout", "instances", "extra", "missing", "stale", "duplicate"):
        answer = deepcopy(good)
        zones = {z["id"]: z for z in answer["product"]["zones"]}
        packages = zones["compiler"]["packages"]
        if key == "os":
            packages["instances"][0]["os"] = ["linux"]
        elif key == "schema":
            del packages["schema"]
        elif key == "layout":
            zones["utils"]["packages"]["layout"] = packages["layout"]
        elif key == "instances":
            zones["utils"]["packages"]["instances"] = packages["instances"]
        elif key == "extra":
            zones["dom"]["imports"].append(zones["core"]["imports"][0])
        elif key == "missing":
            answer["evidence"].pop()
        elif key == "stale":
            answer["product"]["solution"][0]["upstream"] = "f" * 64
        else:
            answer["evidence"].append(answer["evidence"][0])
        try:
            validate(answer)
        except ValueError:
            checked += 1
        else:
            raise AssertionError(key)
    print(checked, "planner mutations rejected")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions")
    verify(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve(strict=True))
