# Two npm locks across 100 different worktrees

On one Apple Silicon Mac, Clot verified and linked 100 different resolutions in **2.746 seconds** at the median. The local Nix store already held all the outputs. The median paired gain was **1.43× against 16 parallel clients** and 13.31× against serial installs. For the same inputs, every method returned the same derivation and store paths. Each worktree held a verified lease. Nix reported zero builds during timing.

Changing one transitive dependency in Orders left every path in Report intact, even when the two had previously selected the same version. The apps shared pinned archives and kept separate Node module identities. No additional lockfile was required.

[Inspect a branch or reproduce the measurements](branches/protocol.md). The [recorded cases](branches/100.json) include commit IDs, input digests, npm outcomes, and Nix outputs.

## Which dependency changed?

Orders starts with the [Restate TypeScript template's npm v3 lock](https://github.com/restatedev/lambda-typescript-template/blob/8db21cba0cb7c9276e3228ed13e244fa3ff40c30/package-lock.json). Report is synthetic. npm wrote a separate lock for its smaller toolset. On this Mac, Orders uses 12 registry packages and Report uses nine. Both select the native `@esbuild/darwin-arm64` and `fsevents` packages. Both use `tsx`, which depends on `get-tsconfig` at `^4.7.5`.

Each application has a small consumer with the same reader and a different peer provider. The root loads both consumers and a separate platform package. The [fixture](../portable/test/two_apps.py) uses six linked projects. The two registry owners are `typescript` for Orders and `report` for Report. The [Orders](../portable/test/orders.ts) and [Report](../portable/test/report.ts) examples run through esbuild 0.25.5 in a local Node check.

The [worktree generator](../portable/test/branches.py) created a synthetic Git repository. Each branch has its own commit based on `main`. The root lock never changes, so its digest alone cannot identify the installed tree. The original 4.10.0 and [ten more releases](../portable/test/ts_releases.json) give 120 non-base pairs. This test covers 100 of them. They vary one transitive package across two locks. npm preserved each proposed version during an offline lock-only install.

| Branch | Orders | Report | Paths changed vs main | Paths reused |
| --- | --- | --- | ---: | ---: |
| main | 4.10.0 | 4.10.0 | 0 | 32 |
| edit-001 | 4.7.5 | 4.10.0 | 5 | 27 |
| edit-002 | 4.10.0 | 4.7.5 | 5 | 27 |
| edit-003 | 4.7.5 | 4.7.5 | 9 | 23 |

`clot why get-tsconfig` traces both paths to the installed version, archive integrity, Nix path, and NAR hash. `clot diff main` compares two live, verified checkouts. For edit-001, only `get-tsconfig` changes archive. Its path changes, followed by `tsx`, Orders, the consumer, and the root. Twenty branches changed one lock and five paths. The other 80 changed both locks and nine paths. The two chains meet at the root.

The [npm comparison](../portable/test/branches.py) ran 606 offline `npm ci` commands with scripts disabled. That covered six projects in 101 cases. Python compared installed files with pinned tarballs and checked executable targets. [Node](../portable/test/two_apps.cjs) loaded the consumers in both orders. Orders returned `42`, Report returned `2 invoices`, and the readers saw providers 1.0.0 and 1.0.1. Node resolved the exact selected `get-tsconfig` from `tsx`. The check compared the package version and bytes without running `get-tsconfig` or `tsx`. No project or dependency lifecycle scripts ran.

## What Nix shared

| Qualification | Checkouts with main | Uses of store paths | Distinct paths | Distinct NAR hashes |
| --- | ---: | ---: | ---: | ---: |
| [2 edits](branches/2.json) | 3 | 96 | 42 | 37 |
| [16 edits](branches/16.json) | 17 | 544 | 88 | 83 |
| [100 edits](branches/100.json) | 101 | 3,232 | 212 | 207 |

Across all 101 checkouts, 23 outputs never moved. Each side had four varying outputs for each of eleven versions. Each checkout had its own root. That gives `23 + 2 × 4 × 11 + 101 = 212`. The 820 path changes relative to main required 180 additional runtime paths. Path counts say nothing about bytes saved on disk.

Five pairs of distinct paths had the same NAR hash, which describes a serialized filesystem object. The pairs were the native esbuild binary package, `fsevents`, `typescript`, `resolve-pkg-maps`, and `undici-types`. Pointing both apps at one esbuild directory collapsed CommonJS cache entries and failed the Node test. The [Nix recipe](../portable/tree.nix) gives each owner a stable package directory when two registry owners are present. It keeps earlier single-owner paths for one-owner graphs. Adding a second owner therefore changes paths on the original side once.

The [empty-store check](branches/builds.json) counted builds in two fresh disposable stores at the same absolute path. Both orders finished with the same recipes, runtime paths, references, NAR hashes, and Node results.

| Demand order | New derivations built |
| --- | --- |
| Main, then 2, 16, and 100 edited worktrees | 33, 10, 46, 124 |
| All 100 edits first, one checkout back to main, restore, then main itself | 212, 1, 0, 0 |

Each order built 212 runtime objects and one intermediate reader source. In the second order the checkout that switched to main changed five paths. Nix needed to build only the root. Each app's original dependencies already existed in another checkout.

The disposable stores use a different prefix from the daemon and a test builder with pinned host tools. The [test](../portable/test/branch_builds.py) maps references to the daemon graph. It compares plans, the content hashes of all 15 leaf paths, and Node outcomes. It compares exact paths only between like stores. The mirrors and toolchain were ready. This counts actual builds without making a cold latency claim.

## Which install command to run

| Situation in this test | What worked | Median |
| --- | --- | ---: |
| 100 new admissions on a populated daemon | One `clot install-many` | 2.746 s |
| Recreate 100 links to retained trees | 12 concurrent groups | 195 ms |
| Check 100 unchanged installs | 12 concurrent groups | 179 ms |
| Change one lock in every checkout to a retained resolution | 12 concurrent groups | 206 ms |
| Admit one new combination and recheck all 100 | One `clot install-many` | 964 ms |
| Check only the checkout known to have changed | One `clot install` | 412 ms |

Splitting the retained work across ordinary CLI calls beat individual parallel calls by 1.91× and a single batch by 2.80× for link creation. It spent more CPU than one batch. The caller chose the groups. Clot has no automatic scheduler.

At two worktrees, first admission took about the same time with one batch and parallel calls. At 16, parallel calls were faster in every round. The last two rows also cover different work. A caller that already knows which checkout is dirty can skip 99 checks.

The [full comparison](branches/measurements.md) includes the six paired trials, worker calibration, CPU costs, and profiles. It separates first admission from recreating a link, checking an unchanged checkout, and switching to a retained resolution.

## What can fail

- A deliberately faulty selector dropped a transitive package, a native package marked optional by npm and required by policy, or an entire local platform choice. The old host accepted each altered result. The [binding checks](../portable/inputs.py) now reject these incomplete inventories before admission. The ordinary selector passed the same inputs. The full benchmark ran again after this fix.
- The [interruption tests](../portable/test/group_retention.py) delayed each kind of Nix writer and killed the parent. A surviving registration process once broke a lease after retry. Writers now inherit the lock. The test refused a second writer and pruning until the child exited.
- Clot replaces each worktree link atomically. A stopped group can leave some checkouts installed. A retry finishes the rest. Missing leases, stale plans, unregistered anchors, and moved Git branch bindings fail checks. Collection in a disposable store left 42, 37, 32, then zero runtime paths as the last holders released them. The experiment ran no collection on the normal store.

The group tests refused nine planner faults, four Nix response faults, and a corrupt mirror before admission. Five deliberately wrong physical layouts failed verification. These are bounded tests of cooperating processes. They do not prove safety under power loss or a hostile process with the same user account. A retained install trusts a private state directory, the immutable local store, and Nix 2.36's indirect root convention.

## Where to stop

Keep the upstream locks, Blood's pure graph, the Python host, and standard Nix. This case needed no committed companion, background service, or persistent graph database.

This test covers Apple Silicon, two flat registry owners, and the tested local npm links. The [single-producer study](unified.md) covers a separate Linux run and the three small standalone lock readers. The new timings establish no result for Linux, public pnpm or Bun workspaces, arbitrary peer ranges, registry downloads, or remote substitution. Blood 0.0.23 remains pre-alpha. Reviewers used the same model family.

An edit to `app/orders.ts` changed the result from `42` to `48` in one checkout and left the other at `42`, without changing either dependency tree. The producer files inside those trees are frozen. Before adding more caching, test live local-library edits in two checkouts against native peer-specific copies and a frozen CI build. A cache hit cannot decide which of those behaviors the user expects.
