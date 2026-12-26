"""Verify real interrupted replacement and collection only in disposable Nix stores."""
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from fixture import ROOT
import group_retention
import identities
from isolated import Scratch, named_holds
from linked import Linked, zone_files
import reference as npm
from retention import exercise
import two_apps as apps


def wrong_owner(run, fixture):
    source = identities.owners(fixture, run.work, registry_packages=True)
    link = source / "app/node_modules"
    entry = run.cli.parents[1] / "share/clot/tree.nix"
    original = entry.read_text()
    definition, = re.findall(r"tree = import (/nix/store/\S+-tree.nix) tools", original)
    recipe = Path(definition).read_text()
    drift = entry.with_name("crossed.nix")
    label = 'clot-slot-${id}-${slot}'
    edge = 'path = toString outputs.${edge.target};'
    layout = 'imports ++ map packageLink graphForZone.layout'
    bins = 'inherit (instances.${key}) bins;'
    cases = [
        ("alias", layout, layout + ' ++ (if id == "first" then [((packageLink "node_modules/typescript") '
          '// { name = "extra"; bins = []; })] else [])', "unexpected module layout"),
        ("command", bins, 'bins = instances.${key}.bins ++ (if id == "first" && name == "typescript" then '
          '[{name = "extra"; path = "bin/tsc";}] else []);', "unexpected executable layout"),
        ("collapse", label, 'clot-slot-first-${slot}', "package belongs to another slot"),
        ("swap", label, 'clot-slot-${if id == "first" then "second" else "first"}-${slot}',
         "package belongs to another slot"),
        ("exchange", edge, 'path = toString (if edge.target == "first" then outputs.second '
                           'else if edge.target == "second" then outputs.first else outputs.${edge.target});',
         "producer root belongs to another zone"),
    ]
    try:
        entry.write_text(original.replace(definition, "./crossed.nix"))
        for name, needle, replacement, error in cases:
            assert recipe.count(needle) == 1
            drift.write_text(recipe.replace(needle, replacement))
            run.call(source, "install", "--nix", "--mirror", fixture / "mirror", reject=error)
            assert not list(run.roots.iterdir()) and not os.path.lexists(link)
            print(name, "refused before admission", flush=True)
    finally:
        entry.write_text(original)


def check(cli, fixture):
    extra = apps.prepare(fixture)
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as tmp:
        work = Path(tmp)
        store = Scratch(work)
        run = store.driver(cli)
        npm.seed_cache(fixture, work, extra)
        wrong_owner(run, fixture)
        base = work / "base"
        apps.projects(fixture, base)
        locks = apps.variants(base, work)
        repo = Linked(base, zone_files(base))
        new = (next(iter(apps.PINS)), apps.BASE)
        count = 11 + sum(len(apps.package_names(k)) for k in apps.SIDES)
        observations = []

        def edit(project):
            apps.apply(project, locks, new)

        def observe(project, pair):
            apps.observe(fixture, project, locks, pair)

        def inspect(live, gone):
            observations.append(named_holds(store, run.roots, live, gone, count))

        report = exercise(run, store.collect, repo, edit, apps.DEFAULT, new, observe,
                          count, 5, fixture / "mirror", inspect=inspect)
        assert observations[0] == observations[1]
        both = (count - 5, 10, 0)
        assert [(r["two"], r["one"], r["none"]) for r in observations] == [
            both, both, (0, count, 5), (0, 0, count)]
        report["namedRoots"] = dict(zip(report["checkpoints"], observations, strict=True))
        report["groupSizes"] = group_retention.check(run, store, repo, fixture, locks, count)
        return report
