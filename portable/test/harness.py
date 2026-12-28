"""Exercise the packaged CLI in an owner-only scratch directory."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import tempfile

from fixture import HERE, host
from reference import project

POLICY = HERE / "policy.json"


class Run:
    def __init__(self, cli, fixture, work):
        self.cli = cli.resolve(strict=True)
        self.fixture = fixture.resolve(strict=True)
        self.mirror = self.fixture / "mirror"
        self.work = work
        self.roots = work / "roots"
        self.roots.mkdir(mode=0o700)
        self.env = dict(os.environ, CLOT_ROOTS=str(self.roots), TMPDIR=str(work))
        self.system = host()

    def call(self, *args, fast=False, reject=None, env=None, raw=False):
        merged = {**self.env, **(env or {})}
        if fast:
            merged["PATH"] = "/no-programs"
        p = subprocess.run([self.cli, *args], env=merged, capture_output=True, timeout=270)
        if reject is not None:
            assert p.returncode == 2 and not p.stdout and reject.encode() in p.stderr, (args, p)
            return None
        if p.returncode:
            raise RuntimeError(f"{args!r}\n{p.stderr.decode()[-1600:]}")
        return p.stdout if raw else json.loads(p.stdout)

    def checkout(self, name, lock=None):
        target = self.work / name
        project(self.fixture, target)
        if lock is not None:
            (target / "clot.lock").write_bytes(lock)
        return target

    def lock(self, target, *options, **kwargs):
        return self.call("lock", target, self.mirror, POLICY, *options, **kwargs)

    def install(self, target, **kwargs):
        return self.call("install", target, self.mirror, POLICY, "--locked", **kwargs)

    def local(self, target, **kwargs):
        return self.call("install", target, self.mirror, POLICY, "--local", **kwargs)

    def activate(self, target, *options, **kwargs):
        return self.call("activate", target, POLICY, *options, fast=True, **kwargs)

    def proof(self, target, *options, **kwargs):
        return self.call("proof", target, POLICY, *options, **kwargs)


@contextmanager
def experiment(cli, fixture, base=None):
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=base) as name:
        yield Run(cli, fixture, Path(name).resolve())
