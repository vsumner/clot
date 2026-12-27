"""Expectations derived from the edit generator, independent of Nix and the plan."""
from collections import Counter

FORCE = {"direct": None, "layered": None, "source": "all", "hold-light": "heavy", "hold-heavy": "light"}
ARMS = {"base": ("direct", "layered"), "source": ("source", "layered"), "cost": ("hold-light", "hold-heavy")}


def expected(kinds, arm, uneven):
    edits = Counter(kinds)
    assert set(edits) <= {"leaf", "types", "middle", "outer"}
    u = edits["leaf"] + edits["types"]
    c = u + edits["middle"]
    d = c + edits["outer"]
    if arm in ("direct", "source"):
        counts = dict(utils=u, core=c, dom=d)
    else:
        # Only the type edit changes any .d.ts. A member always sees its own edit.
        t = edits["types"]
        counts = dict(utils=u, core=t + edits["middle"], dom=t + edits["outer"])
    if uneven:
        for name in ("light", "heavy"):
            counts[name] = d if arm == "direct" or FORCE[arm] in (name, "all") else edits["types"]
    return counts


def check_counts(batch, arm, actual):
    counts = expected([kind for kind, _, _ in batch.cases.values()], arm, batch.uneven)
    assert actual == counts, (arm, actual, counts)
