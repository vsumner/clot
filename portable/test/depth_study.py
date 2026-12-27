"""Run the pinned depth experiment on Apple Silicon through the real CLI."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from branches import revision
from depth_cases import Batch, KINDS
from depth_fixture import LAB, REV, focus, identifier, prepare
from depth_oracle import native_control
from trials import inventory
from ts_fixture import identity

DATA = LAB / "results"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("action", choices=("fetch", "native", "qualify", "check"))
    parser.add_argument("kind", choices=(*KINDS, "mixed"), nargs="?", default="mixed")
    parser.add_argument("size", choices=(2, 4, 12, 20, 100), type=int, nargs="?", default=4)
    parser.add_argument("--uneven", action="store_true", help="add the two synthetic fourth-level consumers")
    parser.add_argument("--keep", action="store_true", help="retain both cohorts under .lab/depth")
    args = parser.parse_args()
    if args.keep and args.action != "qualify":
        parser.error("--keep requires qualify")
    if args.action == "fetch":
        raw, archives = prepare(fetch=True)
        print(REV, len(raw), identifier(focus(raw)), sorted(archives))
        return
    batch = Batch(args.kind, args.size, args.uneven)
    source, start = revision(), inventory()
    DATA.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=LAB, suffix=".noindex") as temp:
        work = Path(temp).resolve()
        if args.action == "native":
            result = native_control(batch, work)
        else:
            tools = {k: (args.cli.parents[2] / d / "bin/clot").resolve(strict=True)
                     for k, d in (("direct", "clot"), ("layered", "layered"))}
            if args.action == "check":
                from depth_safety import check
                check(tools, work)
                return
            oracle = json.loads((DATA / f"native-{batch.name}.json").read_bytes())
            assert oracle["inputs"] == batch.inputs() and oracle["source"] == source
            if batch.size == 100:
                assert not source["dirty"]
            pins = dict(tools={k: str(v) for k, v in tools.items()}, oracle=identity(oracle))
            from depth_daemon import qualify
            if args.keep:
                work = Path(mkdtemp(dir=LAB, prefix=batch.name + "-", suffix=".noindex")).resolve()
                print("Keeping", work)
            result = qualify(batch, tools, oracle, work, trials=6 if batch.size == 100 else 1)
            result.update(**pins, kept=str(work) if args.keep else None)
    assert revision() == source
    result.update(inputs=batch.inputs(), source=source, start=start, end=inventory())
    report = DATA / f"{args.action}-{batch.name}.json"
    report.with_suffix(".next").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    report.with_suffix(".next").replace(report)
    print(report, result.get("probes", "verified"))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    main()
