from statistics import median

from branch_records import check_time, duration, same_machine, stamp

WIDTHS = [2, 4, 8, 12, 16]
FIRST = ["individual", "plain", "sharded", "batch"]
REUSE = ["individual", "parallel", "batch"]
ACTIONS = ["fresh", "repeat", "rotate", "restore"]


def stats(values):
    return dict(median=median(values), minimum=min(values), maximum=max(values))


def prefix(data, size):
    names = list(data["git"]["branches"])[:size + 1]
    return dict(files=data["git"]["files"], branches={name: data["git"]["branches"][name] for name in names})


def validate_setup(data, result, size):
    assert result["schema"] == 1 and result["size"] == size and result["cli"] == data["cli"]
    assert result["source"] == data["source"] and duration(result["setupMs"]) and result["rounds"] == 6
    assert result["inputDigest"] == stamp(prefix(data, size))
    same_machine(data, result)
    names = list(prefix(data, size)["branches"])[1:]
    assert result["rotation"].keys() == set(names) == set(result["rotation"].values())
    return names


def receipts(data, names, rotation, phase):
    rows, paths, changed = [], set(), 0
    initial = data["clot"]["base"]
    examples = data["clot"]["branches"]
    for i, name in enumerate(names):
        before = rotation[name] if phase == "restore" else name
        first = phase in ("one", "known") and i == 0
        after = "main" if first else (rotation[name] if phase == "rotate" else name)
        current = initial | examples[after]["outputs"]
        previous = initial | examples[before]["outputs"]
        delta = sum(previous[k] != path for k, path in current.items())
        if phase in ("rotate", "restore"):
            assert delta == (9 if len(names) == 2 else 5)
            a, b = (data["git"]["branches"][k]["pair"] for k in (before, after))
            assert a[1] != b[1] and (a[0] == b[0]) == (len(names) > 2)
        else:
            assert delta == 5 * first
        changed += delta
        paths.update(current.values())
        via = "nix" if phase == "admit" or first else "tracked"
        rows.append(dict(target=examples[after]["target"], changed=phase in ("admit", "fresh") or delta > 0,
                         route=via, observations=26))
    return dict(receipt=stamp(rows), paths=len(paths), pathChanges=changed, changed=sum(r["changed"] for r in rows),
                nix=sum(r["route"] == "nix" for r in rows), errors=0, builds=0)


def measurement(sample, expected, names, cores):
    for field, value in expected.items():
        assert type(sample[field]) is type(value) and sample[field] == value, (field, sample["phase"], sample["arm"])
    assert all(type(sample[k]) is int for k in ("calls", "workers", "position", "trial"))
    assert duration(sample["driverCpuMs"])
    check_time(sample, cores)
    grouped = sample["arm"] in ("batch", "plain", "targeted", "groups")
    assert sample["calls"] == (sample["workers"] if grouped else len(names))


def order_of(samples):
    return [(s["trial"], s["phase"], s["arm"], s["workers"], s["position"]) for s in samples]


def sequence(values, trial):
    offset = trial // 2 % len(values)
    order = values[offset:] + values[:offset]
    return enumerate(order[::-1] if trial % 2 else order)


def schedule(samples, width=None):
    expected = []
    for t in range(6):
        if width is None:
            expected.append((t, "admit", "batch", 1, 0))
            for i, workers in sequence(WIDTHS, t):
                expected.extend([(t, "admit", "sharded", workers, i), (t, "fresh", "parallel", workers, i)])
            continue
        for i, arm in sequence(FIRST, t):
            expected.append((t, "admit", arm, width if arm == "sharded" else 1, i))
            if arm == "sharded":
                expected.append((t, "known", "targeted", 1, 0))
        for i, arm in sequence(REUSE, t):
            for phase in ACTIONS:
                expected.append((t, phase, arm, width if arm == "parallel" else 1, i))
            if arm != "parallel":
                expected.append((t, "one", arm, 1, i))
    assert order_of(samples) == expected


def tuning(data, result):
    names = validate_setup(data, result, 16)
    assert result["tune"] is True
    schedule(result["samples"])
    summaries = {}
    for arm, phase in (("batch", "admit"), ("parallel", "fresh"), ("sharded", "admit")):
        expected = receipts(data, names, result["rotation"], phase)
        summaries[arm] = {}
        for width in ([1] if arm == "batch" else WIDTHS):
            samples = [s for s in result["samples"] if (s["arm"], s["workers"]) == (arm, width)]
            for row in samples:
                assert row["phase"] == phase and not row["checked"]
                measurement(row, expected, names, data["start"]["cores"])
            summaries[arm][width] = stats([s["ms"] for s in samples])
    a, b = summaries["parallel"], summaries["sharded"]
    x, y = (min(r["median"] for r in rows.values()) for rows in (a, b))
    winner = min(a, key=lambda k: (a[k]["median"]/x + b[k]["median"]/y, k))
    return winner, summaries


def paired(left, right):
    ratios = [a/b for a, b in zip(left, right, strict=True)]
    wins = sum(x > 1 for x in ratios)
    return dict(ratio=round(median(ratios), 3), wins=wins, gate=median(ratios) >= 1.25 and wins >= 5,
                low=round(min(ratios), 3), high=round(max(ratios), 3))


def probes(row, names, *, retained=False):
    checked = [names[(row["trial"] * 11 + row["position"]) % len(names)]]
    if row["trial"] == 0 and ((row["phase"], row["arm"]) == ("admit", "batch")
                              or retained and row["phase"] == "fresh"):
        checked = names
    elif row["phase"] in ("one", "known"):
        checked = names[:1]
    assert row["checked"] == checked


def summarize(runs, reference):
    result = {}
    elapsed = {arm: [r["ms"] for r in samples] for arm, samples in runs.items()}
    for arm, samples in runs.items():
        record = dict(**stats(elapsed[arm]), childCpu=stats([r["cpuMs"] for r in samples]),
                      driverCpu=stats([r["driverCpuMs"] for r in samples]))
        if reference in runs and arm != reference:
            record.update(paired(elapsed[arm], elapsed[reference]))
        result[arm] = record
    return result


def totals(rows, size):
    return dict(samples=len(rows), calls=sum(r["calls"] for r in rows),
                receipts=sum(1 if r["phase"] == "known" else size for r in rows),
                changed=sum(r["changed"] for r in rows), nix=sum(r["nix"] for r in rows),
                errors=sum(r["errors"] for r in rows))


def performance(data, result, size, width):
    names = validate_setup(data, result, size)
    assert result["tune"] is False
    schedule(result["samples"], width)
    phases = {"admit": FIRST, "known": ["targeted"], **{p: REUSE for p in ACTIONS}, "one": ["individual", "batch"]}
    summary = {}
    for phase, arms in phases.items():
        subset = names[:1] if phase == "known" else names
        expected = receipts(data, subset, result["rotation"], phase)
        runs = {arm: [s for s in result["samples"] if s["arm"] == arm and s["phase"] == phase] for arm in arms}
        for samples in runs.values():
            for row in samples:
                measurement(row, expected, subset, data["start"]["cores"])
                probes(row, names)
        summary[phase] = summarize(runs, "batch")
    total = totals(result["samples"], size)
    assert total == dict(samples=114, calls=6*(11*size + 8), receipts=6*(18*size + 1),
                         changed=6*(13*size + 3), nix=6*(4*size + 3), errors=0)
    return dict(total=total, phases=summary)


def profile(data, report):
    assert report["source"] == data["source"] and report["cli"] == data["cli"]
    assert report["schema"] == 1 and report["size"] == 100 and len(report["samples"]) == 6
    same_machine(data, report)
    pairs = [v["pair"] for k, v in data["git"]["branches"].items() if k != "main"]
    for mode in ("plain", "batch"):
        for phase in ("admit", "fresh", "repeat"):
            result = report["samples"][mode + "-" + phase]
            counts = {key: item["calls"] for key, item in result["spans"].items()}
            for row in result["spans"].values():
                assert type(row["calls"]) is int and all(duration(row[k]) for k in ("sumMs", "spanMs"))
                if row["calls"] == 1:
                    assert row["sumMs"] == row["spanMs"]
                else:
                    assert row["sumMs"] <= (row["spanMs"] + 0.001) * min(8, row["calls"])
            reads = 600 if phase == "admit" else 300
            expected = {"select compile-many": 1, "compile_checkouts": 1, "capture": reads, "archives": reads,
                        "confirm": 100, "publish": 100, "check_bindings": 100, "admitted": 300}
            if phase == "admit":
                expected.update({"nix build": 1, "nix store": 1, "nix path-info": 1, "verify_all": 1,
                                 "realize_many": 1, "nix-store": 100, "verify": 100, "admit": 100})
                public = sum(12 + (a != b) for a, b in pairs) if mode == "plain" else 22
                assert result["archives"] == dict(registry=public, vendor=500)
            else:
                assert result["archives"] == dict(registry=0, vendor=0)
            assert counts == expected
    return {key: entry["archives"] for key, entry in report["samples"].items() if key.endswith("admit")}


def retained(data, result):
    names = validate_setup(data, result, 100)
    prime = result["prime"]
    assert result["tune"] is False and (prime["phase"], prime["arm"], prime["workers"]) == ("admit", "batch", 1)
    assert not prime["checked"] and prime["trial"] == prime["position"] == 0
    measurement(prime, receipts(data, names, result["rotation"], "admit"), names, data["start"]["cores"])
    wanted = {phase: receipts(data, names, result["rotation"], phase) for phase in ACTIONS}
    calibration = result["calibration"]
    clients, choices = {}, {}
    for arm in ("parallel", "groups"):
        choices[arm] = {}
        for w in WIDTHS:
            rows = [r for r in calibration if (r["arm"], r["workers"]) == (arm, w)]
            assert [r["trial"] for r in rows] == list(range(6))
            for row in rows:
                assert row["phase"] == "fresh" and not row["checked"]
                measurement(row, wanted["fresh"], names, data["start"]["cores"])
            choices[arm][w] = stats([r["ms"] for r in rows])
        clients[arm] = min(WIDTHS, key=lambda width: (choices[arm][width]["median"], width))
    assert clients == result["clients"]
    expected, tune = [], []
    methods = ["individual", "parallel", "batch", "groups"]
    for t in range(6):
        for i, w in sequence(WIDTHS, t):
            for _, arm in sequence(["parallel", "groups"], t):
                tune.append((t, "fresh", arm, w, i))
        for i, arm in sequence(methods, t):
            for phase in ACTIONS:
                expected.append((t, phase, arm, clients.get(arm, 1), i))
    rows = result["samples"]
    assert order_of(calibration) == tune and order_of(rows) == expected
    for row in rows:
        measurement(row, wanted[row["phase"]], names, data["start"]["cores"])
        probes(row, names, retained=True)
    results = {}
    for phase in ACTIONS:
        runs = {arm: [r for r in rows if r["phase"] == phase and r["arm"] == arm] for arm in methods}
        results[phase] = summarize(runs, "groups")
    total = totals(rows, 100)
    assert total == dict(samples=96, calls=24*(201 + clients["groups"]), receipts=9600, changed=7200, nix=0, errors=0)
    return dict(total=total, clients=clients, calibration=choices, phases=results)
