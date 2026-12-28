import json
import os
from pathlib import Path

from inputs import require


def counterpart(branch, command):
    def git(folder, *args):
        return command(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                        "-C", folder, *args], quiet=True, env=dict(PATH=os.environ["PATH"],
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_OPTIONAL_LOCKS="0"))

    def root(folder):
        data = git(folder, "rev-parse", "--path-format=absolute", "--show-toplevel")
        require(data.endswith(b"\n"), "invalid Git root")
        return Path(os.fsdecode(data[:-1]))

    here = Path.cwd()
    local = root(here)
    ref = b"refs/heads/" + os.fsencode(branch)
    other = []
    for item in git(here, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        if not item:
            continue
        path, *fields = item.split(b"\0")
        require(path.startswith(b"worktree "), "invalid Git worktree")
        if b"branch " + ref in fields:
            require(not any(f.startswith(b"prunable") for f in fields), "stale Git worktree")
            other.append(Path(os.fsdecode(path[9:])))
    require(len(other) == 1, "expected an exact local branch in a linked worktree")
    target = other[0] / here.relative_to(local)
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    try:
        valid = (target.resolve(strict=True) == target and root(target) == other[0]
                 and git(here, *common) == git(target, *common)
                 and git(target, "symbolic-ref", "HEAD") == ref + b"\n")
    except (OSError, ValueError):
        valid = False
    require(valid, "stale Git worktree")
    return target


def indexed(lineage, locations, closure):
    items = {row["path"]: row for row in closure}
    rows = {}
    for item in json.loads(lineage):
        key = item["id"]
        path = locations[key]
        require(key not in rows, "duplicate explanation")
        inputs = {locations[dep] for dep in item["dependencies"]}
        require(inputs <= set(items[path]["references"]), "dependency outside the verified references")
        rows[key] = dict(item, path=path, narHash=items[path]["narHash"])
    require(rows.keys() == locations.keys() and set(locations.values()) == items.keys(),
            "explanation does not cover the verified tree")
    return rows


def why(current, query):
    rows = current["rows"]
    hits = []
    by_name = any(row["name"] == query for row in rows.values())
    for key, row in rows.items():
        if not query or query == (row["name"] if by_name else key):
            parents = sorted(n for n, p in rows.items() if key in p["dependencies"])
            hits.append(dict(row, parents=parents))
    require(hits, "unknown installed package or project")
    return dict(schema=1, action="why", root=current["root"], matches=hits)


def diff(before, after):
    left, right = before["rows"], after["rows"]
    changed, reused = [], []
    for key in sorted(left.keys() & right.keys()):
        a, b = left[key], right[key]
        if a["path"] == b["path"]:
            require(a["narHash"] == b["narHash"], "one path has inconsistent NAR hashes")
            reused.append(key)
            continue
        links = set(a["dependencies"]) | set(b["dependencies"])
        inputs = sorted(k for k in links if k not in a["dependencies"] or k not in b["dependencies"]
                        or left[k]["path"] != right[k]["path"])
        changed.append(dict(id=key, before=a["path"], after=b["path"], versions=[a["version"], b["version"]],
                            archiveChanged=a["integrity"] != b["integrity"], narChanged=a["narHash"] != b["narHash"],
                            changedDependencies=inputs))
    return dict(schema=1, action="diff", before=before["root"], after=after["root"],
                reused=reused, changed=changed, added=sorted(right.keys() - left.keys()),
                removed=sorted(left.keys() - right.keys()))
