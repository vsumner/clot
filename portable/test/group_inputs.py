import json
import os
import subprocess

from zones import packet_for, sources


def pins(run, live, retained, fixture):
    requests = []
    for folder in (live, retained):
        packet = packet_for(run, folder, fixture / "mirror")
        row = run.call(folder, "proof")["target"]
        requests.append(dict(snapshot=json.dumps(packet), mirror=str(folder), expected="/nix/store/" + row["root"],
                             expectedDrv="/nix/store/" + row["drv"]))
    prepared = run.cli.parents[1] / "share/clot/tree.nix"
    command = ["nix", "build", "--offline", "--no-substitute", "--no-link", "--json", "--file", prepared,
               "--arg-from-stdin", "snapshot", "trees"]
    for field in (None, "expected", "expectedDrv"):
        packet = [dict(item) for item in requests]
        if field:
            assert packet[0][field] != packet[1][field]
            packet[1][field] = packet[0][field]
        out = subprocess.run(command, env=run.env, capture_output=True, input=json.dumps(packet).encode(), timeout=90)
        if field:
            assert out.returncode and b"selected derivation differs from lock" in out.stderr
        else:
            assert not out.returncode
            trees = {(r["drvPath"], r["outputs"]["out"]) for r in json.loads(out.stdout)}
            assert trees == {(r["expectedDrv"], r["expected"]) for r in requests}


def frames(run, source, target):
    projects = [sources(source, run.work / f"large-{i}") for i in range(11)]
    for project in projects:
        lock = project / "typescript/package-lock.json"
        lock.write_bytes(lock.read_bytes().ljust(800000))
    assert sum((p / "typescript/package-lock.json").stat().st_size for p in projects) > 8 << 20
    args = [run.cli, "install-many", *(p / "app" for p in projects)]
    env = dict(run.env, PATH="/no-nix")
    data = json.loads(subprocess.check_output(args, env=env, timeout=60))["installs"]
    assert len(data) == len(projects)
    assert all(item["target"] == target and item["changed"] and item["route"] == "tracked" for item in data)
    anchor = (run.roots / target["root"]).lstat()
    assert all(os.path.samestat(anchor, (p / "app/node_modules").lstat()) for p in projects)
    lock = projects[-1] / "typescript/package-lock.json"
    lock.write_bytes(lock.read_bytes().ljust(1042000))
    refused = subprocess.run(args, env=env, capture_output=True, timeout=60)
    assert refused.returncode == 2 and not refused.stdout and b"oversized zone input" in refused.stderr, refused
    assert all(os.path.samestat(anchor, (p / "app/node_modules").lstat()) for p in projects)
    print("Batch accepted 11 bounded requests over 8 MiB together and refused an oversized final request.")
