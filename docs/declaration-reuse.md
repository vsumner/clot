# Share a TypeScript compilation and still run each branch’s code

After one common install, Clot skipped **20 of 100 consumer compilations** in the mixed trial. Each worktree ran the right producer. When only the producer’s return annotation changed, Clot compiled all 100 consumers even though every JavaScript file was identical. Both trials matched fresh pnpm builds on Apple Silicon.

Keep the split experimental. It cut median install time by 10.7% for mixed edits and cost extra time when A’s return type changed on every branch. The [follow-up study](consumer-fanout.md) varies the number of consumers per producer and measures when reuse pays for the second Nix evaluation.

In the [public workspace](https://github.com/HaasStefan/my-pnpm-workspace/tree/ee8b2ed9e0a24ad0243947f42cefdd423743980c), package B imports package A. These two mixed edits change the greeting in A. The columns show the first seven characters of the Nix store hashes and the second line Node printed.

| Git branch | B compilation | A at runtime | Frozen tree | Node output |
| --- | --- | --- | --- | --- |
| `edit-003` | `ny8n6yw` | `gv1la6x` | `dp7r4v3` | `edit-003` |
| `edit-008` | `ny8n6yw` | `6b91adh` | `zp7g4vb` | `edit-008` |

Run `./check --ts-results --split --html` and open `.lab/portable/ts-split-review.html` to explore all 200 branches offline. Switch to **Type-only edits** to see the same runtime value with a different inferred type on every branch. Use `./check --ts-results --split --branch edit-003` for full paths.

## How the boundary works

1. [Blood 0.0.23](../portable/src/select/solution.blood) identifies frozen consumers that depend directly on leaf projects. The [host](../portable/typescript.py) independently derives the edges from the manifests. Deeper chains keep the original project builder. Live installs still link worktree sources.
2. [Nix](../portable/tree.nix) realizes the producers first. A temporary index holds the batch until publication finishes. The host reads verified declarations and passes explicit inputs to a second Nix evaluation. The existing pnpm lock and Nix store suffice. Import from derivation stays disabled.
3. B’s [compilation](../portable/zones/ts_split.py) uses the pinned tools and recipe, B’s files, the base configuration, and each declared provider’s manifest, configuration and full set of `.d.ts` paths and bytes. A’s implementation, maps and runtime path stay out. TypeScript uses source names to redirect project references, so the compiler sees empty files for those names. The builder rejects any `--listFiles` result that includes them.
4. The frozen builder checks the compilation’s input digests against the real providers, copies B’s output into the final tree and links the current A. A shared symlink to B’s output would let Node resolve from the wrong directory. The root holds the reusable compilation under `.clot-compile`. In a proof, `outputs["compile:package-b"]` names the compilation and `outputs["package-b"]` names the tree that runs it.
5. A forced Nix replay can read declarations from the active registered root for the exact admitted plan. The [installer](../portable/group_install.py) still checks the archive, expected target, derivations, contents and bindings. A missing or invalid receipt takes the two-step route. An ordinary retained install checks local admission without starting Nix.

## What matched

The [original experiment](typescript.md#two-separate-tests) describes the five mixed edits and the forwarding consumer used for type-only edits. Both use the exact upstream pnpm v9 lock. The reference runs offline pnpm 12.9.0 with scripts disabled, then invokes TypeScript 5.8.3 directly. The probes compare every generated file, TypeScript assignments and errors, and Node 26.15.1 behavior.

| Final trial | Files matched | Declarations | Active B compilations | Bound trees | Held paths |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Mixed](typescript/split/ts-100.json) | 1,680 | 420 | 81 | 100 | 264 |
| [Type only](typescript/split/types-100.json) | 1,600 | 400 | 100 | 100 | 302 |

All six trials at 2, 16 and 100 worktrees passed. The two large trials had 4,500 private writable files. In each, the first edit left the other 99 live builds and all 100 initial CI snapshots unchanged. One Node process per trial loaded every live and frozen consumer forwards and backwards. We checked the emitted declarations in fresh processes.

In the mixed group, B emitted unchanged bytes on 60 branches. Only 20 had identical compilation inputs. Those 20 share the original compilation, leaving 80 new compilations and 81 active ones. In the other group, swapping two equal-length declarations failed both the byte comparison and the independent TypeScript check. In a separate [source-map test](../portable/test/ts_checks.py), adding one blank line changed only A’s JavaScript and declaration maps. The runtime tree picked up the new maps and retained B’s compilation.

Compared with the original engine, the compiler, live backing and 181 active producer paths stayed identical. The new compilation and runtime recipes changed the frozen paths. Together the trials held 564 distinct paths, down from 583. The copies and input records increased total uncompressed Nix archive size from 28,287,488 to 28,615,152 bytes. These figures count each serialized output once. Physical disk use can differ.

## Time and actual builds

The [harness](../portable/test/ts_pairs.py) compares the original Clot at `3a17d54` with the split at `2cf6e74` on the same 18-core Apple Silicon Mac. pnpm supplied the correctness reference. All times below cover one `install-many` of 100 frozen projects including admission, verification and publication. The tables give medians and full ranges over five alternating pairs per workload. Git setup, edits and independent probes ran outside those timers.

### After one common install

Each arm used a fresh local store at the same pathname with four Nix jobs, one core per job and no substitutes. The [disposable harness](../portable/test/isolated.py) redirects the packaged CLIs to that store, disables the Nix sandbox there and uses the pinned host tools outside it. Both use the same verified compiler archive. Each installed the common snapshot first (four original builds, five split builds). The timed batch installed all 100 edits with `--nix`. Nix’s build messages matched the store database. All 20 edited batches succeeded.

| 100 edits | Original seconds | Split seconds | Original → split builds | Median paired change |
| --- | ---: | ---: | ---: | ---: |
| [Mixed](typescript/split/pairs-ts-100-5.json) | 17.42 (17.19–17.45) | 15.55 (15.43–15.68) | 280 → 261 | −1.77 s |
| [Type only](typescript/split/pairs-types-100-5.json) | 18.45 (17.76–20.06) | 19.75 (18.20–20.23) | 300 → 301 | +0.17 s |

The split won all five mixed pairs by 1.74–1.97 s. Its group median fell 10.7%. It lost four type-only pairs, with differences from −0.14 to +2.00 s. The last column takes the median of the five individual differences. The gap between group medians can be larger.

The mixed batch built 80 producers and 100 trees in both arms. The split saved 20 B compilations and added one temporary index. Type-only edits rebuilt every A and B, plus that one index in the split. The median initial install rose from 1.23 to 1.36 s for mixed edits and from 1.31 to 1.47 s for type-only edits.

In a separate instrumented 16-worktree run, the two Nix build calls took 2.52 of 2.92 s for the split. The split compiled B 13 times and the original compiled it 16 times. Nix realization dominated this sample.

### With the outputs already in the Mac daemon

For [mixed](typescript/split/replay-ts.json) and [type-only](typescript/split/replay-types.json) replays, fresh linked worktrees first acquired the expected targets. Both engines then replayed the same edits on the normal Nix 2.36.0 daemon. All 40 timed replays preserved their own exact targets with zero changed links, builds or errors.

| 100 unchanged projects | Original ms | Split ms |
| --- | ---: | ---: |
| Mixed, retained | 298 (295–305) | 299 (288–323) |
| Mixed, full Nix | 1,243 (1,206–1,257) | 1,289 (1,265–1,309) |
| Type only, retained | 287 (285–303) | 285 (283–291) |
| Type only, full Nix | 1,226 (1,224–1,239) | 1,278 (1,255–1,298) |

The split added 47–53 ms to median full verification time per 100 projects. Ordinary retained times overlap. An earlier split always evaluated the temporary index. Reading the exact active root eliminated that extra evaluation on unchanged plans. All six trials preserved the earlier split’s output paths.

The full pnpm qualifications also ran on this populated daemon. Their edited frozen batches took 3.44 s and 2.69 s with zero builds in runs lasting 84.23 s and 82.78 s respectively. These timings do not measure acquisition, a cold machine or pnpm performance.

## Reproduce

Use the [Apple Silicon setup](typescript.md#reproduce-on-apple-silicon) and run the six `--ts-worktrees` commands in that section on a clean revision. Keep the printed directories in place for live checks. To prepare the original CLI once, use the same pinned inputs and a detached checkout.

```sh
mkdir -p .lab/split
git worktree add --detach .lab/split/control 3a17d54723bec14b0519a7c6620ebcbebaf57827
nix build --offline --no-substitute --out-link .lab/split/original -f .lab/split/control/portable/tools.nix
```

```sh
./check --ts-results --split
./check --ts-results --fresh --live --kept "$mixed" --kept "$types"
./check --ts-native
./check --ts
./check --ts-gc
original=.lab/split/original/clot/bin/clot
./check --ts-pairs --baseline "$original" --size 100 --trials 5
./check --ts-pairs --baseline "$original" --size 100 --trials 5 --type-edits
./check --ts-pairs --baseline "$original" --size 16 --trials 1 --profile
./check --ts-replay
```

`--ts-results --split` checks the archived runs offline. Add `--live` on the original Mac to inspect store contents, derivation inputs and runtime links. `--fresh` reads the six latest local qualifications. The separate `--ts-replay` comparison requires both engines’ original 100-worktree outputs in the daemon. On another Mac, first run both 100-worktree trials in the original checkout with the same pins. Each comparison checks the reference CLI path and rejects a mismatched baseline.

## Where this can fail

- A nested declaration changed B’s inferred type without changing A’s entry declaration. A four-project extension recompiled only the affected consumer. A deeper chain used full project outputs. All matched pnpm. The [adapter limits](typescript.md#limits) still apply.
- A suppressed import of an undeclared input silently widened a type in an early experiment. Frozen capture conservatively refuses the literal markers `@ts-ignore`, `@ts-nocheck` and `@ts-expect-error` anywhere in source. This can reject harmless text.
- [Recovery tests](../portable/test/ts_retention.py) interrupted writers after acquiring providers and before publication, then collected only disposable stores. The previous tree stayed usable. An altered declaration packet and a racing implementation edit failed before publication. A shared compilation survived release of one checkout. The last release left zero held outputs. Process interruption does not simulate power loss.
- A second disposable store dropped the Nix derivations while retaining the outputs. Both runtimes still worked. Clot refused to certify them until `install-many --frozen --nix` restored the missing metadata. Both leases and all six outputs kept their inodes.
- Upstream B advertises a missing `index.js`. The probes confirm that failure and load its emitted `dist/index.js` explicitly. They load A by package name. The results cover this public fixture and controlled variants on macOS. Linux, arbitrary pnpm workspaces and lifecycle scripts remain untested.
