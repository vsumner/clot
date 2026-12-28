# One frozen dependency compiler

This page records the one-producer study at `7167524`. The [two-producer follow-up](branches.md) measures different dependency changes across 100 worktrees.

**Keep the native lockfiles.** Blood compiles their frozen edges into a graph of packages and producers. Nix builds and retains the outputs. A private receipt allows verified reuse. The app needs no additional Clot lock.

In this five-project app, five different edits left the app’s lock byte-for-byte identical. Changing a peer provider changed what one reader loaded. The other reader and an older checkout continued to load their original versions.

**Sixteen new linked worktrees took 499 ms** at the median, including admission. Grouping was 1.93× faster than individual retained installs and 10.00× faster than forcing Nix each time. One new checkout after admission improved 8.08×. First admission and empty-store builds showed no gain.

## Review on the Mac

```sh
./check --unified-results
./check --unified-results --html
./check --unified-results --live
```

The first command checks recorded evidence with Python 3.10+. The second writes `.lab/portable/unified-review.html` to explore both systems and all six cases. The last checks the current store without rebuilding. On the Mac it verified the plans, closure hashes and derivations for 38 roots and 152 distinct objects. All 24 timed provider versions preserved the same 18 unaffected paths.

[Run the CLI or repeat the trials](unified/protocol.md).

## What changes

The [pinned Restate template](https://github.com/restatedev/lambda-typescript-template/tree/8db21cba0cb7c9276e3228ed13e244fa3ff40c30) contributes its manifest and npm v3 lock with 36 non-root entries. A small wrapper uses its esbuild 0.25.5. Two siblings use identical reader bytes with different providers. A fourth selects a local archive by platform. The app imports all four through frozen npm file links.

| Change from the base | New Mac paths out of 22 | New Linux paths out of 21 | Node result |
| --- | ---: | ---: | --- |
| First provider | 4 | 4 | First reader returns 1.0.2. Second stays at 1.0.1. |
| Second provider | 4 | 4 | Second reader returns 1.0.3. First stays at 1.0.0. |
| Active native archive | 3 | 3 | Only the native producer changes to 1.0.1. |
| Restate wrapper source | 2 | 2 | The tag changes. The same esbuild transform runs. |
| Other platform's archive | 0 | 0 | The current platform keeps the same tree. |

The four changed paths are the provider, reader, producer and app. The readers share an unpacking step. A single module directory gave the wrong provider. Even identical packages without peers sometimes need separate directories because CommonJS caches modules by resolved filename.

For every case the tests run offline `npm ci` with scripts disabled in all five projects. They compare files before loading packages, both import orders and an esbuild TypeScript transform. In the smaller control, `npm ci` in the app alone succeeded with a missing or stale producer dependency.

| Target | Registry packages | Files | Node resolution checks | Executables | Selected native packages |
| --- | ---: | ---: | ---: | ---: | --- |
| Apple Silicon | 12 | 1,240 | 13 | 4 | `@esbuild/darwin-arm64`, `fsevents` |
| Linux x86-64 | 11 | 1,234 | 12 | 4 | `@esbuild/linux-x64` |

Within each target, direct Nix, prepared Nix and retained activation agreed on the derivation and output. The mixed roots start with `2qz76p57` on macOS and `z8q5wqsv` on Linux. Every registry package path, Nix archive hash and reference set matched [the previous standalone run](portable/proofs.json). The enclosing standalone root changed from `f3ca651` with the new plan and compiler. Both current standalone entry points agree.

## Where the work happens

1. [The Python host](../portable/inputs.py) captures bounded files and checks selected local archives. [Blood](../portable/src/select/zones.blood) checks the producer graph. Archive, instance, peer binding and layout stay distinct. The [existing three readers](../src/plan) feed this same product through a [typed adapter](../portable/src/select/isolated.blood).
2. [One Nix expression](../portable/tree.nix) verifies archives and builds the explicit graph in dependency order. Unchanged inputs retain identical paths. The build needs no import from derivation, second package store or graph database.
3. [The host](../portable/host.py) verifies the closure, producer bytes, executable links and package identities before recording admission for this engine and target. A hard link to a registered symlink leases the tree to each worktree. State lives in a separate private directory on the same volume.
4. Each install rereads inputs and recomputes the small Blood graph. Both targets recorded 21 observations, including six absences. A hit checks the admission, registration, stored plan and lease, then rechecks inputs before replacement. It trusts private local state and an immutable store. `--nix` forces full verification. `proof` rechecks the active tree.

A whitespace-only lock edit changed observations and preserved the mixed product. The standalone registry recipe uses exact lock bytes. The same edit changed its root but preserved the Nix archive hash. The [optional two-system record](unified/standalone.json) only documents that comparison. It grants no admission. A versioned composition file can assert edges already declared upstream.

The [combined CLI](unified/protocol.md) replaces the separate zone driver and Nix expression. The zone executable name is an alias. New checks and adapters grew the runtime by about 140 lines overall. The original CLI remains a control.

## What paid for itself on the Mac

We set two thresholds before timing. Retain the default on a fresh checkout if median reuse exceeds 2× and wins at least 80% of pairs. Keep batching if a full group beats individual retained installs by at least 1.25× and wins 10 of 12. Both require matching behavior, paths, expected work and zero errors.

### A single command

[12 alternating pairs](unified/paired.json) ran on Apple Silicon with Nix 2.36.0, Node 26.15.1 and npm 11.21.3. The daemon already had the base outputs. Each arm began without receipts. `--nix` always requests realization and verifies the closure. `--tracked` is the default. The timer includes launch, input checks and publication. Git setup, reference generation, later full proofs and Node probes are outside it.

| Operation | Explicit median ms | Tracked median ms | Median paired speedup | Paired range | Wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| First admission | 413.92 | 427.23 | 0.99× | 0.83–1.11× | 6/12 |
| Fresh worktree after admission | 334.16 | 43.02 | **8.08×** | 6.38–9.18× | 12/12 |
| Already active | 329.89 | 38.83 | 9.07× | 6.93–19.55× | 12/12 |
| Off-platform edit | 343.41 | 38.84 | 8.55× | 7.00–9.54× | 12/12 |
| Revert to retained tree | 326.57 | 40.05 | 8.46× | 6.26–10.20× | 12/12 |
| First admission plus fresh worktree | 747.96 | 466.59 | 1.65× | 1.38–1.89× | 12/12 |
| Seven operations including edits | 2,887.52 | 1,802.81 | 1.68× | 1.47–1.87× | 12/12 |
| Empty disposable store | 1,552.70 | 1,563.36 | 0.99× | 0.85–1.06× | 5/12 |

The 8.08× figure is the median of 12 ratios. The first and last six gave 8.23× and 8.08×. Fresh activation ranged from 306 to 454 ms explicit and 36 to 54 ms tracked. Median child CPU was 294 and 40 ms, excluding daemon work. All trials are included. One-minute load rose from 3.24 to 7.25 across 18 logical CPUs.

Each arm got a different new provider version per round. Both built four outputs, at 600 and 629 ms median. Swapping versions required verification and zero builds, at 422 and 419 ms. Each version matched its original target exactly. The seven-call total includes both edits in opposite order. Individual edit ratios would compare different versions.

All 192 commands succeeded. The 24 cold commands used fresh private databases at identical locations within each pair. Both built 23 derivations, including a temporary reader source, and retained the same 22 outputs. These paths differ from the daemon paths. Mirrors, OS caches and pinned tools were warm.

Three separate profiles put startup at 25.31 ms of a 37.04 ms retained command. Blood selection took 3.42 ms. The explicit route spent 154.56 ms in `nix build` and 131.87 ms verifying the closure. Registration added 82.85 ms on first admission. These include process overhead. A hit removes Nix calls. A cache for the Blood calculation would address little of the remaining time.

### Sixteen linked worktrees

Each of [12 balanced rounds](unified/worktrees.json) used four groups of fresh Git worktrees. Clot used existing Nix outputs. npm used a primed cache. Each Clot group paid for a full admission. The batch then shared one compilation across the other 15 checkouts. Each method ran three times in each position and each ordered neighboring pair occurred three times.

| Method | Calls per group | First, ms | Other 15, ms | All 16, ms | Full group range, ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sequential scripts-off npm ci | 80 | 1,022.6 | 15,737.5 | **16,816.3** | 15,111.8–25,467.6 |
| Full Nix verification each time | 16 | 415.0 | 4,581.2 | **4,993.7** | 4,877.8–7,281.1 |
| Individual retained installs | 16 | 413.3 | 592.0 | **992.6** | 933.3–1,317.6 |
| Admission and one group | 2 | 415.7 | 81.3 | **498.6** | 490.5–762.9 |

The median paired gain over individual tracked installs was **1.93×** (1.73–2.29×), with 12/12 wins. The first and last six gave 1.90× and 2.06×. Against full Nix the median was **10.003×** (8.05–14.16×), with halves of 9.94× and 10.03×. Six rounds reached 10×. Counting only the later 15 checkouts gives 55.66× versus full Nix and 7.15× versus individual reuse.

The workflow ratio versus npm was 32.72× (29.98–44.44×). npm ran five serial offline installs per worktree and made writable directories. Clot shared one read-only tree. This says little about a single npm install, a parallel orchestrator or a cold cache.

All 1,368 timed calls completed with zero errors and zero reported Nix builds. All 408 Clot receipts matched the same target. All 768 checkouts matched the Node reference with frozen inputs. Each Clot group checked that the anchor and 16 leases shared an inode. It verified full proofs in the first and last checkout. Setup and subsequent checks were untimed.

One-minute load ranged from 3.53 to 13.15 at round boundaries. Median child CPU per group was 22,552 ms for npm, 4,309 ms for full Nix, 850 ms for retained installs and 395 ms for the batch. These exclude daemon CPU. No outliers were dropped.

## How a failed install recovers

The [lease test](../portable/test/retention.py) killed a writer after staging a new link. Both checkouts could still use the old result. A new process retried the edit, retained one old checkout and moved it with Git. The new output already had a registered anchor when the writer stopped.

In a fresh store on each system, `nix-store --query --roots` checked individual paths against both trees. [macOS](unified/roots-aarch64-darwin.json) had 18 paths held by both roots and [Linux](unified/roots-x86_64-linux.json) had 17. Each tree had four exclusive paths. Releasing the edited checkout left its four paths unrooted while the original remained usable. Releasing the last removed every remaining named hold.

| Checkpoint in the private Mac store | Live | Just reclaimed |
| --- | ---: | ---: |
| After killing the writer | 26 | 0 |
| After retry and moving the old worktree | 26 | 0 |
| After releasing the edited checkout | 22 | 4 |
| After releasing the last checkout | 0 | 22 |

The Mac [reclamation trial](unified/collection.json) ran real collection. A separate run discarded derivations. Node still ran. `proof` refused to attest to missing metadata. A forced install restored proof without replacing the lease. Linux denied the collector’s Unix socket even before Clot loaded. It established which outputs were rooted, without proving physical reclamation.

Both [Darwin](https://github.com/NixOS/nix/blob/2.36.0/src/libstore/darwin/local-gc.cc) and [Linux](https://github.com/NixOS/nix/blob/2.36.0/src/libstore/local-gc.cc) reported an open file as a runtime root. The checks inspect [Nix’s own root listing](https://nix.dev/manual/nix/2.36/command-ref/nix-store/query.html). An unexpected named root or collectible leased path fails the test.

Only [new disposable stores](../portable/test/isolated.py) were collected. The harness verifies the store URI, marker, paths and database before collection. It uses the pinned tools from outside that store, changes the builder's store-parent check to the scratch path and disables the inner build sandbox. These runs establish behavior for those test stores. The normal daemon ran the interruption and move checks without collection. [Indirect roots](https://nix.dev/manual/nix/2.36/package-management/garbage-collector-roots.html) depend on stable anchor paths. Checking the indirect registration currently depends on Nix 2.36's naming convention.

A batch preflights every project, then checks again before each atomic link replacement. It can leave a valid prefix. Retry finishes the remainder. The [process test](../portable/test/workspace_batch.py) interrupted a batch, introduced a previously absent file, raced another writer and removed a lease during a full proof. The old proof path reported success after that unlink. The repaired check returned exit 2 with no output and a retry restored the same target.

The [Blood model](../src/cli/worktree_tests.blood) explored 22 states, 62 transitions and eight partial states using two cooperative checkouts. It checked recovery from every state. Disabling the last input check admitted a stale edit. Skipping the final lease check accepted a missing link. These are model counterexamples with an atomic last check and transition. Filesystem tests exercise specific interleavings. Neither establishes safety under power loss, a hostile same-user process or arbitrary directory replacement between system calls.

## Scope and next decision

- A graph may have up to 32 reachable projects and one public registry producer. The public npm reader accepts up to 128 instances in a flat tree. Local packages use bounded direct archives, simple selectors and at most one unconditional direct peer per reader. The linked importer uses a restricted CommonJS layout. The three standalone importers only support their tested grammar. Larger public pnpm or Bun workspaces, private registries, arbitrary scripts and hostile archives have no qualification here.
- The host still parses part of npm's local declarations. Blood 0.0.23 rejects direct filesystem access from the planner but accepts some host callbacks. The [boundary test](../portable/test/boundary.py) checks the allowed package edges and interfaces and includes both failures. A deliberately broken merge property failed, shrank and replayed. Both the compiler and the ownership checker are pre-alpha. Separate reviews with the same model family supplied counterexamples. No independent compiler audit or cross-family review ran.
- Every system rejected 16 bad installs while retaining the previous checkout. A second registry owner and extra producer files fail closed. The local receipt assumes private state and an immutable store. It cannot establish authorization for private data or replace a fresh content check.
- Keep upstream resolution and the Nix graph. This fixture justifies a local verified receipt and a shared process for repeated identical inputs. Before expanding compatibility, try two public producers with overlapping transitive packages and independent peer contexts. Compare the real Node module identities and Nix paths after one edit. Reject shared output directories whenever the native oracle observes distinct state.
