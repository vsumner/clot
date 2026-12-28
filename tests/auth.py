import base64
from contextlib import contextmanager
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time

from install import DENY, NIX, output, paths
from recovery import command, prepare, run
from reference import FIXTURES, ISOLATED, PACKAGE, PORT, REGISTRY, ROOT, archive, check_tree, encode, environment, registry_data
from reference import command as native, registry as public_registry, run as execute

BINARY = (PACKAGE if ISOLATED else ROOT / ".clot/acquire") / "bin/clot-acquire"
ACQUIRE = [BINARY]
CLOT = PACKAGE / "bin/clot"
SANDBOX = ["/usr/bin/sandbox-exec", "-p",
           f'(version 1)(allow default)(deny network-outbound)(allow network-outbound '
           f'(remote ip "localhost:{PORT}")(remote ip "localhost:{PORT+1}"))']


class Registry(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server
        key = self.path.split("/")[1] if self.path.startswith("/r-") else "default"
        prefix = f"Bearer clot-demo-{state.nonce}-{key}-"
        header = self.headers.get("Authorization", "")
        match = header in (prefix + "1", prefix + "2")
        state.events.append((self.path, match))
        code, body = 200, state.files.get(self.path, b"missing")
        if not match or state.mode == "forbid":
            code = 403
        elif state.mode == "refresh" and header.endswith("-1"):
            state.barrier.wait(timeout=3)
            code = 401
        elif state.mode == "deny":
            code = 401
        elif state.mode == "redirect":
            code = 302
        elif state.mode == "corrupt":
            body += b"changed"
        elif self.path not in state.files:
            code = 404
        if state.mode == "pause" and key == "r-blue":
            state.waiting.set()
            state.release.wait(timeout=8)
        if state.mode == "move-reused" and key == "r-blue":
            state.reused.rename(state.reused.with_suffix(".moved"))
        self.send_response(code)
        if code == 302:
            self.send_header("Location", f"http://127.0.0.1:{PORT+1}/unexpected")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


@contextmanager
def registry(port):
    with ThreadingHTTPServer(("127.0.0.1", port), Registry) as server:
        server.files = {}
        server.events = []
        server.nonce = secrets.token_hex(16)
        server.mode = "ok"
        server.barrier = threading.Barrier(4)
        server.waiting = threading.Event()
        server.release = threading.Event()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class Profile:
    def __init__(self, folder, server):
        self.home = folder / "home"
        self.profile = self.home / ".clot-fixture"
        self.project = folder / "project"
        self.project.mkdir(parents=True)
        self.profile.mkdir(mode=0o700, parents=True)
        self.bin = self.profile / "bin"
        self.bin.mkdir(mode=0o700)
        self.config = self.profile / "auth.ini"
        self.archives = self.profile / "archives"
        self.server = server
        self.lock = self.project / "package-lock.json"

    def route(self, key, prefix, mode="normal"):
        path = self.bin / prefix
        path.write_text(f'''#!{sys.executable} -I
import os, sys, time
from pathlib import Path
assert len(sys.argv) == 1 and not os.environ.get("NPM_TOKEN") and "npm_config_tokenHelper" not in os.environ
counter = Path(__file__).with_name("{prefix}.calls")
n = int(counter.read_text())+1 if counter.exists() else 1
counter.write_text(str(n))
token = "clot-demo-" + "{self.server.nonce}" + "-{prefix}-" + str(n)
mode = "{mode}"
if mode != "reference":
    print(token, file=sys.stderr)
if mode == "slow":
    time.sleep(9)
if mode == "exit":
    sys.exit(3)
print({{"oversize": "x"*5000, "lines": token+"\\nextra", "invalid": "not-a-test-token"}}.get(mode, ("Bearer " if n > 1 else "") + token))
''')
        path.chmod(0o700)
        route = REGISTRY + ("/" if not key else f"/{prefix}/")
        name = f"{key}:registry" if key else "registry"
        return f"{name}={route}\n{route[5:]}:tokenHelper={path}\n"

    def configure(self, text):
        self.config.write_text(text)
        self.config.chmod(0o600)

    def calls(self, prefix):
        log = self.bin / f"{prefix}.calls"
        return int(log.read_text()) if log.exists() else 0

    def scoped(self, *names):
        packages = {"": {"dependencies": {f"@{s}/tool": "1.0.0" for s in names}}}
        lines = []
        for scope in names:
            key = f"@{scope}"
            name = key + "/tool"
            path = f"/r-{scope}/{name}/-/tool-1.0.0.tgz"
            data = archive(dict(name=name, version="1.0.0"), "module.exports = 1;\n", 0)
            self.server.files[path] = data
            integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
            packages["node_modules/"+name] = dict(version="1.0.0", integrity=integrity, resolved=REGISTRY+path)
            lines.append(self.route(key, "r-"+scope))
        self.lock.write_text(json.dumps(dict(lockfileVersion=3, packages=packages)))
        self.configure("".join(lines))

    def invoke(self, flag="--loopback", error=None):
        env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", NPM_TOKEN="unused",
                   npm_config_tokenHelper=str(self.project / "helper"))
        before = self.lock.read_bytes()
        result = subprocess.run([*SANDBOX, *ACQUIRE, flag, self.project], env=env, cwd=self.project,
                                capture_output=True, timeout=15)
        assert self.lock.read_bytes() == before
        nonce = self.server.nonce.encode()
        assert nonce not in result.stdout + result.stderr
        assert not (self.project / "called").exists()
        for root in [self.project, self.archives]:
            for file in root.rglob("*"):
                if file.is_file() and not file.is_symlink():
                    assert nonce not in file.read_bytes() and nonce not in file.name.encode()
        if error:
            assert result.returncode and result.stderr and not result.stdout, (error, result.returncode)
            assert json.loads(result.stderr) == {"schema": 1, "error": error}, result.stderr
            return
        assert result.returncode == 0 and not result.stderr, (result.returncode, result.stderr)
        return json.loads(result.stdout)


def native_scopes(folder):
    case = folder / "scoped-native"
    home = case / "home"
    env = environment(home)
    conf = home / "npmrc"
    env["npm_config_userconfig"] = str(conf)
    project = case / "npm"
    project.mkdir()
    entries = {"@red/tool": "1.0.0", "@blue/tool": "1.0.0"}
    routes, files = [], {}
    manifest = encode(dict(name="clot-scopes", version="1.0.0", private=True, dependencies=entries))
    (project / "package.json").write_bytes(manifest)
    for name, version in entries.items():
        scope = name.split("/")[0]
        route = "/r-" + scope[1:] + "/"
        routes.append(f"{scope}:registry={REGISTRY}{route}\n")
        package = dict(name=name, version=version)
        blob = archive(package, f"module.exports = '{name}';\n", 0)
        path = f"{route}{name}/-/tool-{version}.tgz"
        files[path] = blob
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()
        package["dist"] = dict(tarball=REGISTRY + path, integrity=integrity)
        metadata = encode({"name": name, "versions": {version: package}, "dist-tags": {"latest": version}})
        files[route + scope + "%2ftool"] = metadata
        files[route + scope + "%2Ftool"] = metadata
    conf.write_text("".join(routes))
    with public_registry(files):
        execute([*SANDBOX, *native("npm", False)], project, env)
    lock = (project / "package-lock.json").read_bytes()
    execute([*DENY, *native("npm", True)], project, env)
    assert (project / "package.json").read_bytes() == manifest
    assert (project / "package-lock.json").read_bytes() == lock
    probe = "console.log(JSON.stringify([require('@red/tool'), require('@blue/tool')]))"
    assert json.loads(execute(["node", "-e", probe], project, env)) == list(entries)
    print("frozen scoped npm v3 lock loads two distinct tools")
    with registry(PORT) as server:
        server.files.update(files)
        pnpm = Profile(case / "pnpm", server)
        pnpm.configure("".join(pnpm.route("@" + s, "r-" + s, "reference") for s in ("red", "blue")))
        env = environment(pnpm.home)
        env["PNPM_CONFIG_HOME"] = str(pnpm.profile)
        env["npm_config_userconfig"] = str(pnpm.config)
        for name in entries:
            result = subprocess.run([*SANDBOX, "pnpm", "view", name, "version"], cwd=pnpm.project, env=env,
                                    capture_output=True, timeout=15)
            assert server.nonce.encode() not in result.stdout + result.stderr
            assert result.returncode == 0 and b"1.0.0" in result.stdout, (result.returncode, server.events)
        assert [(path.lower(), ok) for path, ok in server.events] == [
            ("/r-red/@red%2ftool", True), ("/r-blue/@blue%2ftool", True)]
        assert pnpm.calls("r-red") == pnpm.calls("r-blue") == 1
        for root in (pnpm.home, pnpm.project):
            for path in root.rglob("*"):
                if path.is_file() and not path.is_symlink() and path.parent != pnpm.bin:
                    assert server.nonce.encode() not in path.read_bytes()
        print("pnpm selected each scope-specific tokenHelper for its own registry path")
        server.events.clear()
        sample = Profile(case / "acquire", server)
        sample.lock.write_bytes(lock)
        (sample.project / "package.json").write_bytes(manifest)
        sample.configure("".join(sample.route(scope, "r-" + scope[1:]) for scope in ("@red", "@blue")))
        result = sample.invoke()
        assert result["downloaded"] == result["helper_calls"] == 2
        assert len(server.events) == 2 and all(ok for _, ok in server.events)
        for scope in ("red", "blue"):
            path = f"/r-{scope}/@{scope}/tool/-/tool-1.0.0.tgz"
            assert (sample.archives / f"@{scope}+tool-1.0.0.tgz").read_bytes() == files[path]
            assert sample.calls("r-" + scope) == 1 and (path, True) in server.events
            (sample.bin / ("r-" + scope)).unlink()
    original = sample.config.read_text()
    sample.configure(original.replace("/r-blue/", "/r-blue-new/"))
    sample.invoke("--offline", error="unapproved_registry")
    sample.configure(original)
    offline = sample.invoke("--offline")
    assert offline["verified"] == result["verified"]
    assert offline["reused"] == 2 and offline["helper_calls"] == 0
    assert sample.calls("r-blue") == sample.calls("r-red") == 1
    print("read native npm lock unchanged, rejected changed route and rechecked both downloads offline")


def native_reference(folder, server):
    profile = Profile(folder / "pnpm", server)
    profile.configure(profile.route("", "default", "reference"))
    server.files["/clot-leaf"] = registry_data(0)["/clot-leaf"]
    env = environment(profile.home)
    env["PNPM_CONFIG_HOME"] = str(profile.profile)
    env["npm_config_userconfig"] = str(profile.config)
    result = subprocess.run([*SANDBOX, "pnpm", "view", "clot-leaf", "version", "--registry="+REGISTRY+"/"], cwd=profile.project, env=env, timeout=15, capture_output=True)
    assert server.nonce.encode() not in result.stdout + result.stderr
    assert result.returncode == 0 and b"2.0.0" in result.stdout, result.returncode
    assert server.events == [("/clot-leaf", True)] and profile.calls("default") == 1, server.events
    server.events.clear()
    print("pinned pnpm view used the same user-level tokenHelper and Bearer header")


def interrupted(folder, server):
    server.events.clear()
    case = Profile(folder / "interrupted", server)
    case.scoped("red", "blue")
    server.mode = "pause"
    target = case.archives / "@red+tool-1.0.0.tgz"
    env = dict(HOME=str(case.home), PATH="/usr/bin:/bin")
    with subprocess.Popen([*SANDBOX, *ACQUIRE, "--loopback", case.project], cwd=case.project, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
        try:
            assert server.waiting.wait(timeout=5)
            until = time.monotonic() + 2
            while not target.exists():
                time.sleep(0.005)
                if writer.poll() is not None or time.monotonic() > until:
                    raise AssertionError("failed to reach publication")
            writer.kill()
            assert writer.wait(timeout=5) == -signal.SIGKILL
        finally:
            server.release.set()
            if writer.poll() is None:
                writer.kill()
    server.mode = "ok"
    assert target.stat().st_nlink == 1
    case.invoke("--offline", error="offline_miss")
    assert case.calls("r-red") == case.calls("r-blue") == 1
    partial = case.archives / ".partial-@blue+tool-1.0.0.tgz"
    foreign = case.archives / ".partial-elsewhere"
    foreign.write_bytes(b"unrelated")
    partial.write_bytes(b"short write")
    partial.chmod(0o600)
    restart = case.invoke()
    assert not partial.exists() and foreign.read_bytes() == b"unrelated"
    assert restart["reused"] == restart["downloaded"] == restart["helper_calls"] == 1
    partial.symlink_to(target)
    case.invoke(error="untrusted_configuration")
    assert partial.is_symlink() and target.is_file()
    partial.unlink()
    os.link(target, partial)
    case.invoke(error="untrusted_configuration")
    assert target.samefile(partial)
    partial.unlink()
    assert case.invoke("--offline")["reused"] == 2
    assert case.invoke()["helper_calls"] == 0 and len(server.events) == 3
    assert case.calls("r-red") == 1 and case.calls("r-blue") == 2
    fd = os.open(case.archives, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        case.invoke(error="mirror_busy")
    finally:
        os.close(fd)
    print("killed after first publication, resumed only the missing archive, competing writer refused")


def qualify(folder):
    native_scopes(folder)
    with registry(PORT) as server, registry(PORT+1) as other:
        native_reference(folder, server)
        server.mode = "refresh"
        session = Profile(folder / "authorized", server)
        prepare(session.project, "npm", "base")
        for pin in json.loads(session.lock.read_text())["packages"].values():
            if "resolved" in pin:
                path = pin["resolved"][len(REGISTRY):]
                server.files[path] = (FIXTURES / "archives" / Path(path).name).read_bytes()
        session.configure(session.route("", "default"))
        helper = session.project / "helper"
        helper.write_text("#!/bin/sh\ntouch called\n")
        helper.chmod(0o700)
        (session.project / ".npmrc").write_text(f"//127.0.0.1:{PORT}/:tokenHelper={helper}\n")
        session.invoke("--offline", "offline_miss")
        assert not server.events and session.calls("default") == 0
        first = session.invoke()
        assert first["downloaded"] == 4 and first["helper_calls"] == session.calls("default") == 2
        assert len(server.events) == 8 and all(authorized for path, authorized in server.events)
        assert len(list(session.archives.iterdir())) == 4
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in session.archives.iterdir())
        assert session.archives.stat().st_mode & 0o777 == 0o700
        (session.bin / "default").unlink()
        cached = session.invoke()
        assert cached["reused"] == 4 and cached["helper_calls"] == 0 and cached["verified"] == first["verified"]
        assert len(server.events) == 8
        print("four simultaneous 401s, one renewal, four verified files, online reuse without helper")

        server.mode = "ok"
        scoped = Profile(folder / "scoped", server)
        scoped.scoped("red", "blue")
        result = scoped.invoke()
        assert result["helper_calls"] == result["downloaded"] == 2
        assert all(authorized for _, authorized in server.events) and len(server.events) == 10
        assert scoped.calls("r-red") == scoped.calls("r-blue") == 1
        assert {p.name for p in scoped.archives.iterdir()} == {"@blue+tool-1.0.0.tgz", "@red+tool-1.0.0.tgz"}
        print("two independent scopes used only their own helper and registry path")

        (scoped.archives / "@blue+tool-1.0.0.tgz").unlink()
        server.mode = "move-reused"
        server.reused = scoped.archives / "@red+tool-1.0.0.tgz"
        scoped.invoke(error="local_io")
        scoped.invoke("--offline", error="offline_miss")
        server.reused.with_suffix(".moved").rename(server.reused)
        assert scoped.invoke("--offline")["verified"] == result["verified"]
        assert scoped.calls("r-red") == 1 and scoped.calls("r-blue") == 2
        print("refused a missing reused archive during a download, restored both without a helper")

        for mode, error, count in [("deny", "authorization_denied", 2), ("forbid", "authorization_denied", 1),
                                   ("redirect", "redirect_refused", 1), ("corrupt", "integrity_mismatch", 1)]:
            server.mode = mode
            server.events.clear()
            case = Profile(folder / mode, server)
            case.scoped("red")
            case.invoke(error=error)
            assert case.calls("r-red") == len(server.events) == count and not list(case.archives.iterdir())
            assert not other.events
        print("bounded 401 retry, terminal 403, refused redirect without forwarding, no corrupt publication")

        server.events.clear()
        server.mode = "ok"
        for mode in ["exit", "lines", "oversize", "slow", "invalid"]:
            case = Profile(folder / mode, server)
            case.scoped("red")
            case.configure(case.route("@red", "r-red", mode))
            case.invoke(error="helper_failed")
            assert case.calls("r-red") == 1 and not server.events
        print("failed, multiline, oversized, timed out and non-fixture helpers produced only typed errors")

        case = Profile(folder / "invalid-config", server)
        case.scoped("red")
        text = case.config.read_text()
        path = str(case.bin / "r-red")
        executable = case.project / "helper"
        executable.write_text("#!/bin/sh\ntouch called\n")
        executable.chmod(0o700)
        for value in ("./helper", path+" --arg", str(executable), "$HOME/helper", path+";echo"):
            case.configure(text.replace(path, value))
            case.invoke(error="untrusted_configuration")
        case.configure(text.replace(REGISTRY, "https://registry.npmjs.org"))
        case.invoke(error="untrusted_configuration")
        case.config.unlink()
        case.invoke(error="untrusted_configuration")
        case.configure(text)
        case.config.chmod(0o644)
        case.invoke(error="untrusted_configuration")
        case.config.chmod(0o600)
        original = case.lock.read_text()
        for dest in ["/r-red-x/", "/r-blue/", "/r-red/%2e%2e/", "/r-red/../", "/r-red//"]:
            case.lock.write_text(original.replace("/r-red/", dest))
            case.invoke(error="unapproved_registry")
        case.lock.write_text(original.replace(REGISTRY, f"http://127.0.0.1:{PORT+1}"))
        case.invoke(error="unapproved_registry")
        case.lock.write_text(original.replace('"packages":', '"packages": {}, "packages":'))
        case.invoke(error="unsupported_lock")
        for invalid in (float("nan"), float("inf"), None, "^1.0.0"):
            malformed = json.loads(original)
            malformed["packages"][""]["dependencies"]["@red/tool"] = invalid
            case.lock.write_text(json.dumps(malformed))
            case.invoke(error="unsupported_lock")
        for path, key in (("", "overrides"), ("node_modules/@red/tool", "peerDependencies")):
            malformed = json.loads(original)
            malformed["packages"][path][key] = {}
            case.lock.write_text(json.dumps(malformed))
            case.invoke(error="unsupported_lock")
        case.lock.write_text(original)
        (case.bin / "r-red").unlink()
        (case.bin / "r-red").symlink_to(executable)
        case.invoke(error="untrusted_configuration")
        assert not server.events and not other.events and not case.calls("r-red")
        print("rejected unsafe helpers, permissions, duplicate keys, invalid constants and wrong path or port")
        interrupted(folder, server)

    result = session.invoke("--offline")
    assert result == cached and session.calls("default") == 2
    if ACQUIRE == [BINARY]:
        packaged(session, cached)
    next(session.archives.iterdir()).write_bytes(b"corrupt")
    session.invoke("--offline", error="integrity_mismatch")
    assert session.calls("default") == 2


def packaged(session, cached):
    env = dict(os.environ, HOME=str(session.home), NIX_USER_CONF_FILES="/dev/null")
    cli = [BINARY] if ISOLATED else [*NIX, "run", ".#acquire", "--"]
    ran = subprocess.run([*cli, "--offline", session.project], env=env, cwd=ROOT,
                         capture_output=True, timeout=60)
    assert session.server.nonce.encode() not in ran.stdout + ran.stderr
    assert not ran.returncode and json.loads(ran.stdout) == cached, ran.returncode
    run(command(CLOT, session.project, "npm", session.archives))
    print("registries closed, offline install of synthetic bytes", check_tree(session.project, "base", os.environ))
    root = (session.project / "node_modules").resolve(strict=True).parent
    targets = [root, *paths(root).values(), BINARY.resolve(strict=True).parents[1]]
    recipes = output(["nix-store", "--query", "--deriver", *targets]).splitlines()
    assert session.server.nonce not in output([*NIX, "derivation", "show", *recipes])
    print("synthetic token absent from fixture and acquisition derivations")


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture-only"]:
        ACQUIRE = [sys.executable, "-I", "-B", ROOT / "tools/acquire.py"]
    elif sys.argv[1:]:
        raise SystemExit("usage: tests/auth.py [--fixture-only]")
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="acquisition-") as scratch:
        qualify(Path(scratch))
