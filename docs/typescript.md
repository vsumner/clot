# One JavaScript output can hide 100 different declarations

This is the original whole-project comparison. The [follow-up](declaration-reuse.md) uses separate compilation and runtime paths and reruns both workloads. Use `./check --ts-results --split` for those results.

We made package B forward the return value of package A in a real pnpm workspace. Across 100 linked Git worktrees on Apple Silicon, changing only A’s type annotation gave B **100 different return types with byte-identical JavaScript**. Clot’s live builds and frozen Nix builds matched a fresh, scripts-off pnpm build on every branch. Swapping two equal-length declarations caused both Clot and the independent TypeScript consumer to reject the result.

The [upstream project](https://github.com/HaasStefan/my-pnpm-workspace/tree/ee8b2ed9e0a24ad0243947f42cefdd423743980c) has two packages, four TypeScript sources, project references and a pnpm v9 lock. All six scale trials used its exact manifests, lock and compiler configuration. Only TypeScript sources changed. No project or dependency lifecycle scripts ran.

## Review locally

```sh
./check --ts-results
./check --ts-results --branch edit-004
./check --ts-results --html
```

Use Python 3.10 or newer. The first command checks the six recorded trials without contacting the Nix daemon. Open `.lab/portable/ts-review.html` to inspect the inferred types, emitted files and store paths for any branch. The viewer uses embedded evidence and works offline. The archives contain public identities and local timings. The archive check compares the expected outputs, Git evidence and timings. It rejects a consumer path copied from the other study. It cannot establish that an arbitrary edited report is genuine. To check the actual builds on the original Mac, use the active store and retained worktrees as described below.

## Two separate tests

The first test started from the unmodified upstream Git commit. It emitted four JavaScript files, four declarations and eight maps. The independent pnpm reference and both Clot builds gave the same sorted file inventory, with SHA-256 `96682cee5284f31627fadf77f47bd04cfa44482714c4bd1340c2c071907712fe`. That digest covers a canonical JSON map from relative path to file SHA-256.

The mixed trial applied 20 edits of each kind. Every branch kept the original lock.

| Change | What the consumer saw | What stayed put |
| --- | --- | --- |
| A returns a new literal | The new value and literal type | All eight B output files |
| B changes its log | A different message | A’s frozen Nix path |
| A changes its greeting | A different message | Both packages’ declarations |
| A exports a new type from a second file | A branch-specific type | All JavaScript bytes |
| A adds a nested module and B changes its log | Five source files and five declarations | Compiler and live backing paths |

Upstream B calls `foo()` and discards the result. Its `bar()` always returns `void`. A successful run of that example alone cannot test propagation into B’s own declaration.

The second trial introduced one shared setup commit, `87036055f2cd57b13aae5ef102806cb55f02bc5b`, on top of upstream. A returns the string `"shared"` and B returns `foo()`. Each branch then changed **only A’s return annotation**. B’s source stayed fixed. For example, these are the generated declarations from `edit-001`.

```ts
export declare const foo: () => "shared" | "edit-001";
export declare function bar(): "shared" | "edit-001";
```

All 100 branches returned the same runtime value. Their JavaScript files matched byte for byte. A’s JavaScript map captured its edited type annotation. A fresh TypeScript program in B read the generated declarations, assigned the two return types in both directions and checked a deliberately invalid assignment for diagnostic TS2322. Exchanging just B’s declaration with its neighbor’s file broke those assignments. The live-to-CI byte comparison named the stale file. Restoring it brought both checkouts back to agreement.

### The reverse case

A smaller `./check --ts` test keeps the forwarding consumer and both log messages fixed. It changes A’s returned string from `"shared"` to `"edited"`. Only A’s `hello-world.js` and `hello-world.js.map` change among the 16 generated files. The map embeds the edited source because the project enables `inlineSources`. B still needs to link to the new A, even though B’s own eight files and the entire public type surface are identical.

Replacing just A’s JavaScript with the old bytes restores the old return value. The source map still describes the new code. The strict declaration test still passes. The runtime value disagrees with the fresh pnpm build, and Clot identifies the stale JavaScript file. A third edit returns `"narrow"` with a literal type. Both the return value and B’s generated declaration follow A, while B’s JavaScript stays fixed.

### Results

Every count below is from one independently run group. Files include JavaScript, declarations and both map formats, counted once per branch. Paths include the live backing, compiler, package outputs and final frozen trees retained by the group after releasing the initial snapshot.

| Trial | Git worktrees | Files matched across all three builds | Private source, output and build-info files | Nix paths | Distinct B return declarations |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Mixed](typescript/ts-2.json) | 2 | 32 | 44 | 8 | 1 |
| [Mixed](typescript/ts-16.json) | 16 | 268 | 367 | 48 | 1 |
| [Mixed](typescript/ts-100.json) | 100 | 1,680 | 2,300 | 283 | 1 |
| [Type only](typescript/types-2.json) | 2 | 32 | 44 | 8 | 2 |
| [Type only](typescript/types-16.json) | 16 | 256 | 352 | 50 | 16 |
| [Type only](typescript/types-100.json) | 100 | 1,600 | 2,200 | 302 | 100 |

The two 100-worktree groups matched 3,280 generated files in total, including 420 declarations in the mixed group and 400 in the type-only group. They share exactly two Nix paths, the live backing and the compiler. Together they held **583 distinct outputs**. A fresh verification checked their derivations, recursive store contents, references and plans. A separate pass rechecked all 200 Git heads, their managed links and all 400 live and frozen leases. Across both groups we found 4,500 distinct writable files, with no shared inode among sources, outputs or build metadata. Each worktree has two active leases. No ordinary-store garbage collection ran. The separate collection tests use disposable stores.

In each group the first edit left 99 siblings and all 100 initial CI snapshots unchanged. The harness checked the writable files for shared inodes. It also loaded the 100 live and 100 frozen consumers together in one Node ESM cache and revisited them in reverse order. Those 400 visits used one process per group. The declaration probes ran separately in fresh processes.

### Where reuse is safe to investigate

`./check --ts-results --live` groups the observed B outputs by the pinned compiler, platform, project inputs other than A’s source, and either A’s emitted JavaScript or its declarations. It reads verified Nix trees. The grouping has no authority to publish packages.

| Input from A | Mixed trial | Type-only trial |
| --- | --- | --- |
| JavaScript | 81 groups, one B inventory per group | One group hid **100** B inventories |
| Declarations | 81 groups, one B inventory per group | 100 groups, one B inventory per group |

The original Nix recipe depended on the complete imported package. In the mixed trial B’s path changed in all 100 branches, even though its eight emitted files stayed byte-identical in 60. Its runtime link still had to identify the right version of A.

With 81 distinct sets of compile inputs, grouping by declarations could eliminate 19 of 100 B compilations within the mixed batch. The original builder did no such grouping. The [follow-up](declaration-reuse.md) measured 20 avoided compilations when the starting compilation was already available.

## What the original commands proved

- Blood 0.0.23 validates the frozen pnpm importers, exact TypeScript pin, sibling edges and project inventory. The host checks file identity, configuration and project references. Each source is observed in both modes. Only frozen output identity includes its bytes.
- `clot install PROJECT --live` publishes checkout-specific links to the workspace packages and the Nix-owned compiler. Run TypeScript explicitly to regenerate live files. A live install does no project compilation.
- `clot install PROJECT --frozen` builds each member with pinned Node and TypeScript in Nix. It supplies only the member’s selected files, base configuration, tool and declared project outputs. Compilation must exit successfully. The root is published through `.clot-ci` after verification. A failed replacement keeps the previous root usable.
- `clot proof PROJECT --live` checks the backing and bindings. Add `--compare-ci` to require a current frozen lease and exact agreement for every generated file. It catches missing, stale and extra files. The command proves present bytes. The test harness separately checks the exit status of every compiler invocation.
- The machine-local `.tsbuildinfo` caches participate in incremental development only. The frozen builder ignores existing generated files. The test showed that `tsc --build --force` can leave four obsolete outputs after a source is removed. A clean rebuild restored parity.
- Each package’s frozen output preserves the base configuration, root compiler and declared sibling locations. A relative import initially produced matching bytes but failed to resolve in Node. The regression test loads the sibling by its package name and by a relative path.
- Under the disposable-store test, killing a writer before the atomic replacement left the old tree usable. The held output counts through collection were 5, 7, 5, 7, 5 and 0. The interrupted and restarted replacement used the same store path. Removing one checkout released only its two unique outputs. The test exercises a process kill at a known boundary and makes no power-loss guarantee.

## Timings on the Mac

The trials used Nix 2.36.0 with the normal local daemon, Node 26.15.1, pnpm 12.9.0 and TypeScript 5.8.3 on an 18-core Apple Silicon Mac. The mixed driver was at `1d04542` and the type-only driver at `3e101ea`. Both used `/nix/store/wqx1v6xhgy5wlr4vk1wfh0g736cm0bg7-clot-portable/bin/clot` and the same TypeScript path as the earlier public npm test.

Each row measures a single `install-many` invocation over 100 already admitted worktrees. Five alternating trials per route checked all targets, store paths and closure digests. All 40 commands succeeded, covering 4,000 checkout results with zero changed links or builds. The retained route ran with no programs on PATH and networking denied. The explicit `--nix` route repeated Nix evaluation and full admission against existing outputs. The routes do different verification work.

| 100-worktree replay | Local admission median (range), ms | Explicit Nix median (range), ms |
| --- | ---: | ---: |
| Mixed live | 502 (497–517) | 855 (848–861) |
| Mixed frozen | 291 (289–291) | 1,257 (1,240–1,305) |
| Type-only live | 499 (491–505) | 847 (824–851) |
| Type-only frozen | 294 (285–297) | 1,241 (1,233–1,253) |

The complete 100-worktree qualifications took 130.1 s and 137.6 s, respectively, including the reference controls and repeated checks. The largest single measured phase was the first edited frozen batch, at 55.4 s and 60.4 s. Nix logged 235 and 252 builds. Earlier 2- and 16-branch trials had already populated part of the store. These are single, partially warm runs. The pnpm reference compiled a whole solution in a fresh directory while Clot also built, verified and retained immutable Nix outputs. The study establishes behavior and gives no manager speed ranking.

### A clean checkout with a populated Nix store

We repeated all six runs in a local clone at `e476b6d`. It started with the pinned public Git objects, the TypeScript archive, a link to the reference tools and access to the same Mac daemon. The clone created its own worktrees, pnpm store, live outputs, admission records and roots. The earlier trial reports supplied expectations for the harness only.

All six runs matched their original Git commits, file inventories, type and runtime observations, Nix derivations, closure digests and paths. No Nix build was needed. The same public compiler still ran in the new live and reference directories.

| 100-worktree trial | Edited frozen batch on first run | Same batch in new clone | Whole qualification in new clone |
| --- | ---: | ---: | ---: |
| Mixed | 55.44 s, 235 builds | 2.41 s, 0 builds | 78.31 s |
| Type only | 60.42 s, 252 builds | 2.34 s, 0 builds | 82.46 s |

These single observations measure the effect of having the exact Nix objects available in the same store. The comparison leaves empty-store acquisition, remote cache performance and general pnpm speed unmeasured.

## Reproduce on Apple Silicon

Start from a checkout with Git, Nix and macOS `sandbox-exec`. The first two commands acquire pinned public tools, the public Git commit and the compiler archive. Skip `./check` when the original reference tools are already installed in this checkout.

```sh
./check
./check --ts-fetch
./check --ts-native
./check --ts
./check --ts-gc

./check --ts-worktrees --size 2
./check --ts-worktrees --size 16
./check --ts-worktrees --size 100 --keep
./check --ts-worktrees --type-edits --size 2
./check --ts-worktrees --type-edits --size 16
./check --ts-worktrees --type-edits --size 100 --keep
./check --ts-results --fresh
```

Run these one at a time from a clean Clot checkout. Each `--keep` prints a separate directory and preserves its review tools, linked worktrees and roots. Other runs use temporary directories. The harness verifies the 15 upstream files and the 130-member compiler archive. A temporary loopback registry primes an isolated pnpm store from those verified bytes. The per-branch references run with networking denied, using `pnpm install --offline --frozen-lockfile --ignore-scripts --ignore-pnpmfile` and `node node_modules/typescript/bin/tsc --build --force`. Native resolution is never rewritten.

Set `mixed` and `types` to the respective absolute paths from the two `--keep` runs. The following commands check both groups and inspect one type-only branch. Use `--fresh` to select the latest six local split trials, `--split` for their archive or neither for the original archive.

```sh
./check --ts-results --fresh --live --kept "$mixed" --kept "$types"
work="$types"
export CLOT_ROOTS="$work/roots"
clot="$work/review-tools/clot/bin/clot"
"$clot" plan "$work/edit-001" --live
"$clot" proof "$work/edit-001" --live --compare-ci
"$clot" proof "$work/edit-001" --frozen
```

For first admission in a separate disposable copy of the qualified fixture, use `--mirror "$PWD/.lab/portable/fixture/mirror"` after the install mode. The retained fast path no longer needs the mirror. Keep directories in place while they hold indirect roots. A moved live checkout needs explicit relinking.

## Limits

This profile covers one public workspace and controlled edits. It supports a bounded pnpm v9 layout, ESM, sibling `workspace:*` links, the inspected compiler configuration and TypeScript 5.8.3. It accepts up to eight members, 32 supported sources per member and 512 KiB of member inputs in total. It has no custom resolver, committed Clot lock, daemon or extra artifact store. Blood is pre-alpha. The host, Nix and trusted pinned tools handle filesystem effects and integrity checks.

Upstream package B declares `index.js`, which does not exist. The tests confirm that failure and load its emitted `dist/index.js` directly. They check A through the real package import. No upstream manifest was repaired. Linux, arbitrary workspaces, private registries, lifecycle scripts and general pnpm compatibility remain outside this qualification.
