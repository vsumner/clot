import argparse
import base64
import json
import tarfile

from branch_records import BASE, DATA, packages, qualify, sha, stamp
from branch_results import builds, read
from branch_stats import performance, profile, retained, tuning
from fixture import FILES, HERE, ROOT, sri
from unified_controls import rejected


def verify_archives():
    fixture = ROOT / ".lab/portable/fixture"
    lock = (fixture / "package-lock.json").read_bytes()
    assert sha(lock) == FILES["package-lock.json"]
    table = json.loads(lock)["packages"]
    payloads = packages().payloads["typescript"]
    pins = json.loads((HERE / "test/ts_releases.json").read_bytes())
    expected = {table["node_modules/" + name]["integrity"]: row for name, row in payloads[BASE].items()}
    expected.update({pin: payloads[v]["get-tsconfig"] for v, pin in pins.items()})
    assert len(expected) == 22
    for integrity, row in expected.items():
        assert integrity.startswith("sha512-")
        path = fixture / "mirror" / (base64.b64decode(integrity[7:], validate=True).hex() + ".tgz")
        assert path.is_file() and not path.is_symlink() and sri(path.read_bytes(), "sha512") == integrity
        with tarfile.open(path, "r:gz") as archive:
            files = {item.name.split("/", 1)[1]: sha(archive.extractfile(item).read())
                     for item in archive if item.isfile()}
        assert [len(files), stamp(files)] == row, path.name
    return len(expected)


def test(folder):
    two, full = read(folder, 2), read(folder, 100)
    registry = packages()

    def record(d):
        return qualify(d, 2, registry)

    def edits(d):
        return d["clot"]["branches"]["edit-001"]

    def wrong_hash(d):
        d["npm"]["main"]["oracle"] = d["clot"]["branches"]["main"]["oracle"] = "b" * 64

    record(two)
    count = sum(rejected(record, two, mutation) for mutation in [
        lambda d: d["npm"]["edit-001"]["orders"]["binding/lib"]["lib"].pop(),
        lambda d: d["npm"]["main"]["ci"]["typescript"].update(code=1),
        lambda d: edits(d)["install"].update(code=1),
        lambda d: edits(d)["install"].update(code=False),
        lambda d: d["source"].update(dirty=0),
        lambda d: edits(d)["direct"].update(drv=d["clot"]["branches"]["main"]["target"]["drv"]),
        lambda d: edits(d).update(observed="a" * 64),
        lambda d: d["git"]["branches"]["edit-001"]["locks"].reverse(),
        lambda d: d["git"]["branches"]["edit-001"].update(commit="e" * 40),
        lambda d: d.update(leases=2),
        lambda d: d["clot"]["objects"][d["clot"]["base"]["lib/reader"]].update(
            references=[d["clot"]["base"]["binding/provider"]]),
        lambda d: d["clot"]["base"].pop("app"),
        lambda d: edits(d).update(outputs={}),
        lambda d: d.update(cli="wrong"),
        lambda d: edits(d)["target"].update(system="x86_64-linux"),
        lambda d: edits(d)["target"].update(plan_sha256="e" * 64),
        lambda d: d["git"]["files"].update({"lib/index.js": "d" * 64}),
        wrong_hash,
    ])
    count += rejected(lambda r: qualify(two, 2, r), registry,
                      lambda r: r.pins["4.7.5"].update({"get-tsconfig": r.pins["4.7.6"]["get-tsconfig"]}))
    count += rejected(lambda r: qualify(two, 2, r), registry,
                      lambda r: r.pins[BASE].update(esbuild=r.pins[BASE]["tsx"]))
    calibration = read(folder, "tuning")
    width, _ = tuning(full, calibration)
    trials = read(folder, "trials-2")

    def timed(d):
        return performance(two, d, 2, width)

    timed(trials)
    for change in (
        dict(receipt="a" * 64), dict(ms=True), dict(cpuMs=float("nan")), dict(errors=1), dict(builds=1),
        dict(pathChanges=1), dict(checked=[]), dict(calls=2), dict(calls=True), dict(workers=5),
    ):
        count += rejected(timed, trials, lambda d: d["samples"][1].update(change))
    count += rejected(timed, trials, lambda d: d["end"].update(node="0"))
    count += rejected(timed, trials, lambda d: d["start"].update(load=[0, 1, float("inf")]))
    count += rejected(timed, trials, lambda d: d["samples"].sort(key=lambda r: r["phase"]))
    count += rejected(lambda d: tuning(full, d), calibration, lambda d: d["samples"][3].update(position=0))

    traces = read(folder, "profile")
    profile(full, traces)
    count += rejected(lambda d: profile(full, d), traces,
                      lambda d: d["samples"]["batch-admit"]["spans"].pop("capture"))
    count += rejected(lambda d: profile(full, d), traces,
                      lambda d: d["samples"]["plain-admit"]["spans"]["nix build"].pop("sumMs"))
    count += rejected(lambda d: profile(full, d), traces,
                      lambda d: d["samples"]["batch-admit"]["spans"]["nix build"].update(spanMs=0.1))
    count += rejected(lambda d: profile(full, d), traces,
                      lambda d: d["samples"]["batch-admit"]["spans"]["nix-store"].update(spanMs=0.1))
    probes = read(folder, "retained")
    retained(full, probes)
    count += rejected(lambda d: retained(full, d), probes, lambda d: d["calibration"].pop())
    count += rejected(lambda d: retained(full, d), probes, lambda d: d["clients"].update(groups=1))
    count += rejected(lambda d: retained(full, d), probes, lambda d: d["samples"][0].update(nix=1))
    count += rejected(lambda d: retained(full, d), probes,
                      lambda d: next(s for s in d["samples"] if s["arm"] == "groups").update(calls=1))
    count += rejected(lambda d: retained(full, d), probes,
                      lambda d: next(s for s in d["samples"] if s["arm"] == "groups").update(ms=0.1))
    count += rejected(lambda d: retained(full, d), probes, lambda d: d["prime"].update(driverCpuMs=1e8))
    empty = read(folder, "builds")
    builds(full, empty)
    count += rejected(lambda d: builds(full, d), empty, lambda d: d["staged"].pop())
    count += rejected(lambda d: builds(full, d), empty, lambda d: d["grouped"][1].update(builds=0))
    count += rejected(lambda d: builds(full, d), empty, lambda d: d.update(groupedDigest="bad"))
    count += rejected(lambda d: builds(full, d), empty,
                      lambda d: d.update(groupedDigest="g" * 64, stagedDigest="g" * 64))
    return count


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--archives", action="store_true", help="also check the prepared public tarballs offline")
    args = parser.parse_args()
    print("Rejected", test(DATA), "corrupted branch records.")
    if args.archives:
        print("Matched", verify_archives(), "pinned archives to the recorded file inventories.")
