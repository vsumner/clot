"""Run the public, scripts-disabled npm oracle in an isolated home."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

from fixture import FILES, HERE, TARGETS, expected, host, prepare, sri

DENY = r"""(version 1)(allow default)(deny network*)
(deny file-read-data (subpath "/Users"))(allow file-read-data (subpath (param "WORK")))
(deny file-write* (subpath "/Users"))(allow file-write* (subpath (param "WORK")))"""


def sandbox(work):
    if host() == "aarch64-darwin":
        return ["/usr/bin/sandbox-exec", "-D", "WORK=" + str(work), "-p", DENY]
    return [sys.executable, "-B", HERE / "test/no_network.py"]


def invocation(work, *cmd):
    home = work / "home"
    home.mkdir(exist_ok=True)
    env = dict(HOME=str(home), PATH=os.environ["PATH"], LC_ALL="C", CI="true",
               npm_config_userconfig="/dev/null", npm_config_globalconfig=str(home / "empty"),
               npm_config_cache=str(home / "cache"), NO_UPDATE_NOTIFIER="1", npm_config_update_notifier="false",
               npm_config_ignore_scripts="true", npm_config_offline="true")
    return [*sandbox(work), *cmd], env


def execute(work, cwd, *cmd):
    args, env = invocation(work, *cmd)
    proc = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=90)
    if proc.returncode:
        raise RuntimeError(f"{cmd[0]} ({proc.returncode}) {proc.stderr[-1400:]}")
    return proc.stdout.strip()


def tarball(fixture, entry):
    name = base64.b64decode(entry["integrity"][7:], validate=True).hex() + ".tgz"
    return fixture / "mirror" / name


def seed_cache(fixture, work, extra=()):
    data = json.loads((fixture / "package-lock.json").read_bytes())["packages"]
    archives = [tarball(fixture, data["node_modules/" + k]) for k in sorted(expected(host()))]
    local = work / "seed"
    local.mkdir()
    copies = [shutil.copyfile(p, local / p.name) for p in (*archives, *extra)]
    execute(work, work, "npm", "cache", "add", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", *copies)


def project(fixture, target):
    target.mkdir()
    for f in FILES:
        shutil.copyfile(fixture / f, target / f)


NPM_CI = ("npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
          "--include=dev", "--include=optional")


def npm(work, target):
    execute(work, target, *NPM_CI)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def payloads(fixture, target, runtime=None):
    """Check all installed bytes before allowing the fixture probe to load esbuild."""
    for name, digest in FILES.items():
        assert sha((target / name).read_bytes()) == digest
    data = json.loads((target / "package-lock.json").read_bytes())["packages"]
    return compare_files(fixture, runtime or target, data, expected(host()))


def compare_files(fixture, runtime, data, names):
    modules = runtime / "node_modules"
    result = {}
    for name in sorted(names):
        entry = data[f"node_modules/{name}"]
        path = tarball(fixture, entry)
        assert sri(path.read_bytes(), "sha512") == entry["integrity"]
        source = {}
        with tarfile.open(path, "r:gz") as archive:
            for item in archive:
                if item.isfile():
                    source[item.name.split("/", 1)[1]] = sha(archive.extractfile(item).read())
        folder = (modules / name).resolve(strict=True)
        nested = folder / "node_modules"
        if nested.exists() or nested.is_symlink():
            assert nested.is_dir() and not nested.is_symlink()
            allowed = set(entry.get("dependencies", {})) | set(entry.get("optionalDependencies", {}))
            for link in nested.rglob("*"):
                rel = link.relative_to(nested).as_posix()
                if "/" not in rel and rel.startswith("@"):
                    assert link.is_dir() and not link.is_symlink()
                else:
                    assert rel in allowed and link.is_symlink() and link.samefile(modules / rel)
        actual = {}
        for file in folder.rglob("*"):
            rel = file.relative_to(folder)
            if rel.parts[0] == "node_modules":
                continue
            assert not file.is_symlink() and (file.is_file() or file.is_dir())
            if file.is_file():
                actual[rel.as_posix()] = sha(file.read_bytes())
        assert source == actual, "installed bytes differ from the pinned archive for " + name
        result[name] = [len(source), sha(json.dumps(actual, sort_keys=True).encode())]
    return result


def observe(fixture, work, target, runtime=None):
    payload = payloads(fixture, target, runtime)
    js = (HERE / "test/oracle.cjs").read_text()
    report = json.loads(execute(work, runtime or target, "node", "-e", js))
    system = host()
    assert set(report["observed"]) == expected(system)
    assert len(report["edges"]) == len(expected(system)) + 1
    assert report["observed"]["esbuild"] == "0.25.5"
    assert report["observed"]["@esbuild/" + "-".join(TARGETS[system])] == "0.25.5"
    return dict(system=system, packages=payload, **report)


def fault_checks(fixture, work, target):
    binary = target / "node_modules" / ("@esbuild/" + "-".join(TARGETS[host()])) / "bin/esbuild"
    original = binary.read_bytes()
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        saved = binary.rename(Path(tmp) / "original")
        try:
            for fault in ("missing", "changed"):
                if fault == "changed":
                    binary.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                try:
                    payloads(fixture, target)
                except AssertionError as e:
                    assert "@esbuild/" in str(e)
                else:
                    raise AssertionError(f"{fault} esbuild binary accepted")
        finally:
            saved.replace(binary)


def reference(fixture, work):
    prepare(fixture)
    seed_cache(fixture, work)
    target = work / "native"
    project(fixture, target)
    npm(work, target)
    fault_checks(fixture, work, target)
    return observe(fixture, work, target)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run reference.py FIXTURE without -O")
    inputs = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=inputs.parent) as path:
        print(json.dumps(reference(inputs, Path(path)), indent=2))
