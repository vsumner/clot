"""Check that false claims about changed paths, receipts and missing work fail replay."""
from copy import deepcopy
import unified_results as check
from unified_summary import benchmark, cohort


def rejected(check, original, mutation):
    data = deepcopy(original)
    mutation(data)
    try:
        check(data)
    except (AssertionError, KeyError, ValueError):
        return 1
    raise AssertionError("broken evidence accepted")


def test():
    count = 0
    for system in check.TARGETS:
        source = check.load("unified-" + system)
        ref = check.load("../portable/proofs")["targets"][system]["public"]

        def validate(data):
            return check.graph(data, ref)

        validate(source)
        count += rejected(validate, source, lambda d: d["cases"]["lib"].update(outputs=d["cases"]["binding"]["outputs"]))
        count += rejected(validate, source, lambda d: d["cases"]["spare"]["paths"][0].update(narHash="bad"))
        count += rejected(validate, source, lambda d: d["cases"]["opposite"]["app"].update(lib="provider@1.0.2"))
        count += rejected(validate, source, lambda d: d["retention"]["checkpoints"]["one"]["live"].pop())
        count += rejected(validate, source, lambda d: d["base"]["observed"].pop())
        count += rejected(validate, source, lambda d: d["base"]["pins"]["lib"].update(output=d["labels"]["binding"]))
        count += rejected(validate, source, lambda d: d["retention"]["new"].update(lib="provider@1.0.0"))
        holds = check.load("roots-" + system)

        def names(data):
            return check.named_roots(data, source)

        names(holds)
        count += rejected(names, holds, lambda d: d["namedRoots"]["both"].update(sha256="bad"))
        count += rejected(names, holds, lambda d: d["namedRoots"]["one"].update(none=0))

    trials = check.load("paired")
    groups = check.load("worktrees")
    count += rejected(benchmark, trials, lambda d: d["warm"][2]["samples"]["tracked"]["fresh"].update(code=1))
    count += rejected(benchmark, trials, lambda d: d["cold"][3]["samples"]["nix"]["target"].update(root="wrong"))
    count += rejected(benchmark, trials, lambda d: d["profiles"][0]["retained"]["spans"].append(["nix build", 1]))
    count += rejected(cohort, groups, lambda d: d["rounds"][1]["arms"]["npm"]["samples"].pop())
    count += rejected(cohort, groups, lambda d: d["rounds"][2]["arms"]["batch"].update(links=1))
    count += rejected(cohort, groups, lambda d: d["rounds"][3]["arms"]["batch"].update(firstMs=0))
    count += rejected(cohort, groups, lambda d: d["rounds"][4]["arms"]["batch"]["samples"][1].update(receipt="bad"))
    count += rejected(benchmark, trials, lambda d: d["cold"][1]["samples"]["tracked"].update(ms=-1))
    count += rejected(cohort, groups, lambda d: d["rounds"][0].update(order=d["rounds"][1]["order"]))
    print(count, "deliberately corrupted evidence checks refused")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    test()
