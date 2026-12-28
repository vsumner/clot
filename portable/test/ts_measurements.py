"""Check executed work and timings independently of the comparison driver."""
import re
from statistics import median

from branch_records import check_time
from ts_fixture import identity


def paired(run, reference, current, counts):
    assert run["size"] == current["size"] == 100 and not run["profiled"]
    assert run["source"] == current["source"] and run["oracle"] == identity(reference)
    assert run["tools"] == {"direct": reference["cli"], "split": current["cli"]}
    assert run["typeEdits"] == ("forwardingParent" in current)
    assert run["jobs"] == 4 and run["coresPerJob"] == 1 and run["cores"] == current["start"]["cores"]
    assert run["store"] == "fresh local"
    order = [(pair, arm) for pair in range(1, 6)
             for arm in (("direct", "split") if pair % 2 else ("split", "direct"))]
    stamps, timings, totals = {}, {"direct": [], "split": []}, {}
    assert len({row["producerPaths"] for row in run["samples"]}) == 1
    for (pair, arm), row in zip(order, run["samples"], strict=True):
        assert row["arm"] == arm and row["pair"] == pair
        assert row["files"] == counts["files"] and row["runtimeLoads"] == 200 and row["roots"] == 100
        extra = int(arm == "split")
        a = 100 - counts["profiles"].get("consumer", 0)
        b = 100 - extra * counts["reused"]
        assert (row["newA"], row["newB"], row["indexes"]) == (a, b, extra)
        work = a + b + extra + 100
        totals[arm] = dict(builds=work, producer=a, consumer=b, runtime=100, index=extra)
        for phase, builds in (("seed", 4 + extra), ("edits", work)):
            sample = row[phase]
            check_time(sample, run["cores"])
            assert sample["code"] == 0 and sample["checked"] == 100 and sample["builds"] == builds
            signature = (sample["targets"], sample["derivations"])
            assert all(re.fullmatch("[0-9a-f]{64}", stamp) for stamp in (*signature, row["producerPaths"]))
            assert stamps.setdefault((arm, phase), signature) == signature
        timings[arm].append(row["edits"]["ms"])
    assert len(set(stamps.values())) == 4
    summary = {arm: dict(n=5, median=median(v), low=min(v), high=max(v)) for arm, v in timings.items()}
    assert run["editedMs"] == summary
    delta = [round(b - a, 3) for a, b in zip(timings["direct"], timings["split"], strict=True)]
    assert run["splitMinusDirectMs"] == delta
    return dict(builds=totals, ms=summary, deltaMs=dict(median=median(delta), low=min(delta), high=max(delta)))


def warm(run, reference, current):
    from branch_records import same_machine

    assert run["reports"] == dict(direct=identity(reference), split=identity(current))
    assert run["source"] == current["source"] and run["source"]["dirty"] is False
    same_machine(current, run)
    arms = ("direct", "split")
    order = [(0, "nix", arm) for arm in arms]
    for trial in range(1, 6):
        for route in (("nix", "tracked") if trial % 2 else ("tracked", "nix")):
            order.extend((trial, route, arm) for arm in (arms if trial % 2 else reversed(arms)))
    timers = {route: {arm: [] for arm in arms} for route in ("nix", "tracked")}
    targets = {arm: identity({k: v["ci"] for k, v in data["records"].items()})
               for arm, data in zip(arms, (reference, current), strict=True)}
    for sample, (trial, route, arm) in zip(run["samples"], order, strict=True):
        check_time(sample, run["start"]["cores"])
        assert sample["trial"] == trial and sample["route"] == route and sample["arm"] == arm
        assert sample["code"] == sample["builds"] == 0 and sample["built"] == []
        assert sample["targets"] == targets[arm] and sample["checked"] == 100
        assert sample["changed"] == (0 if trial else 100)
        if trial:
            timers[route][arm].append(sample["ms"])
    return {route: {a: dict(median=median(t), low=min(t), high=max(t), n=5) for a, t in rows.items()}
            for route, rows in timers.items()}
