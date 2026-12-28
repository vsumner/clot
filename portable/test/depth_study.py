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


def publish(report, result, *, protected):
    with TemporaryDirectory(dir=report.parent) as directory:
        pending = Path(directory) / report.name
        pending.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        if protected:
            report.hardlink_to(pending)
        else:
            pending.replace(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("action", choices=("fetch", "native", "qualify", "check", "profile", "pairs"))
    parser.add_argument("kind", choices=(*KINDS, "mixed"), nargs="?", default="mixed")
    parser.add_argument("size", choices=(2, 4, 12, 20, 100), type=int, nargs="?", default=4)
    parser.add_argument("--uneven", action="store_true", help="add the two synthetic fourth-level consumers")
    parser.add_argument("--keep", action="store_true", help="retain both cohorts under .lab/depth")
    parser.add_argument("--control", choices=("base", "cost", "source"), default="base")
    parser.add_argument("--jobs", choices=(4, 8), default=4, type=int, help="private Nix store jobs")
    parser.add_argument("--reverse", action="store_true", help="reverse the first timed pair and alternate")
    args = parser.parse_args()
    if args.action not in ("profile", "pairs") and (args.control != "base" or args.reverse or args.jobs != 4):
        parser.error("controls require profile or pairs")
    if args.reverse and args.action != "pairs":
        parser.error("--reverse requires pairs")
    if args.kind == "mixed" and args.size < 4 and args.action not in ("fetch", "check"):
        parser.error("mixed requires at least four worktrees")
    if args.control == "cost" and (not args.uneven or args.kind != "leaf"):
        parser.error("cost control requires leaf edits with --uneven")
    if args.keep and args.action != "qualify":
        parser.error("--keep requires qualify")
    if args.action == "fetch":
        raw, archives = prepare(fetch=True)
        print(REV, len(raw), identifier(focus(raw)), sorted(archives))
        return
    batch = Batch(args.kind, args.size, args.uneven)
    source, start = revision(), inventory()
    DATA.mkdir(parents=True, exist_ok=True)
    label = batch.name if args.control == "base" else f"{args.control}-{batch.name}"
    if args.jobs != 4:
        label += f"-j{args.jobs}"
    suffix = "-reverse" if args.reverse else ""
    report = DATA / f"{args.action}-{label}{suffix}.json"
    protected = batch.size in (20, 100) or args.action == "pairs"
    if protected:
        assert not source["dirty"], "commit the measured revision before scaling"
        if report.exists():
            raise FileExistsError(f"{report} exists. Preserve the prior receipts before rerunning.")

    def load(action, key, expected):
        result = json.loads((DATA / f"{action}-{key}.json").read_bytes())
        assert all(result[k] == v for k, v in expected.items())
        return result

    common = dict(schema=1, source=source, inputs=batch.inputs(), size=batch.size,
                  kind=batch.kind, uneven=batch.uneven)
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
            oracle = load("native", batch.name, common)
            pins = dict(tools={k: str(v) for k, v in tools.items()}, oracle=identity(oracle))
            if args.action == "qualify":
                from depth_daemon import qualify
                if args.keep:
                    work = Path(mkdtemp(dir=LAB, prefix=batch.name + "-", suffix=".noindex")).resolve()
                    print("Keeping", work)
                result = qualify(batch, tools, oracle, work, trials=6 if batch.size == 100 else 1)
                result.update(kept=str(work) if args.keep else None)
            else:
                from depth_pairs import paired
                daemon = load("qualify", batch.name, common | pins)
                pins["qualification"] = identity(daemon)
                if args.action == "pairs":
                    from depth_evidence import check_daemon, check_native, paired as verify_samples
                    check_native(oracle)
                    check_daemon(oracle, daemon)
                    profile = load("profile", label, common | pins)
                    verify_samples(oracle, daemon, profile, args.control, args.jobs, True)
                    pins["trace"] = identity(profile)
                result = paired(batch, tools, oracle, daemon, profile=args.action == "profile",
                                control=args.control, reverse=args.reverse, jobs=args.jobs)
            result.update(**pins)
    assert revision() == source
    result.update(**common, start=start, end=inventory())
    publish(report, result, protected=protected)
    print(report, identity(result), result.get("probes", "verified"))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    main()
