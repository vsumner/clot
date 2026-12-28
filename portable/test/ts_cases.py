"""Deterministic public-project edits. All branches preserve the exact upstream lock."""
from pathlib import Path

from linked import git
from ts_fixture import A, B, REV, UPSTREAM, expected, unmodified

INDEX = "packages/package-a/src/index.ts"
EXTRA = "packages/package-a/src/lib/generated-message.ts"
PROFILES = ("literal-return", "consumer", "implementation", "type-export", "nested-source")


def variant(original, index):
    label = f"edit-{index:03}"
    profile = PROFILES[(index - 1) % len(PROFILES)]
    files = dict(original)
    marker = label.encode()
    if profile == "literal-return":
        files[A] = original[A].replace(b"\n};", b"\n  return '" + marker + b"' as const;\n};")
        probe = expected(label)
    elif profile == "consumer":
        files[B] = original[B].replace(b"This is bar from package-b!", marker)
        probe = expected(second=label)
    elif profile == "implementation":
        files[A] = original[A].replace(b"Hello, World!", marker)
        probe = expected(first=label)
    elif profile == "type-export":
        files[A] += b"\nexport type Branch = '" + marker + b"';\n"
        files[INDEX] += b"\nexport type { Branch } from './lib/hello-world.js';\n"
        probe = dict(expected(), branchType=label)
    else:
        files[B] = original[B].replace(b"This is bar from package-b!", b"received " + marker)
        files[EXTRA] = b"export const message = '" + marker + b"' as const;\n"
        files[A] = b"import { message } from './generated-message.js';\n" + original[A].replace(
            b"foo = () =>", b"foo = (): typeof message =>").replace(
                b"console.log('Hello, World!');", b"console.log(message);\n  return message;")
        probe = expected(label, first=label, second="received " + label)
        probe["declarations"].append("package-a/dist/lib/generated-message.d.ts")
    assert all(files[key] == value for key, value in original.items() if not key.endswith(".ts"))
    return label, profile, files, probe


FORWARD_OUTPUT = "7ec2495fa762a7993c0b9b96a336c086f1964071e5baad481928cec7fedca432"
BAR_DECLARATION = "packages/package-b/dist/lib/bar.d.ts"


def forwarding(original, label=None):
    """All branches share the same runtime bytes. Only the producer's annotation varies."""
    files = dict(original)
    annotation = f"'shared' | '{label}'" if label else "string"
    files[A] = original[A].replace(b"() =>", f"(): {annotation} =>".encode()).replace(
        b"\n};", b"\n  return 'shared';\n};")
    files[B] = original[B].replace(b"  foo();", b"  return foo();")
    signature = annotation.replace("'", '"')
    probe = dict(expected("shared"), forwarded="shared", fooType=signature, barType=signature)
    return files, probe


def variants(original, size, type_edits):
    if type_edits:
        return {name: ("forwarding", *forwarding(original, name))
                for name in (f"edit-{i:03}" for i in range(1, size + 1))}
    return {name: (profile, files, probe) for name, profile, files, probe in
            (variant(original, i) for i in range(1, size + 1))}


def linked(work, names):
    repo = work / "project.git"
    git(work, "init", "--bare", "--template=", repo)
    git(repo, "config", "--local", "maintenance.auto", "false")
    git(repo, "config", "--local", "gc.auto", "0")
    git(repo, "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", UPSTREAM, "pinned:refs/heads/upstream")
    assert git(repo, "rev-parse", "upstream").decode() == REV
    (repo / "info").mkdir(exist_ok=True)
    (repo / "info/exclude").write_text("/.clot-ci\n")
    projects = {}
    for name in names:
        path = work / name
        git(repo, "worktree", "add", "-q", "-b", name, path, REV)
        assert (path / ".git").is_file()
        projects[name] = path
    return projects


def edit(folder, original, files, *, parent=REV, message=None):
    changed = [k for k, v in files.items() if original.get(k) != v]
    for key in changed:
        dest = folder / key
        tmp = dest.with_suffix(".next")
        tmp.write_bytes(files[key])
        tmp.replace(dest)
    git(folder, "add", "--", *changed)
    git(folder, "commit", "-qm", message or "Edit public project on " + folder.name)
    return check_branch(folder, original, files, parent=parent)


def check_branch(folder, original, files, *, parent=REV):
    unmodified(folder, files)
    assert git(folder, "branch", "--show-current").decode() == folder.name
    common = git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir").decode()
    assert Path(common) == folder.parent / "project.git"
    assert git(folder, "status", "--porcelain") == b""
    head, previous, tree = git(folder, "rev-parse", "HEAD", "HEAD^", "HEAD^{tree}").decode().splitlines()
    assert previous == parent
    changed = sorted(k for k, v in files.items() if original.get(k) != v)
    assert git(folder, "diff", "--name-only", parent, "HEAD").decode().splitlines() == changed
    return dict(head=head, tree=tree, changed=changed)
