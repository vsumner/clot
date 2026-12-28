"""Disposable linked checkouts. Git runs only in the synthetic repository."""
import os
from pathlib import Path
import shutil
import subprocess


def git(folder, *args):
    env = {key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR") if key in os.environ}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C",
               GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
                           "-c", "user.name=Clot experiment", "-c", "user.email=clot@localhost", *args],
                          cwd=folder, env=env, capture_output=True, timeout=30)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode())
    return proc.stdout.strip()


class Linked:
    def __init__(self, source, files):
        self.source = source
        self.frozen = {Path(k): (source / k).read_bytes() for k in files}
        assert not os.path.lexists(source / ".git")
        git(source, "init", "-q", "--template=")
        git(source, "add", "--", *files)
        git(source, "commit", "-q", "-m", "Offline fixture")
        assert {Path(p.decode()) for p in git(source, "ls-files").splitlines()} == self.frozen.keys()

    def create(self, path, *, branch=None):
        assert not os.path.lexists(path)
        args = ("-b", branch) if branch else ("--detach",)
        git(self.source, "worktree", "add", "-q", *args, path, "HEAD")
        assert (path / ".git").is_file()
        self.check(path)
        return path

    def check(self, path):
        assert all((path / k).read_bytes() == v for k, v in self.frozen.items())


def zone_files(folder):
    return [p.relative_to(folder) for p in sorted(folder.rglob("*"))
            if p.is_file() and not p.is_symlink() and "node_modules" not in p.parts and ".git" not in p.parts]


def replace_leaf(project, source, owner="lib", name="leaf"):
    for k in ("package-lock.json", f"vendor/{name}.tgz"):
        shutil.copyfile(source / owner / k, project / owner / k)
