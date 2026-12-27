"""Vary terminal consumers while pinning the project, compiler and the paired installers."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from branches import revision
from fan_cases import Batch
from fan_oracle import control
from trials import inventory
from ts_fixture import LAB, REV, TOOLS, identity
from ts_results import DIRECT

DATA = LAB / "fanout"
SPLIT = "/nix/store/snkaxk53lr2jvhd6qk761kzbv98l7vxy-clot-portable/bin/clot"


def path(label, batch, args):
    directory = DATA / ("source" if args.source_key else "repeat" if args.repeat_set else ".")
    jobs = 4 if label == "native" else args.jobs
    suffix = "" if jobs == 4 else f"-j{jobs}"
    return directory / f"{label}-{batch.name}{suffix}.json"


def run(args, batch, scratch, source, work, references):
    if args.action == "native":
        return control(batch, scratch)[1]
    split = args.cli.resolve(strict=True)
    assert str(split) == SPLIT
    comparison = {"source": split} if args.source_key else {"direct": Path(DIRECT).resolve(strict=True)}
    tools = {**comparison, "split": split}
    oracle = json.loads(path("native", batch, args).read_bytes())
    assert oracle["inputs"] == batch.inputs() and oracle["source"] == source
    assert oracle["references"] == references
    pins = dict(oracle=identity(oracle), tools={k: str(p) for k, p in tools.items()})
    if args.action == "qualify":
        from fan_daemon import qualify
        return dict(**qualify(batch, tools, oracle, scratch, work), **pins)
    from fan_pairs import paired
    profile = args.action == "profile"
    if not profile:
        assert not source["dirty"]
        preflight = json.loads(path("profile", batch, args).read_bytes())
        assert preflight["source"] == source and preflight["oracle"] == identity(oracle)
        assert preflight["tools"] == pins["tools"] and preflight["jobs"] == args.jobs and preflight["profiled"]
        assert [r["arm"] for r in preflight["samples"]] == list(tools)
        assert all(r["probe"]["typed"] == batch.size * batch.width for r in preflight["samples"])
    result = paired(batch, tools, oracle, profile=profile, trials=1 if profile else 6,
                    reverse=args.reverse, jobs=args.jobs)
    if not profile:
        assert {r["git"] for r in result["samples"]} == {r["git"] for r in preflight["samples"]}
        result["preflight"] = identity(preflight)
    return dict(**result, **pins)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("action", choices=("native", "profile", "pairs", "qualify"))
    parser.add_argument("kind", choices=("mixed", "types", "sweep"))
    parser.add_argument("--width", type=int, choices=range(1, 8), required=True)
    parser.add_argument("--size", type=int, choices=(2, 5, 20, 100), required=True)
    parser.add_argument("--stable", type=int, choices=range(21))
    parser.add_argument("--reverse", action="store_true", help="start a confirmatory series with split")
    parser.add_argument("--keep", action="store_true", help="keep both cohorts for local review")
    parser.add_argument("--jobs", type=int, choices=(4, 8), default=4, help="private Nix jobs per arm")
    dataset = parser.add_mutually_exclusive_group()
    dataset.add_argument("--repeat-set", action="store_true", help="record an independent validation series")
    dataset.add_argument("--source-key", action="store_true",
                         help="compare split against itself with provider source in its consumer build key")
    args = parser.parse_args()
    if (args.repeat_set or args.source_key) and args.action == "qualify":
        parser.error("supplementary series only use private stores")
    if args.source_key and args.jobs != 4:
        parser.error("source key controls require four jobs")
    if args.jobs != 4 and args.action not in ("profile", "pairs"):
        parser.error("--jobs applies only to private stores")
    if args.keep and args.action != "qualify":
        parser.error("--keep requires qualify")
    if args.reverse and args.action != "pairs":
        parser.error("--reverse is only for pairs")
    if (args.kind == "sweep") != (args.stable is not None) or (args.kind == "sweep" and args.size != 20):
        parser.error("sweep requires 20 branches and --stable, other groups take no --stable")
    references = {name: str((TOOLS / name).resolve(strict=True)) for name in ("node", "pnpm")}
    assert (LAB / "check-tools/node/bin/node").samefile(references["node"])
    batch = Batch(args.width, args.size, args.kind, args.stable)
    source, start = revision(), inventory()
    DATA.mkdir(exist_ok=True)
    path("native", batch, args).parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=DATA, suffix=".noindex") as temp:
        scratch = Path(temp).resolve()
        if args.keep:
            work = Path(mkdtemp(dir=DATA, prefix=batch.name + "-", suffix=".noindex")).resolve()
            print("Keeping", work)
        else:
            work = scratch
        result = run(args, batch, scratch, source, work, references)
    assert revision() == source
    result.update(source=source, upstream=REV, width=batch.width, size=batch.size, kind=batch.kind, stable=batch.stable)
    result.update(start=start, end=inventory(), references=references)
    label = "confirm" if args.reverse else args.action
    dest = path(label, batch, args)
    raw = json.dumps(result, indent=2) + "\n"
    if args.keep:
        (work / "result.json").write_text(raw)
    dest.write_text(raw)
    print("PASS", dest.name, identity(result))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    main()
