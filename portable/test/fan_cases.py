"""Scale the public TypeScript project while preserving the original edit series."""
from linked import git
from ts_cases import edit, forwarding, linked, variants
from ts_fixture import A, B, REV, expected, identity, prepare, sha
from ts_worktrees import parallel


def consumers(width):
    if type(width) is not int or not 1 <= width <= 7:
        raise ValueError("expected one through seven consumers")
    return tuple("package-" + letter for letter in "bcdefgh"[:width])


def expand(original, width):
    names = consumers(width)
    files = dict(original)
    if width == 1:
        return files

    lock = original["pnpm-lock.yaml"]
    importer = lock[lock.index(b"\n  packages/package-b:\n"):lock.index(b"\npackages:\n")]
    reference = b'    { "path": "./packages/package-b" }'
    assert original["tsconfig.json"].count(reference) == 1

    def repeat(template, separator):
        return separator.join(template.replace(b"package-b", name.encode()) for name in names)

    files["pnpm-lock.yaml"] = lock.replace(importer, repeat(importer, b""))
    files["tsconfig.json"] = original["tsconfig.json"].replace(reference, repeat(reference, b",\n"))
    for key, data in original.items():
        if key.startswith("packages/package-b/"):
            if key == B:
                data = data.replace(b"  foo();", b"  return foo();")
            for name in names[1:]:
                files[key.replace("package-b", name)] = data.replace(b"package-b", name.encode())
    return files


def sensitivity(files, size, stable):
    assert size == 20 and 0 <= stable <= size
    cases = {}
    for i in range(size):
        name = f"edit-{i + 1:03}"
        hit = (7 * i + 3) % size < stable
        branch, probe = forwarding(files, None if hit else name)
        branch[A] = branch[A].replace(b"Hello, World!", name.encode())
        probe["logs"][1] = name
        cases[name] = ("implementation" if hit else "annotated", branch, probe)
    return cases


class Batch:
    def __init__(self, width, size, kind, stable=None):
        self.width = width
        self.size = size
        self.kind = kind
        self.stable = stable
        self.readers = consumers(width)
        self.members = ("package-a", *self.readers)
        self.original, self.archive = prepare()
        files = expand(self.original, width)
        self.base, self.seed = (files, expected()) if kind == "mixed" else forwarding(files)
        assert kind in ("mixed", "types", "sweep") and (kind == "sweep") == (stable is not None)
        self.cases = (sensitivity(files, size, stable) if kind == "sweep" else variants(files, size, kind == "types"))
        self.name = f"{kind}-{width}x{size}" + ("" if stable is None else f"-h{stable:02}")
        self.lock = sha(self.base["pnpm-lock.yaml"])
        for _, branch, _ in self.cases.values():
            assert all(branch[k] == data for k, data in self.base.items() if not k.endswith(".ts"))

    def inputs(self):
        def digest(files):
            return identity({k: sha(v) for k, v in files.items()})

        return identity([digest(self.base), self.seed,
                         {n: [kind, digest(files), probe] for n, (kind, files, probe) in self.cases.items()}])

    def link(self, home):
        return checkouts(home, self.original, self.base, self.cases)


def checkouts(home, original, base, names):
    projects = linked(home, names)
    if base == original:
        return projects, REV
    added = base.keys() - original.keys()
    message = "Add consumer workspaces" if added else "Forward the producer return type"

    def seed(folder):
        for key in added:
            (folder / key).parent.mkdir(parents=True, exist_ok=True)
        return edit(folder, original, base, message=message)["head"]

    parent, = set(parallel(seed, projects.values()))
    return projects, parent


def check_objects(home):
    repo = home / "project.git"
    git(repo, "fsck", "--full", "--strict", "--no-progress", "--no-dangling")
    for pack in (repo / "objects/pack").glob("*.pack"):
        assert pack.name.startswith("pack-") and pack.with_suffix(".idx").is_file()


def apply(projects, base, cases, parent):
    assert projects.keys() == cases.keys()

    def change(name):
        return edit(projects[name], base, cases[name][1], parent=parent)

    return dict(zip(cases, parallel(change, cases), strict=True))
