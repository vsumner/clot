"""Vary terminal consumers while pinning the project, compiler and the paired installers."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from branches import revision
from fan_cases import Batch
from fan_oracle import control
from ts_fixture import LAB, REV, identity

DATA = LAB / "fanout"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("action", choices=("native",))
    parser.add_argument("kind", choices=("mixed", "types", "sweep"))
    parser.add_argument("--width", type=int, choices=range(1, 8), required=True)
    parser.add_argument("--size", type=int, choices=(2, 5, 20, 100), required=True)
    parser.add_argument("--stable", type=int, choices=range(21))
    args = parser.parse_args()
    if (args.kind == "sweep") != (args.stable is not None) or (args.kind == "sweep" and args.size != 20):
        parser.error("sweep requires 20 branches and --stable, other groups take no --stable")
    batch = Batch(args.width, args.size, args.kind, args.stable)
    source = revision()
    DATA.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=DATA, suffix=".noindex") as temp:
        scratch = Path(temp).resolve()
        _, result = control(batch, scratch)
    assert revision() == source
    result.update(source=source, upstream=REV, width=batch.width, size=batch.size, kind=batch.kind, stable=batch.stable)
    dest = DATA / f"{args.action}-{batch.name}.json"
    dest.write_text(json.dumps(result, indent=2) + "\n")
    print("PASS", dest.name, identity(result))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    main()
