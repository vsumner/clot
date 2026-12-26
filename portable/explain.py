import json
import os
from pathlib import Path

from inputs import require


def counterpart(branch, command):
    raw = command(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                   "worktree", "list", "--porcelain", "-z"], quiet=True)
    here = Path.cwd()
    local, other = [], []
    for item in raw.split(b"\0\0"):
        if not item:
            continue
        path, *fields = item.split(b"\0")
        require(path.startswith(b"worktree "), "invalid Git worktree")
        root = Path(os.fsdecode(path[9:]))
        if here.is_relative_to(root):
            local.append(root)
        if b"branch refs/heads/" + os.fsencode(branch) in fields:
            other.append(root)
    require(len(local) == len(other) == 1, "expected an exact local branch in a linked worktree")
    return other[0] / here.relative_to(local[0])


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
    for key, row in rows.items():
        if not query or query in (key, row["name"]):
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
