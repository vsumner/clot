"""Each edit changes real behavior or a transitive declaration without moving a lock."""
from depth_fixture import EDGES, focus, identifier, prepare
from ts_fixture import identity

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
    def __init__(self, kind, size):
        self.kind, self.size = kind, size
        self.raw, self.archives = prepare()
        self.base = focus(self.raw)
        self.edges = EDGES
        self.members = tuple(sorted(self.edges))
        self.cases = {f"edit-{n:03}": edit(self.base, KINDS[(n - 1) % len(KINDS)] if kind == "mixed" else kind, n)
                      for n in range(1, size + 1)}
        self.name = f"{kind}-{size}"

    def inputs(self):
        return identity([identifier(self.base), {n: (k, identifier(f), p) for n, (k, f, p) in self.cases.items()}])
