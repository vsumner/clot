import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time

LIMIT = 1024 * 1024
NAME = r"[a-z0-9][a-z0-9._-]{0,99}"
REGISTRY = re.compile(rf"http://127\.0\.0\.1:([1-9][0-9]{{3,4}})(/(?:{NAME}/)*)")
LOCATION = re.compile(rf"(?:node_modules/(?:@{NAME}/)?{NAME}/)*node_modules/((?:@{NAME}/)?{NAME})")
VERSION = re.compile(r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}", re.ASCII)


class Error(StrEnum):
    CONFIG = "untrusted_configuration"
    LOCK = "unsupported_lock"
    ROUTE = "unapproved_registry"
    HELPER = "helper_failed"
    REJECTED = "authorization_denied"
    REDIRECT = "redirect_refused"
    TRANSPORT = "transport_failed"
    INTEGRITY = "integrity_mismatch"
    OFFLINE = "offline_miss"
    BUSY = "mirror_busy"
    IO = "local_io"
    USAGE = "usage"


class Failure(Exception):
    def __init__(self, code: Error):
        super().__init__(code)
        self.code = code


def require(ok, error=Error.CONFIG):
    if not ok:
        raise Failure(error)


def private(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
    if not directory:
        require(info.st_nlink == 1)
    return info


def settings(profile):
    private(profile, directory=True)
    config = profile / "auth.ini"
    require(private(config).st_size <= 16384)
    values = {}
    for line in config.read_text(encoding="ascii").splitlines():
        if not line or line.startswith(("#", ";")):
            continue
        key, sep, value = line.partition("=")
        require(sep and value and key not in values and "$" not in value)
        values[key] = value
    routes, sessions = {}, {}
    for key, address in values.items():
        if key != "registry" and not re.fullmatch(rf"@{NAME}:registry", key):
            continue
        match = REGISTRY.fullmatch(address)
        require(match and 1024 <= int(match[1]) <= 65535)
        helper = values.get(address.removeprefix("http:") + ":tokenHelper", "")
        require(helper and re.fullmatch(NAME, Path(helper).name))
        path = profile / "bin" / Path(helper).name
        require(str(path) == helper)
        if address not in sessions:
            sessions[address] = Session(path)
        routes[key] = (address, int(match[1]), match[2], sessions[address])
    require(routes and len(routes) + len(sessions) == len(values))
    return routes, sessions


def invalid_constant(_):
    raise Failure(Error.LOCK)


def dependencies(pin):
    deps = pin.get("dependencies", {})
    require(isinstance(deps, dict), Error.LOCK)
    for name, version in deps.items():
        require(re.fullmatch(rf"(?:@{NAME}/)?{NAME}", name)
                and isinstance(version, str) and VERSION.fullmatch(version), Error.LOCK)


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), Error.LOCK)
    return data


@dataclass(frozen=True)
class Request:
    name: str
    version: str
    sri: str
    port: int
    path: str
    file: Path
    session: "Session"


def requests(lock, routes, mirror):
    info = lock.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= LIMIT, Error.LOCK)
    try:
        doc = json.loads(lock.read_bytes(), object_pairs_hook=unique, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise Failure(Error.LOCK) from None
    require(isinstance(doc, dict) and type(doc.get("lockfileVersion")) is int
            and doc["lockfileVersion"] == 3, Error.LOCK)
    require(set(doc) <= {"lockfileVersion", "packages", "name", "version", "requires"}
            and doc.get("requires", True) is True, Error.LOCK)
    entries = doc.get("packages")
    require(isinstance(entries, dict) and isinstance(entries.get(""), dict) and 1 < len(entries) <= 129, Error.LOCK)
    require(set(entries[""]) <= {"name", "version", "dependencies", "license"}, Error.LOCK)
    for field in ("name", "version"):
        require(doc.get(field) == entries[""].get(field)
                and isinstance(doc.get(field, ""), str), Error.LOCK)
    dependencies(entries[""])
    result = {}
    for location, pin in entries.items():
        if not location:
            continue
        match = LOCATION.fullmatch(location)
        require(match and isinstance(pin, dict) and set(pin) <= {
            "name", "version", "integrity", "resolved", "dependencies", "license"
        }, Error.LOCK)
        dependencies(pin)
        name, version, sri = match[1], pin.get("version"), pin.get("integrity")
        require(name == pin.get("name", name) and isinstance(version, str) and VERSION.fullmatch(version), Error.LOCK)
        require(isinstance(sri, str) and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", sri), Error.LOCK)
        require(base64.b64encode(base64.b64decode(sri[7:])).decode() == sri[7:], Error.LOCK)
        scope, _, leaf = name.rpartition("/")
        key = f"{scope}:registry" if scope else "registry"
        require(key in routes, Error.ROUTE)
        base, port, prefix, session = routes[key]
        file = f"{leaf}-{version}.tgz"
        suffix = f"{name}/-/{file}"
        require(pin.get("resolved") == base + suffix, Error.ROUTE)
        target = mirror / (f"{scope}+{file}" if scope else file)
        request = Request(name, version, sri, port, prefix + suffix, target, session)
        require(result.setdefault(target, request) == request, Error.LOCK)
    return list(result.values())


def helper_token(path):
    try:
        private(path.parent, directory=True)
        require(private(path).st_mode & 0o100)
        env = dict(HOME=str(path.parents[2]), PATH="/usr/bin:/bin", LC_ALL="C")
        with subprocess.Popen([path], cwd=path.parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env, start_new_session=True) as child:
            deadline = time.monotonic() + 2
            output = bytearray()
            try:
                while True:
                    wait = deadline - time.monotonic()
                    require(wait > 0 and select.select([child.stdout], [], [], wait)[0], Error.HELPER)
                    chunk = os.read(child.stdout.fileno(), 4097)
                    if not chunk:
                        break
                    output.extend(chunk)
                    require(len(output) <= 4096, Error.HELPER)
                require(child.wait(timeout=deadline - time.monotonic()) == 0, Error.HELPER)
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure(Error.HELPER) from None
    match = re.fullmatch(rb"(?:Bearer )?(clot-demo-[A-Za-z0-9._~-]+)\n?", output)
    require(match, Error.HELPER)
    return "Bearer " + match[1].decode("ascii")


class Session:
    def __init__(self, helper):
        self.helper = helper
        self.lock = threading.Lock()
        self.generation = 0
        self.token = None
        self.failed = None

    def authorize(self, rejected=0):
        with self.lock:
            if self.failed:
                raise Failure(self.failed)
            if self.generation == rejected:
                require(rejected < 2, Error.REJECTED)
                try:
                    self.token = helper_token(self.helper)
                except Failure as failure:
                    self.failed = failure.code
                    raise
                self.generation += 1
            return self.generation, self.token


def download(item):
    generation, token = item.session.authorize()
    for attempt in range(2):
        connection = http.client.HTTPConnection("127.0.0.1", item.port, timeout=3)
        try:
            connection.request("GET", item.path, headers={"Authorization": token})
            response = connection.getresponse()
            if response.status == 401 and not attempt:
                generation, token = item.session.authorize(generation)
                continue
            require(response.status not in (401, 403), Error.REJECTED)
            require(not 300 <= response.status < 400, Error.REDIRECT)
            require(response.status == 200 and response.length is not None and 0 < response.length <= LIMIT,
                    Error.TRANSPORT)
            length = response.length
            data = response.read(length)
            require(len(data) == length, Error.TRANSPORT)
            return data
        except (OSError, http.client.HTTPException):
            raise Failure(Error.TRANSPORT) from None
        finally:
            connection.close()


def verify(item, data):
    sri = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    require(sri == item.sri, Error.INTEGRITY)


def retained(item):
    try:
        info = private(item.file)
    except FileNotFoundError:
        return False
    require(info.st_size <= LIMIT, Error.INTEGRITY)
    verify(item, item.file.read_bytes())
    return True


def staging(item):
    return item.file.with_name(".partial-" + item.file.name)


def acquire(item):
    data = download(item)
    verify(item, data)
    temp = staging(item)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        if not retained(item):
            os.replace(temp, item.file)
    finally:
        temp.unlink(missing_ok=True)


def main(args):
    require(len(args) == 2 and args[0] in ("--offline", "--loopback"), Error.USAGE)
    project = Path(args[1]).resolve(strict=True)
    home = Path(os.environ.get("HOME", ""))
    require(home.is_absolute() and home.resolve(strict=True) == home and not home.is_relative_to(project))
    profile = home / ".clot-fixture"
    require(not profile.is_symlink() and not project.is_relative_to(profile))
    try:
        routes, sessions = settings(profile)
    except (OSError, ValueError):
        raise Failure(Error.CONFIG) from None
    mirror = profile / "archives"
    work = requests(project / "package-lock.json", routes, mirror)
    require(not mirror.is_symlink())
    mirror.mkdir(mode=0o700, exist_ok=True)
    private(mirror, directory=True)
    fd = os.open(mirror, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure(Error.BUSY) from None
        return populate(work, sessions, args[0] == "--loopback")
    finally:
        os.close(fd)


def populate(work, sessions, online):
    # The mirror lock excludes other writers. Only recover stages for these destinations.
    for item in work:
        temp = staging(item)
        try:
            private(temp)
        except FileNotFoundError:
            continue
        temp.unlink()
    missing = [r for r in work if not retained(r)]
    require(not missing or online, Error.OFFLINE)
    if missing:
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(acquire, missing))
    require(all(retained(item) for item in work), Error.IO)
    return dict(schema=1, downloaded=len(missing), reused=len(work)-len(missing),
                helper_calls=sum(s.generation for s in sessions.values()),
                verified=sorted(r.sri for r in work))


if __name__ == "__main__":
    try:
        print(json.dumps(main(sys.argv[1:])))
    except Failure as error:
        print(json.dumps(dict(schema=1, error=error.code)), file=sys.stderr)
        sys.exit(2)
    except (OSError, ValueError, RuntimeError):
        print(json.dumps(dict(schema=1, error=Error.IO)), file=sys.stderr)
        sys.exit(1)
