import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from branches import branch_set, frozen, ms, revision, sha, verify_git
from trials import BLOCK, DAEMON, inventory
import two_apps as apps
from zones import Experiment


def plain_driver(cli, folder):
    shutil.copytree(cli.parents[1], folder, symlinks=True)
    entry = folder / "share/clot/tree.nix"
    original = entry.read_text()
    definition, = re.findall(r"tree = import (/nix/store/\S+-tree.nix) tools", original)
    pooled = "trees = import " + definition + " tools { inherit snapshot expected expectedDrv; many = true; };"
    plain = "trees = map (job: import " + definition + " tools job) (builtins.fromJSON snapshot);"
    assert original.count(pooled) == 1 and entry.is_symlink()
    assert entry.parent.resolve() == entry.parent and entry.parent.is_relative_to(folder)
    entry.parent.chmod(0o700)
    entry.unlink()
    entry.write_text(original.replace(pooled, plain))
    return folder / "bin/clot"


def runs(cli, folder, names, independent):
    folder.mkdir()
    if not independent:
        shared = Experiment(cli, folder)
        return {name: shared for name in names}
    result = {}
    for name in names:
        (folder / name).mkdir()
        result[name] = Experiment(cli, folder / name)
    return result


def cpu(who):
    t = resource.getrusage(who)
    return (t.ru_utime + t.ru_stime) * 1000


def invoke(jobs, grouped, workers, mirror):
    prefix = DAEMON if mirror else BLOCK
    flags = ["--mirror", mirror] if mirror else []
    calls = []
    if grouped:
        run = jobs[0][0]
        assert all(v is run for v, _ in jobs)
        for index in range(workers):
            group = jobs[index * len(jobs) // workers:(index + 1) * len(jobs) // workers]
            assert len(group) >= 2
            calls.append((run, ["install-many", *flags, *(p / "app" for _, p in group)]))
    else:
        calls = [(run, ["install", p / "app", *flags]) for run, p in jobs]

    def process(item):
        run, args = item
        env = run.env if mirror else dict(run.env, PATH="/no-nix")
        result = subprocess.run([*prefix, run.cli, *args], cwd=run.work, env=env,
                                capture_output=True, timeout=240)
        if result.returncode:
            raise RuntimeError((result.returncode, args[0], result.stderr.decode()[-800:]))
        obj = json.loads(result.stdout)
        return (obj["installs"] if grouped else [obj], result.returncode, result.stderr)

    own, children = cpu(resource.RUSAGE_SELF), cpu(resource.RUSAGE_CHILDREN)
    start = perf_counter_ns()
    if workers == 1:
        responses = [process(call) for call in calls]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            responses = list(pool.map(process, calls))
    elapsed = ms(start)
    child_ms = cpu(resource.RUSAGE_CHILDREN) - children
    parent_ms = cpu(resource.RUSAGE_SELF) - own
    outcomes = [r for items, _, _ in responses for r in items]
    builds = sum(len(re.findall(rb"building '(/[^']+\.drv)'", err)) for _, _, err in responses)
    assert not builds and len(outcomes) == len(jobs)
    sample = dict(ms=elapsed, cpuMs=round(child_ms, 3), driverCpuMs=round(parent_ms, 3),
                  calls=len(responses), workers=workers, errors=sum(code != 0 for _, code, _ in responses),
                  builds=builds, receipt=sha(outcomes), changed=sum(r["changed"] for r in outcomes),
                  nix=sum(r["route"] == "nix" for r in outcomes))
    return outcomes, sample


def confirm_store(objects, records):
    paths = {"/nix/store/" + r["root"]: "/nix/store/" + r["drv"] for r in records}
    assert len(paths) == len(records)
    base = [*DAEMON, "nix"]
    details = json.loads(subprocess.check_output([*base, "path-info", "--offline", "--json", "--json-format", "1",
                         "--recursive", *(drv + "^*" for drv in paths.values())], timeout=120))
    assert {p: dict(path=p, narHash=v["narHash"], references=sorted(v["references"]))
            for p, v in details.items()} == objects
    assert all(details[p]["deriver"] == drv for p, drv in paths.items())
    subprocess.run([*base, "store", "--offline", "verify", "--recursive", *paths],
                   check=True, timeout=120, capture_output=True)


def rotate(names, projects):
    groups = {}
    for key in names:
        pair = projects[key][1]
        groups.setdefault(pair[0], []).append(key)
    if len(names) == 2:
        groups = {0: names}
    changed = {}
    for group in groups.values():
        assert len(group) >= 2
        changed.update(zip(group, group[1:] + group[:1], strict=True))
    assert set(changed.values()) == set(names) and all(changed[n] != n for n in names)
    return changed


def plan(names, projects):
    base = {name: name for name in names}
    return dict(admit=base, fresh=base, repeat=base, rotate=rotate(names, projects), restore=base,
                one={**base, names[0]: "main"})


def counts(records, names, desired, phase):
    changes = []
    source = {key: key for key in names}
    if phase == "restore":
        source = desired["rotate"]
    result = []
    for name in names:
        key = desired[phase][name]
        before = records[source[name]]["outputs"]
        after = records[key]["outputs"]
        delta = sum(before.get(k) != after.get(k) for k in before.keys() | after.keys())
        if phase in ("admit", "fresh"):
            assert not delta
        else:
            if phase in ("rotate", "restore"):
                assert delta == (9 if len(names) == 2 else 5)
            else:
                assert delta == 5 * (phase == "one" and name == names[0])
        changes.append(delta)
        miss = phase == "admit" or (phase == "one" and name == names[0])
        result.append(dict(target=records[key]["target"], changed=bool(delta) or phase in ("admit", "fresh"),
                           route="nix" if miss else "tracked", observations=26))
    return result, sum(changes)


def order(names, trial):
    start = trial // 2 % len(names)
    keys = names[start:] + names[:start]
    return keys[::-1] if trial % 2 else keys


class Study:
    def __init__(self, cli, fixture, folder, size, evidence):
        self.cli, self.fixture, self.folder = cli, fixture, folder
        self.data = json.loads(evidence.read_bytes())
        assert self.data["schema"] == 2 and self.data["size"] == size and self.data["leases"] == size + 1
        assert self.data["cli"] == str(cli)
        self.control = plain_driver(cli, folder / "ordinary")
        self.records = self.data["clot"]["branches"]
        apps.prepare(fixture)
        tree = folder / "checkout"
        tree.mkdir()
        stamp = perf_counter_ns()
        self.projects, self.locks = branch_set(tree, fixture, folder, size)
        self.setup = ms(stamp)
        self.names = [name for name in self.projects if name != "main"]
        self.inputs = verify_git(self.projects)
        assert json.loads(json.dumps(self.inputs)) == self.data["git"]
        self.base = {key: frozen(p) for key, (p, _) in self.projects.items()}
        self.desired = plan(self.names, self.projects)
        self.samples = []

    def state(self, tag, arm):
        return runs(self.control if arm == "plain" else self.cli,
                    self.folder / f"state-{tag}-{arm}", self.names, arm == "sharded")

    def release(self, holders):
        for key in self.names:
            project = self.projects[key][0]
            path = project / "app/node_modules"
            anchor = holders[key].roots / Path(os.readlink(path)).name
            assert path.is_symlink() and os.path.samestat(path.lstat(), anchor.lstat())
            path.unlink()
            apps.apply(project, self.locks, self.projects[key][1])
            assert frozen(project) == self.base[key]

    def sample(self, trial, position, phase, arm, states, workers, *, tune=False, check_all=False):
        grouped = arm in ("batch", "plain", "groups")
        threads = workers if arm in ("parallel", "sharded", "groups") else 1
        mirror = self.fixture / "mirror" if phase in ("admit", "one") else None
        expected, moved = counts(self.records, self.names, self.desired, phase)
        wanted = self.desired[phase]
        jobs, old = [], {}
        for name in self.names:
            project = self.projects[name][0]
            jobs.append((states[name], project))
            link = project / "app/node_modules"
            if phase in ("fresh", "admit"):
                assert not os.path.lexists(link)
            else:
                previous = self.desired["rotate"][name] if phase == "restore" else name
                assert link.resolve(strict=True).name == self.records[previous]["target"]["root"]
                old[name] = link.lstat()
            apps.apply(project, self.locks, self.projects[wanted[name]][1])
            assert frozen(project) == self.base[wanted[name]]

        outcomes, sample = invoke(jobs, grouped, threads, mirror)
        assert outcomes == expected
        objects = set()
        for name, row in zip(self.names, outcomes, strict=True):
            link = self.projects[name][0] / "app/node_modules"
            target = row["target"]["root"]
            assert link.is_symlink() and link.resolve(strict=True) == Path("/nix/store") / target
            assert link.lstat().st_nlink == 2 and os.path.samestat(link.lstat(), (states[name].roots / target).lstat())
            if name in old:
                assert os.path.samestat(old[name], link.lstat()) != row["changed"]
            assert frozen(self.projects[name][0]) == self.base[wanted[name]]
            objects.update((self.data["clot"]["base"] | self.records[wanted[name]]["outputs"]).values())
        checked = [self.names[(trial * 11 + position) % len(self.names)]]
        if phase == "one":
            checked = [self.names[0]]
        if not tune:
            records = {p: self.data["clot"]["objects"][p] for p in objects}
            confirm_store(records, [item["target"] for item in outcomes])
            key = checked[0]
            evidence = states[key].call(self.projects[key][0], "proof")
            assert evidence["target"] == self.records[wanted[key]]["target"]
            if check_all or (trial, phase, arm) == (0, "admit", "batch"):
                checked = self.names
            for name in checked:
                case = wanted[name]
                observation = apps.observe(self.fixture, self.projects[name][0], self.locks, self.projects[case][1])
                assert sha(observation) == self.data["npm"][case]["oracle"]
        sample.update(trial=trial, position=position, phase=phase, arm=arm, paths=len(objects),
                      pathChanges=moved, checked=[] if tune else checked)
        self.samples.append(sample)
        print(trial, phase, arm, threads, sample["ms"], "ms", sample["changed"], "published",
              len(objects), "outputs", file=sys.stderr, flush=True)

    def targeted(self, trial, states):
        name = self.names[0]
        run = states[name]
        project = self.projects[name][0]
        assert (project / "app/node_modules").resolve(strict=True).name == self.records[name]["target"]["root"]
        apps.apply(project, self.locks, self.projects["main"][1])
        outcomes, sample = invoke([(run, project)], False, 1, self.fixture / "mirror")
        expected, moved = counts(self.records, self.names, self.desired, "one")
        assert outcomes == expected[:1] and moved == 5
        actual = run.call(project, "proof")
        assert actual["target"] == self.records["main"]["target"] and frozen(project) == self.base["main"]
        assert sha(apps.observe(self.fixture, project, self.locks)) == self.data["npm"]["main"]["oracle"]
        sample.update(trial=trial, position=0, phase="known", arm="targeted", paths=len(actual["paths"]),
                      pathChanges=moved, checked=[name])
        self.samples.append(sample)

    def retained(self):
        from statistics import median

        state = self.state("shared", "batch")
        self.sample(0, 0, "admit", "batch", state, 1, tune=True)
        prime = self.samples.pop()
        self.release(state)
        widths = [2, 4, 8, 12, 16]
        for trial in range(6):
            for i, width in enumerate(order(widths, trial)):
                for arm in order(["parallel", "groups"], trial):
                    self.sample(trial, i, "fresh", arm, state, width, tune=True)
                    self.release(state)
            assert self.inputs == verify_git(self.projects)
        calibration, self.samples = self.samples, []
        chosen = {}
        for arm in ("parallel", "groups"):
            times = {w: median(s["ms"] for s in calibration if s["arm"] == arm and s["workers"] == w)
                     for w in widths}
            chosen[arm] = min(widths, key=lambda w: (times[w], w))
        for trial in range(6):
            for i, arm in enumerate(order(["individual", "parallel", "batch", "groups"], trial)):
                for phase in ("fresh", "repeat", "rotate", "restore"):
                    self.sample(trial, i, phase, arm, state, chosen.get(arm, 1),
                                check_all=trial == 0 and phase == "fresh")
                self.release(state)
            assert self.inputs == verify_git(self.projects)
        return dict(prime=prime, calibration=calibration, clients=chosen)

    def trial(self, trial, workers):
        ready = {}
        for i, arm in enumerate(order(["individual", "plain", "sharded", "batch"], trial)):
            state = self.state(trial, arm)
            self.sample(trial, i, "admit", arm, state, workers)
            if arm == "sharded":
                self.targeted(trial, state)
            self.release(state)
            ready[arm] = state
        for i, arm in enumerate(order(["individual", "parallel", "batch"], trial)):
            state = ready["individual" if arm == "parallel" else arm]
            for phase in ("fresh", "repeat", "rotate", "restore", "one"):
                if phase == "one" and arm == "parallel":
                    continue
                self.sample(trial, i, phase, arm, state, workers)
            self.release(state)
        assert self.inputs == verify_git(self.projects)

    def tune(self, trial):
        state = self.state(trial, "batch")
        self.sample(trial, 0, "admit", "batch", state, 1, tune=True)
        self.release(state)
        for i, width in enumerate(order([2, 4, 8, 12, 16], trial)):
            sharded = self.state(f"{trial}-{width}", "sharded")
            self.sample(trial, i, "admit", "sharded", sharded, width, tune=True)
            self.release(sharded)
            self.sample(trial, i, "fresh", "parallel", state, width, tune=True)
            self.release(state)
        assert self.inputs == verify_git(self.projects)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check matched, divergent Git worktrees on a populated Nix daemon")
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--against", type=Path, required=True)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    parser.add_argument("--rounds", type=int, choices=(1, 2, 6), default=6)
    parser.add_argument("--workers", type=int, choices=(2, 4, 8, 12, 16), default=8)
    diagnostics = parser.add_mutually_exclusive_group()
    diagnostics.add_argument("--tune", action="store_true")
    diagnostics.add_argument("--profile", action="store_true")
    diagnostics.add_argument("--retained", action="store_true", help="compare parallel calls on 100 retained checkouts")
    args = parser.parse_args()
    if not __debug__ or args.tune and args.size != 16:
        parser.error("keep assertions enabled and use 16 worktrees when tuning")
    if args.retained and (args.size != 100 or args.rounds != 6):
        parser.error("the retained comparison uses six rounds and 100 worktrees")
    source, start = revision(), inventory()
    with TemporaryDirectory(suffix=".noindex") as temp:
        experiment = Study(args.cli.resolve(strict=True), args.fixture.resolve(strict=True),
                           Path(temp).resolve(), args.size, args.against)
        if args.profile:
            import branch_profile
            print(json.dumps(branch_profile.profile(experiment, source, start, plain_driver), indent=2))
            raise SystemExit(0)
        extra = {}
        if args.retained:
            extra = experiment.retained()
        else:
            for i in range(args.rounds):
                if args.tune:
                    experiment.tune(i)
                else:
                    experiment.trial(i, args.workers)
        assert revision() == source
        print(json.dumps(dict(schema=1, source=source, cli=str(experiment.cli), start=start, end=inventory(),
                              setupMs=experiment.setup, size=args.size, rounds=args.rounds, tune=args.tune,
                              inputDigest=sha(experiment.data["git"]), rotation=experiment.desired["rotate"],
                              samples=experiment.samples, **extra), indent=2))
