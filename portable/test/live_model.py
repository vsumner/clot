"""Two fixed peer contexts, two bridges, one same-byte inode swap per checkout.
Cooperating writers only. Final comparison + rename is one transition. Each
orphan bit abstracts one or more unlinked leases for that bay's one backing.
"""
from collections import defaultdict, deque
from typing import NamedTuple

RETAINED_CI = 1 << 2


class Bay(NamedTuple):
    inode: int = 0
    body: int = 0
    bridges: int = 0
    prior: int = 0
    active: tuple | None = None
    staged: tuple | None = None
    orphan: bool = False


def holds(bays):
    return RETAINED_CI | sum(1 << i for i, b in enumerate(bays)
                             if b.active is not None or b.staged or b.orphan)


def steps(state, fault):
    bays, roots, store = state
    for i, b in enumerate(bays):
        bit = 1 << i

        def change(**values):
            return (bays[:i] + (b._replace(**values),) + bays[i + 1:], roots, store)

        if not b.body:
            yield i, "write", change(body=1)
        if not b.inode:
            yield i, "save", change(inode=1, prior=b.body)
        if b.bridges < 2:
            yield i, "bridge", change(bridges=b.bridges + 1)
        elif b.staged is None:
            if b.orphan:
                yield i, "retire", change(orphan=False)
            nxt, _, _ = change(staged=(b.inode, b.body), orphan=False)
            yield i, "stage", (nxt, roots | bit, store | bit)
            if b.active is not None:
                yield i, "release", change(active=None, orphan=True)
        else:
            yield i, "interrupt", change(staged=None, orphan=True)
            inode, body = b.staged
            if body == b.body and (fault == "digest-only" or inode == b.inode):
                owner = 1 - i if fault == "wrong-peer" else i
                yield i, "publish", change(active=(owner, inode), staged=None, orphan=b.active is not None)
            else:
                yield i, "reject", change(staged=None, orphan=True)
    if all(b.staged is None for b in bays):
        clean = tuple(b._replace(orphan=False) for b in bays)
        keep = RETAINED_CI if fault == "drop-active" else holds(clean)
        if clean != bays or roots != keep:
            yield -1, "prune", (clean, roots & keep, store)
    if store != roots:
        yield -1, "collect", (bays, roots, store & roots)


def view(bays, i, moved=False):
    b = bays[i]
    if b.active is None:
        return None
    owner, inode = b.active
    source = bays[owner]
    fresh = not moved and owner == i and inode == b.inode and b.bridges == 2
    return source.body, source.body if inode == source.inode else source.prior, owner, fresh


def explore(fault=None):
    initial = ((Bay(), Bay()), RETAINED_CI, RETAINED_CI)
    parent, queue = {initial: None}, deque([initial])
    reverse, goals = defaultdict(list), set()
    edges = 0
    while queue:
        state = queue.popleft()
        bays = state[0]
        if all(view(bays, i) and view(bays, i)[3] and not b.staged and not b.orphan
               for i, b in enumerate(bays)):
            goals.add(state)
        for i, op, after in steps(state, fault):
            edges += 1
            new, roots, store = after
            if op not in {"interrupt", "write", "save", "release"}:
                reverse[after].append(state)
            if i >= 0:
                assert view(new, 1 - i) == view(bays, 1 - i)
                if op == "publish" and not view(new, i)[3]:
                    return trace(parent, state, i, op)
                if op == "publish":
                    assert not view(new, i, moved=True)[3]
                if op == "save" and bays[i].active is not None:
                    assert not view(new, i)[3]
                if op == "write" and bays[i].active is not None:
                    assert view(new, i)[:2] == (1, int(bays[i].active[1] == bays[i].inode))
            if holds(new) & ~store:
                return trace(parent, state, i, op)
            assert roots & RETAINED_CI and not (roots & ~store)
            if after not in parent:
                parent[after] = (state, i, op)
                queue.append(after)
    recovered = quiet_predecessors(reverse, goals)
    assert recovered == parent.keys()
    return dict(states=len(parent), transitions=edges, recoverable=len(recovered))


def quiet_predecessors(reverse, goals):
    reached = set(goals)
    queue = deque(goals)
    while queue:
        for before in reverse[queue.popleft()]:
            if before not in reached:
                reached.add(before)
                queue.append(before)
    return reached


def trace(parent, state, i, op):
    path = [(i, op)]
    while parent[state]:
        state, i, op = parent[state]
        path.append((i, op))
    return " ".join(("AB"[i] + "." if i >= 0 else "") + op for i, op in reversed(path))


def check():
    result = explore()
    assert result["states"] == result["recoverable"] == 5184 and result["transitions"] == 27083
    result["counterexamples"] = {}
    for fault, expected in {
        "digest-only": "A.bridge A.bridge A.stage A.save A.publish",
        "drop-active": "A.bridge A.bridge A.stage A.publish prune collect",
        "wrong-peer": "A.bridge A.bridge A.stage A.publish",
    }.items():
        witness = explore(fault)
        assert witness == expected, witness
        result["counterexamples"][fault] = witness
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("model requires assertions")
    print(check())
