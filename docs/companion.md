# One verified dependency tree across 100 Git worktrees

**Keep `clot.lock` as a companion to the upstream lock.** The upstream file determines dependencies and peer bindings. The companion takes 393–395 bytes and pins the source files and exact Nix result. A private local record lets a second worktree reuse that result.

On one Apple Silicon Mac with warm synthetic packages, installing 100 linked Git worktrees took **1.876 seconds** including the initial lock and registration. Separate pinned Clot installs took **44.769 seconds**. Across six orderings, the median paired speedup was **21.69×**. All 134 distinct store outputs matched the original paths, NAR hashes and derivations across the three lock formats.

The benefit starts with reuse. The first 128-package checkout cost 241 ms with setup, against 222 ms for a single locked install. Cold builds and a changed dependency still required real Nix work. The changed-leaf test was slower at the median in this run. Bun won eight of twelve native comparisons on the small project.

Run `./check --worktrees` to see the 100 worktrees, `./check --results` to check the archived trials, or `./check --paths` to verify the actual store objects. The main run used `1262b99`. The commands and raw evidence are [below](#reproduce-locally).

## The 100-worktree test

The synthetic pnpm v9 project has 123 direct imports, 128 instances and 249 package-to-package links. All three routes started with the outputs present in the ordinary Nix 2.36.0 daemon store. Six groups per route covered every ordering. Each group used 100 new linked Git worktrees.

| Installation method | Median seconds | Min–max | Median paired speedup over pinned |
| --- | ---: | ---: | ---: |
| 100 separate `install --expect-root` commands | 44.769 | 39.130–58.274 | 1× |
| 100 separate retained `install --locked` commands | 2.238 | 1.925–2.625 | 19.83× |
| One `install-many` command with a retained root | 1.404 | 0.988–1.843 | 31.01× |
| Same batch plus its measured `clot lock` | 1.876 | 1.396–2.406 | 21.69× |

Speedups use the median of ratios within rounds. Dividing the two column medians gives a different statistic. Giving pinned installs a known generation and charging the batch its setup yielded **19.46–35.41×**. Most savings come from retention. Batching alone gave 1.49× against separate retained installs, winning all six groups. In an earlier eight-checkout pilot the batch lost to those singles (238 vs 150 ms).

[All 18 groups](release/cohort.csv) passed. [The harness](../tests/cohort.py) checked all 1,800 physical targets, frozen bytes, lease identities and Node loads, plus the full proof on the first and last checkout of every group. Each retained group used one registered symlink inode with 101 links. An additional 100-worktree control put failing `nix` and `nix-store` commands first on PATH and recorded zero attempts during installation. The timer covers command launch through publication and exit. Git setup, later proofs, Node loads and cleanup are outside it. A partial batch leaves earlier successes live.

## Same command, same generation

The first [normal-daemon comparison](daemon.csv) ran `7e98b8f` in 120 fresh worktrees. Avoiding a separate registration with `--expect-root` helped in 60/60 pairs. Ordinary → pinned medians were 273.3 → 182.5 ms at 17 packages and 280.4 → 181.0 ms at 128. This made it worth testing whether a live registration could remove the remaining Nix call.

The [four-way comparison](release/checkout.csv) used a single packaged CLI. Ordinary and pinned use a reviewed plan file. Locked and retained both read `clot.lock`, reconstruct the plan and rehash every referenced archive twice. Only the retained route sets `CLOT_ROOTS`. This directory holds the local record and the registered symlink, called the anchor. Each worktree hardlinks that symlink to keep the tree live. We call that link its lease. All four receive identical project files. A separate control removes the saved plan before forcing reuse.

| Format | Instances | Locked ms | Retained ms | Paired speedup, median (min–max) | At least 10× |
| --- | ---: | ---: | ---: | ---: | ---: |
| npm v3 | 17 | 181.00 | 9.54 | 19.89× (9.37–21.34) | 9/10 |
| pnpm v9 | 17 | 176.39 | 8.40 | 20.92× (18.32–22.18) | 10/10 |
| Bun text | 17 | 172.34 | 8.55 | 20.29× (17.93–21.52) | 10/10 |
| npm v3 | 128 | 212.36 | 12.57 | 16.99× (14.13–37.30) | 10/10 |
| pnpm v9 | 128 | 215.66 | 14.80 | 14.90× (8.74–19.50) | 8/10 |
| Bun text | 128 | 570.29 | 25.52 | 25.17× (9.76–56.84) | 9/10 |

Retained won **60/60** pairs and reached 10× in **56/60**. The paired median was 19.16× against locked, 19.07× against pinned and 29.16× against ordinary. Each of 240 fresh and 240 repeat installs had zero reported builds and matched the reference receipt and native manager’s Node behavior. Repeat publication left the live symlink inode unchanged. The median repeat speedup against locked was 17.11×. All 60 repeat pairs reached 10×.

| Median ms, 30 observations per size | 17 | 128 |
| --- | ---: | ---: |
| Ordinary fresh | 266.69 | 357.57 |
| Pinned fresh | 168.88 | 208.91 |
| Locked fresh | 175.46 | 221.92 |
| Retained fresh | 8.53 | 14.95 |
| Initial `clot lock` and registration | 168.90 | 226.58 |
| Setup plus first retained install | 177.60 | 240.92 |
| Repeat locked | 171.30 | 217.39 |
| Repeat retained | 9.63 | 13.84 |
| Independent `clot proof` after retained | 245.64 | 283.44 |

The first install pays for registration unless another checkout has already done so. Twice the measured per-checkout savings covered that setup in 56/60 pairs. That estimate assumes two identical future installs. The 100-worktree test measures the whole group directly.

[The harness](../tests/checkout.py) rotated order and reversed it on alternate rounds. Each head-to-head ran in both orders five times per case. Retained-earlier vs retained-later medians were 20.89× vs 19.66× at 17 and 15.84× vs 16.54× at 128. Restricting to the first eight rounds gave 20.29× and 16.99×. Position and predecessor effects remain possible. The four-way timer includes a common `/usr/bin/time -lp` wrapper. Its RSS measure excludes the resident daemon. The raw CSV’s `eval_ms` column times a separate file-based derivation check. No evaluation occurs on a qualified retained hit.

### Verification across releases

Each row is a separate complete run with matching source locks and the same daemon version. `87b8740` preceded the copied-lease fix. System load varied, and one pinned group took 91 seconds in the second run. On 18 logical CPUs, the one-minute load at the start and end of the final four-way run was 22.2 and 25.3. It was 25.3 at both boundaries of the final group run. The paired numbers compare methods **within** each run. Do not attribute differences across runs to a single change.

| Local commit | Change | Locked / retained | At least 10× | 100 pinned / group with setup |
| --- | --- | ---: | ---: | ---: |
| [`87b8740`](checkout.csv) | First grouped implementation | 18.42× | 59/60 | [20.65×](cohort.csv) |
| [`583cdca`](verified/checkout.csv) | Verified lease identity | 18.23× | 59/60 | [22.79×](verified/cohort.csv) |
| [`1262b99`](release/checkout.csv) | Bounded reads and cleanup | 19.16× | 56/60 | [21.69×](release/cohort.csv) |

[`./check --paths`](../tests/live_paths.py) separately queries the six recorded roots against the normal daemon, compares all live paths, NAR hashes and derivation output mappings, then runs [`nix store verify`](https://nix.dev/manual/nix/2.36/command-ref/new-cli/nix3-store-verify.html) on those 134 named outputs with default content and trust checks. It fails if the measured paths or recipes are missing. This command passed locally. It never builds, repairs or collects outputs. The [archived observations](release/closures.json) bind each measured CLI and its checkout CSV to six SHA-256 digests. Each covers a full comparison of root, recipe and NAR mappings and the proof digest, encoded as sorted compact JSON. `./check --results` validates these measurements even after collection. This checks consistency, without certifying authorship.

[The inventory](daemon.json) contains 134 distinct output paths. The 17-package set is contained in the 128-package set. Each size has three format-specific tree roots. All three runs matched the baseline’s entire mapping of path to NAR hash and derivation, plus the proof digest. The reference flake and prepared installer agreed on the root and its derivation. [Cross-revision evaluation](release/companion-identities.csv) matched eight additional fixture trees, twelve package outputs, the validator and `importNpmLock`. The CLI package itself changes.

An ordinary source project also held the output live during these trials. Retention across collection is tested separately, only in disposable stores.

## How long until the same imports work?

[Seven warm comparisons](release/native-protocol.md) used the same upstream lock for the native manager and both Clot routes. A fixture-only server populated the manager caches before closing. Clot had one locally admitted tree per case. Each run received a new linked Git worktree with a manifest, the manager’s lock, and `clot.lock`. No plan file or `node_modules` was present. All three commands ran with network access denied. Scripts were disabled.

| Manager | Instances | Manager ms | Retained ms | Activate ms | Manager / retained, median (min–max) | Retained faster |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| npm ci | 17 | 314.59 | 26.52 | 30.45 | 11.23× (7.83–15.77) | 12/12 |
| pnpm | 17 | 109.57 | 30.08 | 32.89 | 3.64× (2.74–4.87) | 12/12 |
| Bun | 17 | 29.06 | 30.46 | 27.60 | 0.97× (0.77–1.33) | 4/12 |
| npm ci | 128 | 439.36 | 36.52 | 30.83 | 11.79× (8.18–18.02) | 12/12 |
| pnpm | 128 | 148.53 | 36.76 | 26.09 | 4.30× (2.53–4.86) | 12/12 |
| Bun | 128 | 45.55 | 37.76 | 29.82 | 1.23× (0.97–1.94) | 10/12 |
| pnpm | 6, peers | 102.99 | 26.31 | 26.24 | 4.01× (2.92–5.02) | 12/12 |

All [252 timed commands](release/native.csv) passed. Each case had 12 rounds with each ordering twice. Method times are medians. The ratio is paired within each round. An empty `/usr/bin/true` command under the common time wrapper took 6.08 ms at the median, or 14.16 ms with the sandbox. We kept that overhead in the timings. The one-minute load at the start and end was 25.0 and 32.1. Initial Clot admission cost 314.41–1341.83 ms on the warm store, outside the timers.

[Node](../tests/imports.cjs) followed each declared import from its actual parent. It observed the same reachable instances, edge targets and hashes of every package manifest and entry file. An extra byte in a control left all returned values equal and changed one observed payload. Identical pnpm adapter bytes resolved against two different leaf versions. The [recorded graphs](release/native.json) keep distinct instances even when content matches. The inputs were byte-identical after every timed invocation.

[The harness](../tests/native.py) gave the native tools the same caches they populated, on the same filesystem as the checkouts. Counts of entry files observed sharing a cache inode were npm ci (`.npm`) 0, pnpm (`data/pnpm/store/v11`) 0, Bun (`bun`) 0. Paths are relative to each temporary home. [Bun](https://bun.com/docs/pm/global-cache) and [pnpm](https://pnpm.io/settings/node-modules#packageimportmethod) document copy-on-write cloning on macOS. Distinct inodes alone cannot measure disk usage.

This answers a narrow question about a new checkout after preparation. The native manager creates its own installation. Clot attaches an immutable shared tree. `activate` takes its bytes from that tree and skips mirror verification. These times exclude acquisition, lock generation, initial builds, Git setup and subsequent receipt and Node checks. They say nothing about lifecycle scripts, writes into packages or arbitrary dependency resolution.

## Does Clot need a replacement lock?

[Eight isolated comparisons](standalone.csv) used npm, pnpm, Bun and a distinct pnpm peer context, each with and without an extra newline. All had the same package paths, package recipes and Node behavior within the corresponding case.

| Candidate | Bytes on these fixtures | Exact original tree and recipe | Cost |
| --- | ---: | ---: | --- |
| Plan as a standalone lock | 1,949–3,004 | 0/8 | Loses source identity and independent upstream validation |
| Graph plus original lock bytes | 3,234–4,791 | 8/8 | Embeds the entire upstream lock and still needs the adapter |
| `clot.lock` beside the original lock | 393–395 extra | 8/8 | Requires the upstream file |

The [graph-only test linker](../tests/standalone.nix) reproduced the original NAR hashes even though every tree path changed. It also accepted a deliberate swap of two pnpm peer bindings. Node loaded the wrong leaf. The source-carrying replay rejected the same fault in the Blood build verifier. The graph alone could not establish that it still represented the selected upstream resolution. A future native resolver would need its own source of authority and validation rules.

The [395-byte pnpm companion](verified/clot.lock) stores a schema version, system, adapter, SHA-256 of each of the manifest, upstream lock and policy, and the expected generation basename. Exact bytes matter, including whitespace. A one-byte change requires an explicit `clot lock`. No install writes the upstream lock or silently refreshes the companion.

### Can one file do the same job without duplicating the graph?

Yes for replay, with an unpacking step. In a [separate test](../tests/packet.py) we combined the exact companion header and the raw upstream bytes. The file takes **1,407–1,862 bytes**, exactly the size of the two separate files together. It carries no plan. This is a test transport only. The CLI still requires both named files.

We removed the original project, collected the disposable store and checked that the entire installed closure and its root derivation were gone. The source directory contained just `package.json` and the packed `clot.lock`. A test helper split that file into the two original files in a new project. A one-byte edit failed in every case. With the original bytes, `clot install --locked` rebuilt all eight exact roots, package paths and recipes from the existing mirror. NAR hashes, full proofs and Node results matched. The pinned tools, policy and synthetic archive mirror stayed available. Each within-run comparison uses the same isolated store prefix.

| Frozen command with warm local cache | Both files | Only the packed lock |
| --- | ---: | --- |
| npm 11.21.3 ci | 2/2 | 0/2, required a native lock |
| pnpm 12.9.0 install | 4/4 | 0/4, reported `ERR_PNPM_NO_LOCKFILE` |
| Bun 1.4.5 install | 2/2 | 2/2, also succeeded with no lock |

**A successful exit alone would have missed the Bun result.** We changed the manifest pin for `clot-b` from 1.0.0 to 1.1.0 and kept the old lock. With `bun.lock` present, both Bun’s frozen command and Clot refused. With only the old packed file, a malformed packet, or no lock at all, Bun returned success and Node loaded 1.1.0 in all three cases. No `bun.lock` appeared. These observations apply to the pinned version, exact synthetic pins, primed caches and disabled network and scripts.

The [before and after records](packets.json) include the native exit codes and Bun controls. `./check --formats` repeats the live test. A single packet may be useful for transport. Keeping the upstream filename in a working tree preserves native checks at the same total byte count.

## When Nix actually rebuilds

The [paired disposable-store run](release/cycle.csv) rebuilt the 17-instance npm fixture ten times per route. It used the same packaged test binary and host build tools in both arms, with a prepared plan or companion. Each pair reversed the order of the previous pair. The script collected only its own validated temporary store and checked that each previous package output was gone. Compiler inputs and tools were still warm.

| Scenario | Standard ms, median (min–max) | Retained ms, median (min–max) | Builds per run | Nix calls per run |
| --- | ---: | ---: | ---: | ---: |
| Cold packages | 1799.1 (1478.0–2624.6) | 1651.3 (1431.5–2310.4) | 18 | 2 → 1 |
| Unchanged | 52.9 (46.0–82.4) | 11.8 (9.0–26.3) | 0 | 1 → 0 |
| Changed leaf | 875.7 (814.3–1535.6) | 941.5 (767.6–1205.4) | 9 | 2 → 1 |
| New worktree | 91.9 (84.7–160.7) | 10.7 (8.3–39.2) | 0 | 2 → 0 |
| One new newline | 255.2 (226.7–386.1) | 219.9 (193.7–358.7) | 1 | 2 → 1 |

The 100 timed installs had 560 reported builds and 120 Nix client invocations. One changed leaf kept nine of the 17 package paths. One newline changed the root but kept every package path and the tree NAR hash. All paired recipes, installed receipts, resolved entries and Node results agreed. The separate [lock creation pass](release/mint.csv) paid for its own builds before those outputs were collected. These times cannot be compared directly with the normal-daemon wall times. One-minute system load fell from 25.3 to 11.8. The changed-leaf median rose from 876 to 942 ms even with one fewer Nix call. The ranges overlap.

## Activation after the mirror is gone

`clot activate ADAPTER PROJECT POLICY` needs the same release’s successful local realization, the upstream lock, `clot.lock`, the manifest, policy and `CLOT_ROOTS`. A prior `clot lock` can establish that record without publishing the source project. Activation recomputes the plan, requires the exact registered output, attaches its own lease, then checks the inputs again and verifies the actual lease before publication. It neither accepts a mirror nor invokes Nix. On a miss it stops. Recover with `clot install … --locked` and the verified mirror.

Both locked install routes rejected a damaged archive. Activation deliberately accepts **no archive input**. This is a different operation, appropriate only when the retained, previously verified tree is the desired source. The disposable test moved the original mirror away before activation and collection for all three formats.

| Referenced archive bytes | Locked ms | Retained ms | Activate ms | Paired locked / retained |
| ---: | ---: | ---: | ---: | ---: |
| 16,782 | 295.1 (191.2–508.4) | 17.8 (10.8–25.6) | 15.4 (12.2–25.6) | 17.29× |
| 3,177,349 | 278.8 (182.8–625.3) | 20.8 (15.4–37.9) | 17.6 (11.0–87.7) | 13.82× |
| 12,659,047 | 311.0 (220.9–794.1) | 23.2 (17.1–50.9) | 16.4 (11.6–27.0) | 14.07× |

Values are medians (min–max) in milliseconds for a fresh worktree. Moving from the smallest to the largest mirror changed the paired medians by +9.29 ms for locked, +6.47 ms for retained and +0.56 ms for activation. Those deltas compare matching rounds.

The [archive-size experiment](../tests/volume.py) varied gzip compression on 0, 3 or 12 entry packages. Each of those 12 packages always contains the same 1 MiB of unused zero bytes. The same 17 decompressed tar digests, entry points, dependency links and package NAR hashes were required across all sizes. Changing compressed bytes changes the upstream integrity, the affected output paths and the root. Within each size all three routes must match the complete proof, root and native-manager loads.

[All 162 fresh-worktree installs](release/volume.csv) used the same packaged binary and a warm daemon store. Each size and method order occurs three times. Each method occupies each position twice at every group position. [Per-size inventories](release/volume.json) record actual referenced bytes, the setup cost, output identities, NAR hashes and recipes. The measured size effect includes changed integrity strings and recipes. No timed command fetched packages. In the combined build the largest case exceeded 10× in 15 of 18 pairs with a median of 14.07×. The one-minute system load went from 32.1 to 22.2. This test spreads most bytes over 12 archives. A single large archive has no equivalent parallelism.

### Can both archive checks run faster?

The largest mirror reached a paired 10× in 5 of 18 [original trials](verified/volume.csv) with a median of 8.72×. We [set the decision criteria](verified/archive-protocol.md) at `cf42db4` before the next test. The serial baseline was `583cdca`. The bounded reader was preserved separately at `1c7e5ab`. Both arms read every archive twice. The candidate hashes the remaining archives with at most four workers once it has actually read 256 KiB and has at least two files left. [Darwin dispatch](https://developer.apple.com/documentation/dispatch/dispatch_apply_f) waits for the workers. Each worker writes its own result slots. The calling thread emits hashes and errors in input order.

| Mirror bytes | Serial retained ms | Parallel retained ms | Paired reduction | Faster | Paired parallel locked / retained |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 16,782 | 16.60 (9.24–33.85) | 14.96 (9.35–31.15) | +4.2% | 14/24 | 17.11× |
| 3,177,349 | 19.87 (13.45–37.99) | 16.99 (12.08–87.39) | +11.6% | 22/24 | 14.50× |
| 12,659,047 | 34.14 (23.92–43.50) | 21.62 (14.62–46.88) | +39.0% | 23/24 | 13.87× |

Values are medians (min–max) of fresh installs. Reduction is the median percentage of serial retained time saved within each block. On the largest mirror, aggregate child CPU changed by -0.04%. Median CPU times were 28.97 and 28.31 ms. Median peak RSS was 3.19 and 3.17 MiB. These figures exclude the resident Nix daemon. The tiny mirror stayed below the dispatch threshold, so the small difference there is consistent with noise. The Mac’s one-minute load was 28.7 at the start and 15.2 at the end.

All [288 fresh worktrees](verified/digest-pair.csv) passed in the first complete run. Each size saw all four treatments in 24 blocks, balanced for order and preceding method. On the largest mirror, serial-to-parallel retained ratios were 1.65× when the parallel command ran first and 1.59× when it ran second. The parallel locked command took 312.89 ms and its retained comparison reached 10× in 24/24 trials. Each ratio in the last column uses the **same** package on both sides.

The [two packages](verified/digest-hosts.json) contained identical Blood executable bytes and different host binaries. Each had separate admissions. The fixture required equal lock bytes, plans, receipts, closures and Node results. Corrupting the last large archive while preserving size and timestamp failed both before Nix and between a successful Nix call and publication. The old checkout remained usable. Independent byte-level tests exercised 0–128 archives, 21 error cases per reader and the new limit rejection.

**The bounded reader passed the predeclared criteria and the isolated gate. The CLI now uses it for large mirrors.** The main tables use the combined release with this reader and the later cleanup fix.

To replay the host experiment in a clean local worktree, run the following from the checkout with the same cached inputs.

```sh
export PATH="$PWD/.clot/references/bin:$PATH"
out=$(mktemp -d "$PWD/.clot/archive.XXXXXXXX")
head=1c7e5ab
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false build --offline --no-write-lock-file \
  --out-link "$out/serial" "git+file://$PWD?rev=$(git rev-parse 583cdca)#clot"
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false build --offline --no-write-lock-file \
  --out-link "$out/candidate" "git+file://$PWD?rev=$(git rev-parse "$head")#clot"
python3 -B tests/host.py --serial "$out/serial/bin/clot"
python3 -B tests/host.py "$out/candidate/bin/clot"
python3 -B -u tests/digest_pair.py --serial "$out/serial/bin/clot" \
  --candidate "$out/candidate/bin/clot" > "$out/digest-pair.csv"
```

## Why symlink text alone failed

In a paused writer we replaced a worktree lease with a new symlink containing exactly the same target. The original `87b8740` code published it, leaving a worktree that could lose its protection from collection. `85fa26d` carries the registered anchor through the linear states. Immediately before publication, Blood checks the Nix registration, link count and device/file identity. Both locked install and activation now refuse the copy while keeping the previous live generation intact, even with another legitimate lease keeping the link count above one. [Removing just the identity comparison](../tests/lease_control.py) made the deliberately weakened copy publish the wrong lease again. An uncooperative writer can still race after the last observation.

### Recovering unused roots

Killing two writers before either had saved its private admission left two real Nix registrations. A successful retry created a third for the same generation. The old cleanup removed zero unused roots while the replacement was leased.

A [regression test](../tests/retention.py) kills the first writer after registration, then delays the next Nix invocation until its writer has died. Under the owner lock, `prune` can now release a duplicate with exactly one link if the replacement record names a registered anchor for the same key and output. A malformed record preserves the anchors. A single prune removed both orphans. The surviving checkout loaded after isolated collection and the next prune removed nothing. In the variant with no lease, one prune removed all three. Normal-store collection was never used.

## What a local admission means

1. `clot lock` runs the frozen importer. It captures the exact files and checks the archive SHA-512 values using macOS CommonCrypto. On a miss it streams the captured bytes and plan to a named Nix target with [`--arg-from-stdin`](https://nix.dev/manual/nix/2.36/command-ref/new-cli/nix3-build.html#opt-arg-from-stdin). The explicit target matters because default installable lookup consumed stdin twice in the probe. [`builtins.path`](https://nix.dev/manual/nix/2.36/language/builtins.html#builtins-path) reimports each [text object](https://nix.dev/manual/nix/2.36/language/builtins.html#builtins-toFile) under its original name and regular file mode. The Nix builder independently checks the frozen plan. Import from derivation stays disabled.
2. A private record binds the packaged release path, adapter and three SHA-256 digests to a Nix realization. This can happen during `lock` before any worktree publishes. A portable companion by itself cannot admit a tree. The private directory must already be trusted, stationary, owned by the current user, absolute, physical, mode 0700 and separate from projects and mirror. A release change requires a new admission.
3. The Mac helper checks **one** indirect registration, anchor and output following [Nix 2.36 source](https://github.com/NixOS/nix/blob/2.36.0/src/libstore/indirect-root-store.cc#L20-L44) and [collector behavior](https://github.com/NixOS/nix/blob/2.36.0/src/libstore/gc.cc#L232-L285). SHA-1 here only locates Nix’s auto entry. Clot never writes the GC registry directly. It hardlinks the registered symlink itself with `linkat` on the same volume. An owner lock excludes pruning while attaching. A project writer lock protects the atomic `node_modules` switch.
4. `clot prune` releases verified unused anchors only when the anchor has one link left. Old generations remain retained while worktree leases exist. Removing a disposable worktree releases its leases. The normal daemon store was never collected. Without sharing, the indirect Nix root points to the original absolute worktree location. A shared lease survived a same-volume move in testing. Reinstall after copying or moving, and keep the anchor directory fixed.

The implementation assumes cooperating writers and an immutable, correctly managed Nix store. A hit rechecks frozen inputs, recorded plan and manifest, and retention. Use `clot proof` for a separate full check of the physical closure. A [real upstream incident](https://github.com/pnpm/pnpm/pull/16663) motivated removing a child link and redirecting it to the wrong version after admission in an isolated store. Both Node and proof caught both faults. [npm’s hidden lockfile notes](https://docs.npmjs.com/cli/v11/configuring-npm/package-lock-json/#hidden-lockfiles) explain why checking directory times alone would miss deep edits. [Bun’s automatic migration](https://bun.com/docs/pm/lockfile#automatic-lockfile-migration) motivated requiring the exact selected file.

[Blood’s bounded model](../src/cli/retention_tests.blood) explores 22 states and 72 edges under atomic-link and cooperating-writer assumptions. It catches a pruning race and premature publication. [Process tests](../tests/retention.py) exercised two first writers, interruption after attachment, pruning exclusion, restart, movement, collection and final release. The model and tests do not establish power-loss durability, hostile-user resistance, behavior on other filesystems or support for other Nix implementations.

Blood 0.0.23 rejects the tested linear misuse cases, including skipping retention and publishing twice. It still accepts a caller-supplied filesystem effect. The [interface gate](../tests/boundary.py) caught that case and an effectful callback. Keep the gate enabled. The [isolated gate](../check) also forced 17 outputs to rebuild and match, ran both generated tests at 128 seeds, and exercised fake helper credentials only on loopback. These controls do not qualify arbitrary packages, live credentials or production use.

## Reproduce locally

The runs used an Apple M5 Pro, macOS 27.3.1, Blood 0.0.23, Nix 2.36.0, Node 26.15.1, npm 11.21.3, pnpm 12.9.0, Bun 1.4.5 and Python 3.14.11. The fixture generator serves only synthetic packages on loopback with lifecycle scripts disabled. Frozen reference installs run without network access. The narrow native comparison covers only fresh checkouts with warm caches, frozen synthetic inputs and no lifecycle scripts.

Start in the checkout with the pinned tools available, as in the [README](../README.md). The first command only checks the archived results. Add `--json` to inspect all the summaries. The remaining commands in this block use disposable local stores. Only the guarded disposable-store tests collect outputs. The lease control compiles a deliberately weakened copy under a temporary directory.

```sh
export PATH="$PWD/.clot/references/bin:$PATH"
./check --results
./check --demo
./check --formats
./check --isolated
python3 -B -u tests/standalone.py
python3 -B -u tests/lease_control.py
python3 -B -u tests/paired.py --companions --rounds 10
```

The following commands use the ordinary local daemon. They leave realized build outputs in its store. The path check requires the measured roots to still be present. The live demonstration prepares its own synthetic project, uses only a manifest and both locks in each checkout, and times a single guarded batch. Each benchmark creates a temporary project under this checkout. Run the timing commands serially. The sample builds the exact measured package. To repeat the original harness too, use its matching local revision.

```sh
./check --paths
./check --worktrees
out=$(mktemp -d "$PWD/.clot/review.XXXXXXXX")
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false \
  build --offline --no-write-lock-file --out-link "$out/package" "git+file://$PWD?rev=$(git rev-parse 1262b99)#clot"
bin="$out/package/bin/clot"
python3 -B tests/identities.py --csv "$bin" 7e98b8f 1262b99 > "$out/identities.csv"
python3 -B -u tests/native.py --binary "$bin" --rounds 12 \
  --inventory "$out/native.json" > "$out/native.csv"
python3 -B -u tests/checkout.py --binary "$bin" --rounds 10 \
  --inventory "$out/checkout.json" > "$out/checkout.csv"
python3 -B -u tests/cohort.py --binary "$bin" --size 100 --rounds 6 > "$out/cohort.csv"
python3 -B -u tests/volume.py --binary "$bin" --rounds 18 \
  --inventory "$out/volume.json" > "$out/volume.csv"
```

The next useful measurement is a larger public dependency graph with realistic archive sizes, a second machine and the same independent Node and Nix checks. The current bound is 128 instances. A larger trial needs a tested limit increase.
