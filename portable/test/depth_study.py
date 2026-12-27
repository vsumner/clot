"""Run the pinned depth experiment on Apple Silicon through the real CLI."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from branches import revision
from depth_cases import Batch, KINDS
from depth_fixture import LAB, REV, focus, identifier, prepare
from depth_oracle import native_control
from trials import inventory

DATA = LAB / "results"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("action", choices=("fetch", "native"))
    parser.add_argument("kind", choices=(*KINDS, "mixed"), nargs="?", default="mixed")
    parser.add_argument("size", choices=(2, 4, 12, 20, 100), type=int, nargs="?", default=4)
    args = parser.parse_args()
    if args.action == "fetch":
        raw, archives = prepare(fetch=True)
        print(REV, len(raw), identifier(focus(raw)), sorted(archives))
        return
    batch = Batch(args.kind, args.size)
    source, start = revision(), inventory()
    DATA.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=LAB, suffix=".noindex") as temp:
        work = Path(temp).resolve()
        result = native_control(batch, work)
    assert revision() == source
    result.update(inputs=batch.inputs(), source=source, start=start, end=inventory())
    report = DATA / f"{args.action}-{batch.name}.json"
    report.with_suffix(".next").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    report.with_suffix(".next").replace(report)
    print(report, result["probes"])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    main()
