import argparse
import base64
import contextlib
import gzip
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
ISOLATED = "CLOT_TEST_PACKAGE" in os.environ
PACKAGE = Path(os.environ.get("CLOT_TEST_PACKAGE", ROOT / ".clot/build"))
if ISOLATED and (not PACKAGE.is_absolute() or PACKAGE.parent != Path(os.environ["NIX_STORE_DIR"])
                 or PACKAGE.parent.parent.parent != ROOT or not PACKAGE.parent.parent.name.startswith("store-test-")
                 or not os.environ.get("NIX_REMOTE", "").startswith(f"local?store={PACKAGE.parent}&")):
    raise RuntimeError("unexpected isolated package or store")
PORT = 48737
REGISTRY = f"http://127.0.0.1:{PORT}"
LOCKS = {"npm": "package-lock.json", "pnpm": "pnpm-lock.yaml", "bun": "bun.lock"}
CASES = {
    "base": {"clot-a": "1.0.0", "clot-b": "1.0.0"},
    "change": {"clot-a": "1.0.0", "clot-b": "1.1.0"},
    "peers": {"clot-red": "1.0.0", "clot-blue": "1.0.0"},
}


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def archive(manifest, module, stamp, *, entry="index.js", extra=(), compression=9):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, data in [("package.json", encode(manifest)), (entry, module.encode()), *extra]:
            info = tarfile.TarInfo("package/" + path)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=stamp, compresslevel=compression) as f:
        f.write(buf.getvalue())
    return out.getvalue()


def registry_data(stamp, extend=None, *, pack=archive):
    files, packages = {}, {}

    def add(name, version, body, **fields):
        manifest = dict(name=name, version=version, **fields)
        data = pack(manifest, f"module.exports = {body};\n", stamp)
        path = f"/{name}/-/{name}-{version}.tgz"
        files[path] = data
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        metadata = packages.setdefault(name, {"name": name, "versions": {}, "time": {}})
        metadata["versions"][version] = dict(manifest, dist=dict(tarball=REGISTRY + path, integrity=integrity))
        metadata["dist-tags"] = {"latest": version}
        metadata["time"][version] = "2020-01-01T00:00:00.000Z"

    for v in ["1.0.0", "2.0.0"]:
        add("clot-leaf", v, repr(v))
    for name, v, leaf in [("clot-a", "1.0.0", "1.0.0"), ("clot-b", "1.0.0", "2.0.0"),
                          ("clot-b", "1.1.0", "2.0.0")]:
        add(name, v, f"'{v}/' + require('clot-leaf')", dependencies={"clot-leaf": leaf})
    add("clot-adapter", "1.0.0", "require('clot-leaf')", peerDependencies={"clot-leaf": "*"})
    for name, leaf in [("clot-red", "1.0.0"), ("clot-blue", "2.0.0")]:
        add(name, "1.0.0", "'1.0.0/' + require('clot-adapter')",
            dependencies={"clot-adapter": "1.0.0", "clot-leaf": leaf})
    if extend is not None:
        extend(add)
    files.update({"/" + name: encode(meta) for name, meta in packages.items()})
    return files


@contextlib.contextmanager
def registry(files):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in files:
                self.send_error(404)
                return
            data = files[self.path]
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream" if self.path.endswith(".tgz") else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    class Loopback(http.server.ThreadingHTTPServer):
        request_queue_size = 64

    with Loopback(("127.0.0.1", PORT), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


def environment(home):
    home.mkdir(parents=True, exist_ok=True)
    return dict(HOME=str(home), PATH=os.environ["PATH"], CI="true",
                npm_config_userconfig="/dev/null", npm_config_globalconfig=str(home / "empty"),
                npm_config_registry=REGISTRY, npm_config_ignore_scripts="true",
                npm_config_update_notifier="false", NO_UPDATE_NOTIFIER="1",
                XDG_CACHE_HOME=str(home / "cache"), XDG_CONFIG_HOME=str(home / "config"),
                XDG_DATA_HOME=str(home / "data"), BUN_INSTALL_CACHE_DIR=str(home / "bun"))


def command(manager, frozen):
    args = [manager, "ci" if manager == "npm" and frozen else "install", "--ignore-scripts"]
    if manager == "npm":
        args.extend(["--no-audit", "--no-fund"])
    args.append("--registry=" + REGISTRY)
    if frozen:
        args.append("--offline")
        if manager != "npm":
            args.append("--frozen-lockfile")
    elif manager == "pnpm":
        args.append("--no-frozen-lockfile")
    return args


def run(args, directory, env):
    p = subprocess.run(args, cwd=directory, env=env, capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise RuntimeError(f"{args} failed ({p.returncode})\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()


def check_tree(directory, case, env):
    return run(["node", str(ROOT / "tests/oracle.cjs"), str(directory), case], directory, env)


def seed(directory, manager, case, fixtures=FIXTURES):
    directory.mkdir(parents=True, exist_ok=True)
    for filename in ["package.json", LOCKS[manager]]:
        shutil.copyfile(fixtures / case / filename, directory / filename)


def twins(project, fixtures=FIXTURES):
    seed(project, "npm", "base", fixtures)
    manifest = project / "package.json"
    lock = project / LOCKS["npm"]
    doc = json.loads(lock.read_bytes())
    root = json.loads(manifest.read_bytes())
    table = doc["packages"]
    table[""]["dependencies"]["clot-leaf"] = root["dependencies"]["clot-leaf"] = "1.0.0"
    table["node_modules/clot-a/node_modules/clot-leaf"] = table["node_modules/clot-leaf"]
    manifest.write_bytes(encode(root))
    lock.write_bytes(encode(doc))


def generate(work, update, fixtures=FIXTURES, stamp=0):
    def accept(target, data):
        if update:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        elif target.read_bytes() != data:
            raise ValueError(f"upstream output differs for {target}")

    files = registry_data(stamp)
    for path, data in files.items():
        if path.endswith(".tgz"):
            accept(fixtures / "archives" / Path(path).name, data)
    env = environment(work / "home")
    for manager in LOCKS:
        print(manager, run([manager, "--version"], work, env), flush=True)
    jobs = [(manager, case) for case in CASES for manager in LOCKS if case != "peers" or manager == "pnpm"]
    with registry(files):
        for manager, case in jobs:
            dest = work / "generate" / manager / case
            dest.mkdir(parents=True)
            manifest = encode(dict(name="clot-fixture", version="1.0.0", private=True, dependencies=CASES[case]))
            (dest / "package.json").write_bytes(manifest)
            run(command(manager, False), dest, env)
            check_tree(dest, case, env)
            accept(fixtures / case / "package.json", manifest)
            accept(fixtures / case / LOCKS[manager], (dest / LOCKS[manager]).read_bytes())

    for manager, case in jobs:
        dest = work / "offline" / manager / case
        seed(dest, manager, case, fixtures)
        run(command(manager, True), dest, env)
        for filename in ["package.json", LOCKS[manager]]:
            if (dest / filename).read_bytes() != (fixtures / case / filename).read_bytes():
                raise ValueError(f"{manager} rewrote {filename}")
        print("offline", manager, case, check_tree(dest, case, env), flush=True)

    repeated = work / "offline/npm/twins"
    twins(repeated, fixtures)
    lock = repeated / LOCKS["npm"]
    original = lock.read_bytes()
    run(command("npm", True), repeated, env)
    if lock.read_bytes() != original:
        raise AssertionError("npm rewrote the repeated-location lock")
    print("offline npm twins", check_tree(repeated, "twins", env))

    base = work / "offline/npm/base"
    nested = base / "node_modules/clot-b/node_modules/clot-leaf"
    nested.rename(work / "withheld-leaf")
    try:
        check_tree(base, "base", env)
    except RuntimeError as error:
        if "AssertionError" not in str(error) or "'clot-b': '1.0.0/1.0.0'" not in str(error):
            raise
        print("negative control caught clot-b loading 1.0.0 instead of 2.0.0")
    else:
        raise AssertionError("flattened tree passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="replace only the synthetic fixtures")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="reference-", dir=ROOT) as tmp:
        generate(Path(tmp), args.update)
