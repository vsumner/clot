"""Each edit changes real behavior or a transitive declaration without moving a lock."""
from depth_fixture import EDGES, REV, UPSTREAM, focus, identifier, prepare
from depth_presets import add_presets
from linked import git
from ts_fixture import identity, write

U = "packages/utils/src/index.ts"
C = "packages/core/src/middleware/offset.ts"
D = "packages/dom/src/index.ts"
KINDS = ("leaf", "middle", "outer", "types")


def edit(base, kind, n):
    files = dict(base)
    probe = dict(leaf=0, middle=0, outer=0, strategy="")
    if kind == "leaf":
        old = b"  return typeof value === 'function'"
        files[U] = base[U].replace(old, f"  if (typeof value === 'number') return (value + {n}) as T;\n".encode() + old)
    elif kind == "middle":
        files[C] = base[C].replace(b"x: x + diffCoords.x,", f"x: x + diffCoords.x + {n},".encode())
    elif kind == "outer":
        old = b"    platform: platformWithCache,\n  });"
        change = b"    platform: platformWithCache,\n  }).then(result => { result.y += %d; return result; });" % n
        files[D] = base[D].replace(old, change)
    elif kind == "types":
        probe["strategy"] = f"branch-{n:03}"
        files[U] = base[U].replace(b"'absolute' | 'fixed';", f"'absolute' | 'fixed' | 'branch-{n:03}';".encode())
    else:
        raise ValueError(kind)
    if kind != "types":
        probe[kind] = n
    assert [k for k, v in files.items() if base[k] != v] == [dict(leaf=U, middle=C, outer=D, types=U)[kind]]
    return kind, files, probe


class Batch:
    def __init__(self, kind, size, uneven=False):
        self.kind, self.size = kind, size
        self.raw, self.archives = prepare()
        self.base = focus(self.raw)
        self.uneven = uneven
        self.edges = add_presets(self.base) if uneven else EDGES
        self.members = tuple(sorted(self.edges))
        self.cases = {f"edit-{n:03}": edit(self.base, KINDS[(n - 1) % len(KINDS)] if kind == "mixed" else kind, n)
                      for n in range(1, size + 1)}
        self.name = f"{kind}-{size}" + ("-uneven" if uneven else "")

    def inputs(self):
        return identity([identifier(self.base), {n: (k, identifier(f), p) for n, (k, f, p) in self.cases.items()}])

    def link(self, work):
        repo = work / "project.git"
        git(work, "init", "--bare", "--template=", repo)
        git(repo, "config", "--local", "maintenance.auto", "false")
        git(repo, "config", "--local", "gc.auto", "0")
        git(repo, "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", UPSTREAM,
            "pinned:refs/heads/upstream")
        assert git(repo, "rev-parse", "upstream").decode() == REV
        (repo / "info").mkdir(exist_ok=True)
        (repo / "info/exclude").write_text("/.clot-ci\nnode_modules\n/packages/*/dist/\n*.tsbuildinfo\n")
        folder = write(work / "focus", self.base)
        git(folder, "--git-dir=" + str(repo), "--work-tree=" + str(folder), "add", "--", *self.base)
        tree = git(repo, "write-tree").decode()
        parent = git(repo, "commit-tree", tree, "-p", REV, "-m", "Focus the checked pnpm build").decode()
        git(repo, "update-ref", "refs/heads/focus", parent)
        git(repo, "symbolic-ref", "HEAD", "refs/heads/focus")
        result = {}
        for name in self.cases:
            path = work / name
            git(repo, "worktree", "add", "-q", "-b", name, path, parent)
            assert (path / ".git").is_file()
            result[name] = path
        return result, parent
