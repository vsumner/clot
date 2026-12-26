# Editing one workspace without changing another

**Keep editable sources in their checkout. Let Nix share immutable inputs.** On an Apple Silicon Mac, Clot matched pnpm's peer choices and edit visibility across [100 different locks](live/100.json). A Node process loaded all 100 working copies and 100 CI snapshots in one module cache. A second process loaded them in reverse. All 200 live reader objects stayed distinct. The frozen applications continued to return their original values after every edit.

An edit in place required no command. When an editor replaced the file by renaming a new one over it, a direct link saw the replacement immediately. The injected reader still pointed at the old file. Running `clot install --live` rebound the hardlink without changing a single Nix path. A fresh process saw the new value in both contexts.

## One branch up close

In `work-001`, the application imports `@zone/lib` and `@zone/binding`. Both declare the same `reader` workspace dependency with `injected: true`. Their respective providers are 1.0.100 and 1.0.200. pnpm recorded `link:../reader` for lib and `file:reader(provider@file:binding/vendor/provider.tgz)` for binding. The reader has lib's provider as a development dependency. [pnpm normally reuses a link when the peers match](https://pnpm.io/workspaces#dedupeinjecteddeps). [Injection](https://pnpm.io/package_json#dependenciesmetainjected) preserves a different peer context for the second consumer.

| Fresh Node load | lib, direct | binding, injected | Both in frozen CI |
| --- | --- | --- | --- |
| Initial install | base | base | base |
| Write in place | work-001-write | work-001-write | base |
| Atomic save | work-001-save | work-001-write | base |
| Refresh | work-001-save | work-001-save | base |

`work-002` reverses which consumer uses a direct link. Its providers are 1.0.101 and 1.0.201. Its edits retained their own `work-002` values. The [actual Node rows](live/rebuild-100.json) cover every branch. The [native control](../portable/test/live_native.py) used pnpm 12.9.0 in a separate copy, with network access denied, lifecycle scripts disabled and the pnpmfile ignored. pnpm generated each v9 lock and installed it frozen twice. Clot only read it.

## One lock, one frozen snapshot, 100 separate edits

Different Nix roots could hide a mistake in checkout ownership. A [second test](../portable/test/live_shared.py) started 100 linked worktrees at **one Git commit** with the exact tree, pnpm lock and Nix targets from `work-001`. All 100 live leases shared one root. All 100 CI leases shared another. Each checkout had the same two distinct peer bindings.

1. We wrote a different marker into each reader, one checkout at a time.
2. We replaced the 100 files in the opposite order. In every checkout the direct and injected consumers then saw different revisions.
3. We refreshed one checkout at a time in a third order, with Nix unavailable. Each time, `clot proof --live` first rejected the stale injection. Only the selected checkout switched.
4. In `work-051` Clot refused the old CI pin on the edited source. We then built a new snapshot for that checkout. The other 99 kept the original. After restoring the source we repinned the original without Nix. Pruning released exactly the extra root.

At each step, two fresh Node processes checked all 200 apps, one in each order. The driver checked the exact file paths, hardlink identities, peer bindings, checkout selectors and leases. [The recorded checks](live/shared.json) cover 303 states and 121,200 application lookups including cache hits on the shared CI path. The results command reconstructs each expected state and compares its digest.

Nix verified 27 distinct outputs across the common live root, the initial CI root and the three new snapshots from runs at 2, 16 and 100. Each pair of closures shared exactly the two providers. The three additional snapshots have no remaining leases. The native pnpm comparison runs separately on the same lock.

## What a frozen build guarantees

Use the portable CLI at `.lab/portable/check-tools/clot/bin/clot` after `./check --live`. Run it from one of the synthetic workspace roots. Set `CLOT_ROOTS` to an absolute, owner-only directory with mode `0700` outside the checkout on the same filesystem.

```sh
clot plan --live
clot install --live
clot proof --live
clot install --frozen
clot proof --frozen
```

- Live mode installs a local `node_modules` projection. One locked Nix root holds two provider outputs. Checkout files remain editable. After an atomic replacement, `proof --live` rejects the stale injection even if the new file contains identical bytes. Re-run `install --live` to refresh. A moved checkout requires `install --live --relink` and the same filesystem identity. A different checkout occupying its old address cannot supply its reader.
- Frozen mode creates a separate `.clot-ci` lease. The app at `.clot-ci/@zone/app` includes the entry module, local packages, their peer bindings and immutable providers. The immutable app works with the source checkout renamed away. Keep its lease to retain the tree across collection. The lock alone cannot pin editable workspace files. A new `install --frozen` snapshots their **current** bytes. For exact CI replay, start from a clean checkout and pass the trusted `target.root` basename from an earlier install as `clot install --frozen --expect "$root"`. Clot refuses a different result before replacing the existing snapshot.
- Proof compares the current inputs to the installed view. After a source edit the earlier CI application is still runnable, but `proof --frozen` rejects it as proof of the edited inputs. Add `--nix` to either install to force fresh Nix evaluation and closure verification. Batch requests use `clot install-many --live DIR DIR...` or `--frozen`, with 2 to 100 separate worktrees. Publication switches one checkout at a time.

[Blood](../portable/src/select/workspace.blood) checks the importers, peer snapshots, archive identities and direct versus injected targets. It emits ordinary zones and imports with separate source and context identifiers. The [host](../portable/pnpm_workspace.py) captures exact inputs, checks archive bytes and validates the result.

The [Nix builder](../portable/tree.nix) realizes providers and frozen modules. The [projection](../portable/projection.py) uses stable member links and one checkout-specific selector. Its staged lease holds the backing closure before the selector changes. No new resolution, committed Clot lock, package cache or server is needed.

## What isolation means

In one CommonJS cache, two modules loaded from the [same resolved filename](https://nodejs.org/api/modules.html#caching) can share mutable exports. The study deliberately reuses provider paths. On three linked checkouts, two identical local archives both declared `provider@1.0.1`. We changed one archive's bytes in the middle checkout. pnpm changed one integrity field. The other checkouts kept all their paths. Live changed two paths in the middle checkout, its provider and root. Frozen also changed its contextual reader, consuming package and app.

The [mutable provider test](../portable/test/live_sibling.py) appended to an exported array. In one ordinary module cache, another app using the identical provider path saw the mutation. With [one Node worker per app](../portable/test/live_workers.cjs), the arrays were separate.

The full-size control marked module-cache records in memory. Across 400 provider loads, a shared cache had 380 prior hits. Two hundred workers, at most four concurrently, had zero cross-app hits on the same 20 paths. Workers kept the same provider and reader values. Use separate processes or workers when runtime state must be isolated. Clot does not launch workers automatically. Workers share process privileges.

## What Nix could reuse

| Linked worktrees | Live reader objects | Frozen reader objects | Provider paths | Live + CI roots | Distinct output paths |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 4 | 4 | 4 | 4 | 18 |
| 16 | 32 | 29 | 20 | 32 | 126 |
| 100 | 200 | 40 | 20 | 200 | 400 |

The 100 different locks cover a ten-by-ten matrix of provider versions. Each has a distinct Git commit, tree, pnpm lock, live root and frozen root. The live closures used 120 paths and the frozen ones used 300. They shared exactly the 20 providers. The daemon confirmed 400 derivations and 400 distinct NAR hashes. These counts describe the dependency graph. We did not measure disk savings.

In a [fresh private store](../portable/test/live_rebuild.py), CI first needed 300 outputs and live added 100. After removing all live links and collecting, every CI application still worked. After releasing CI and collecting again, none of the 400 outputs remained. In reverse branch order, clean Git checkouts at different addresses needed 120 live outputs and 280 more for CI. All targets, derivations, paths, references and NAR hashes matched the first build exactly.

This was repeated at the **same absolute store location** within each trial. The private driver adapts store and builder paths and uses pinned host tools. Its path names differ from the daemon's. Across the two store locations, the checks compare plan hashes, sharing and Node behavior. No ordinary-store collection ran.

The [interruption tests](../portable/test/live_retention.py) stop real processes during owner creation, staging, before rename and after rename. They check contention, cleanup and retry. Releasing one divergent checkout collected seven exclusive outputs and kept nine usable for its neighbor. Releasing the neighbor collected those nine.

The [finite model](../portable/test/live_model.py) found a quiet recovery path from 5,184 states across 27,083 transitions. It caught three broken variants that ignored inode replacement, dropped the active hold or swapped peer owners. It models cooperative writers and treats final validation and rename as one step. A real editor can save in between. That test saw a changed selector and a retry error, then recovered. There is no transaction with external editors, power-loss guarantee, group-wide atomicity or hot reload of a running Node cache.

## What a refresh costs

The fastest path is an ordinary write in place. On the next module load, both live consumers saw the new bytes with **zero Clot or Nix invocations**. For an atomic save, refresh the named workspace if you already know which one changed.

| Requested operation | Retained, ms | Force Nix, ms |
| --- | ---: | ---: |
| Recheck 100 unchanged | 557.9 [551.4–617.9] | 1,230.2 [1,211.2–1,303.7] |
| Refresh one named checkout | 61.2 [58.6–68.5] | 286.7 [272.1–317.0] |
| Recheck 100 after one save | 576.1 [571.7–620.0] | 1,252.6 [1,237.7–1,330.6] |
| Refresh all 100 after 100 saves | 1,173.1 [1,163.2–1,326.9] | 1,830.7 [1,816.1–1,843.2] |

Values are medians [minimum–maximum] from [the reviewed release](live/confirmation.json), eight paired rounds for each operation. The [first run](live/trials.json) measured 57.3 [55.5–59.2] ms for the named checkout and 1,103.1 [1,091.9–1,132.1] ms for all 100 on the retained path. Both runs used the Mac daemon, Nix 2.36.0 and Node 26.15.1. One-minute system load went from 3.93 to 3.83 over the repeated trial on 18 logical cores. The first trial started at 1.05. No speed claim against pnpm follows from this test.

The [driver](../portable/test/live_bench.py) alternated route order, rotated operations and varied the targeted branch. Each atomic save used the same bytes at a new inode. The timed unit was one complete packaged CLI call including sandbox startup. Branch creation, editor writes, instrumentation and the two Node checks after each call were outside timing.

Each run had 64 CLI calls, 4,816 receipts, 1,632 selector replacements, zero errors and zero builds. Both routes produced identical targets and switched exactly the requested stale selectors. The retained route had an empty executable search path and no network or daemon access. Forced Nix performed additional work, including evaluating and verifying the closures.

The [separate trace](../portable/test/branch_profile.py) put one Blood compilation of 100 requests at 10.2 ms. The retained run made 400 input captures in 216 ms and 400 view inspections in 270 ms. Staging took 186 ms and retiring generations 147 ms. These nested measurements overlap. Median child CPU for a full retained refresh was 1,164 ms for 1,173 ms elapsed, consistent with serial filesystem and validation work. Forced verification added one build request, one path query and one store verification. The next performance experiment should target repeated filesystem walks and preserve the edit and ownership checks.

**Initial admission is separate.** On the first 100-worktree pass, the 16 earlier cases had already populated part of the store. Live and frozen admissions took 5.20 and 8.20 seconds once, with 84 and 190 reported builds respectively. On the reviewed release, new checkouts with no local receipts took 2.62 and 2.20 seconds once with all outputs present. Both runs started with a populated store. The private-store test measured reproducibility and counts.

## Reproduce the study

Run from Clot's checkout on Apple Silicon with Git, Nix, the pinned Blood toolchain and the existing `.clot/references` tools. Use the project-local pinned environment. The reference steps require macOS `sandbox-exec`. The results replay alone uses Python 3.10+ and the checked-in records.

```sh
./check --live-results
./check --live-results --html
./check --live-results --live --json
./check --live
./check --live-gc
./check --live-worktrees --size 2
./check --live-worktrees --size 16
./check --live-worktrees --size 100 --keep
./check --live-worktrees --size 100 --shared-lock
./check --live-bench --size 100 --rounds 8
./check --live-rebuild --size 100
```

Use `--size 2` and `--size 16` with `--shared-lock` for the smaller single-lock runs. At `590731d` these runs and the 100-worktree version used the same packaged implementation as `66bb95c`.

The HTML report at `.lab/portable/live-review.html` is self-contained. The `--live` option on the results command uses Nix to check the 400 retained outputs, their derivations, plan hashes, references and NARs. The separate `--live` gate runs the [workspace controls](live/controls.json). `--live-gc` and `--live-rebuild` collect only stores created and verified inside the experiment.

The 100-worktree command prints its retained directory when given `--keep`. It leaves the final edits in place. Use `./check --live-kept DIR work-001` to check that exact generated case or omit the case to recheck all 100. It expects the recorded Git commit, final source edits and a measured executable. The live proof must reflect those edits. The old CI proof must refuse them.

The first qualification used `e47f7ea`, the paired trials `69ec8c3`, and the first collection replay `41ce3ce`. Revision `66bb95c` repeated qualification, the paired trials and the 100-checkout rebuild with the reviewed host. The confirmation records store only changed run fields plus a digest of each complete report. [The results checker](../portable/test/live_results.py) reconstructs and checks those reports. Git trees, lock bytes, selected peer contexts, observed results and all daemon targets matched. The temporary stores used distinct absolute locations across separate runs.

## Scope

This tests literal sibling directories in one pnpm v9 workspace. There is a private `@zone/app`, one to eight scoped consumers, one unscoped reader with one peer and one local two-file provider archive per consumer. Each member has a manifest and a CommonJS `index.js`. The compiler accepts a bounded subset of versions, manifests and YAML. The study tested two consumers and adding a third. In-place member removal, globs, arbitrary package contents, lifecycle hooks, untrusted code and network acquisition are outside this profile.

The implementation uses pre-alpha Blood 0.0.23 with a Python host. The compiler requires the VM for generated tape tests. The peer-binding property passed 128 seeds there. A separate fixed wrong-provider test passed on the native engine. Existing npm and Bun controls do not establish live workspace support for those formats.

All projects in this study are synthetic. It exercises local Nix builds on macOS. It does not run a hosted CI service, cross-platform build or remote substitution. Next, test a pinned public TypeScript workspace with multiple source files against its native manager. Change a source file independently of a generated declaration or compiled output. This would show whether the current refresh contract holds across a real build.
