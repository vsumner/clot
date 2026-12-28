# Incremental frozen installs

**Keep the verified refresh.** On the 17-package project a repeat install took 47.6 ms, down from 85.8 ms. Most of the saving came from combining the Nix build and root registration in one command. A separate evaluation took 39.0 ms, down from 39.8 ms. At 128 direct pins, looking up verified archives cut evaluation time from 56.7 to 48.5 ms. Automatic refresh showed no reliable time saving for fresh installs, edits or new worktrees. For a new worktree with a known generation, use `--expect-root` to require that result and register it in a single Nix call.

The main measurements used `f16a15c` on a single Apple M5 Pro running macOS 27.3.1 with Nix 2.36.0, Blood 0.0.23, Node 26.15.1, npm 11.21.3, pnpm 12.9.0, Bun 1.4.5 and Python 3.14.11. The 517 installation and evaluation observations and 180 optional content-addressing observations used disposable stores with host build tools. These timings are separate from the [earlier Nixpkgs measurements](evaluation.md) at `452bcc6`.

## A repeat install still checks the inputs

[Blood](../src/cli/install.blood) locks the project, reads the frozen files and recomputes the saved plan. When the prior manifest and plan match, the CLI can propose the old path. A versioned pair of xxHash64 values can decline the proposal when lock or policy bytes differ. This hint grants no authority. The exact-path check also runs if the hint is absent. A false hit costs a second Nix evaluation.

[Nix](../nix/project.nix) evaluates the same graph against the current mirror, policy, lock, manifest, plan and verifier. It selects the remembered out-link only if the calculated output path matches. An empty result leaves that link untouched. On a failed automatic proposal, the installer uses a new temporary hold and registers the new permanent root separately. An explicit expectation fails closed on a mismatch, with no fallback. Both routes recheck the frozen files and retained target before publication. A warm hit re-registers the root and preserves the live symlink inode.

For either an automatic refresh or an explicit `--expect-root`, [the archive reader](../nix/archive.nix) computes a flat SHA-256 over the mirror file. This lets [stock Nix](https://github.com/NixOS/nix/blob/2.36.0/src/libexpr/primops.cc#L2708-L2738) look up the corresponding valid store object before importing. The lock’s SHA-512 still has to match the stored bytes. Changing one byte while restoring the original size and modification time failed that check and left the old tree loadable. Without an expected generation, new installs and known edits keep ordinary imports to avoid an extra read on misses.

## What changed on disk

The three upstream managers generated their own locks from the same [layered fixture](../tests/layers.py). Each had 12 direct imports, 17 instances, 27 internal links and two leaf versions. All six base and edited frozen installs loaded the expected values using the native tools with networking denied and scripts disabled. [Six saved digests](../fixtures/layers.json) check the corresponding Blood plans.

Changing only the archive for `clot-leaf@2.0.0` changed that leaf, its parent and six entries that depend on the parent. Exactly **nine package paths survived**. npm built eight packages and one tree. pnpm and Bun then built only their tree each. Warm installs and the linked worktrees built nothing. A whitespace-only lock edit built one new tree with identical serialized contents.

| Full npm-lock install, ms | Separate registration | Verified refresh | Faster pairs | New outputs per run |
| --- | ---: | ---: | ---: | ---: |
| Fresh | 1482.6 (1466.1–1780.0) | 1489.8 (1474.5–1532.8) | 5/10 | 18 |
| Unchanged | 85.8 (84.3–91.2) | 47.6 (46.0–49.7) | 10/10 | 0 |
| One changed archive | 812.0 (801.9–831.3) | 815.4 (802.4–830.9) | 5/10 | 9 |
| New linked worktree | 86.2 (84.7–89.2) | 86.5 (84.4–97.8) | 4/10 | 0 |
| Whitespace only | 227.4 (220.1–233.0) | 228.7 (223.5–238.2) | 5/10 | 1 |

[The 100 trials](layers.csv) alternated release order for ten pairs. The [control](../tests/paired.py) disables the automatic proposal in a test copy of the CLI. Both use the same prepared builder, validator and inputs. Fresh means collected synthetic outputs with tools and archives ready. OS caches stayed warm. The timer includes startup, plan comparison and publication. Acquisition, plan emission, Git setup, Node loads, full receipt checks and separate evaluation are outside it.

All 100 installs matched the expected inputs, recipes, paths, execution results and receipts for their scenario. They triggered 560 builds and 190 timed Nix calls with zero errors. Warm `drvPath` evaluation measured 39.8 (39.0–42.7) and 39.0 (38.0–41.4) ms. Median warm client peak RSS was 30.34 and 30.36 MiB. Independent commands cannot be summed to reconstruct install time.

## Reuse in a new worktree

When a second project needs a known generation, pass `--expect-root` with the `root` from a saved `clot proof`. The name is also available in the first install’s printed link. Clot still recomputes the frozen plan and verifies the mirror through Nix. It refuses a mismatched output. It can rebuild a collected generation at the required path. See [the runnable example](../README.md#install-and-inspect).

[The worktree test](../tests/worktrees.py) alternated which command ran first over ten pairs for each size and adapter. Each run started with a fresh linked Git worktree. Setup, additional evaluation, proof and Node checks were outside the install timer. All [120 commands](worktrees.csv) agreed on their six expected receipts, Node results and Nix derivations. All built zero outputs. The ordinary path issued two Nix commands per install. The pinned path issued one and finished first in all 60 pairs. There were 180 timed Nix calls and no errors.

| Workload, ms | Ordinary install | With expected root | Ordinary evaluation | Pinned evaluation |
| --- | ---: | ---: | ---: | ---: |
| 17 shared instances | 86.3 (83.8–94.1) | 47.1 (45.2–50.9) | 39.8 (38.8–44.7) | 39.1 (38.1–42.1) |
| 128 shared instances | 105.2 (101.9–120.2) | 58.3 (56.3–65.6) | 57.5 (55.9–60.4) | 49.0 (47.4–52.2) |

The table pools 30 observations per cell across npm, pnpm and Bun locks. The generation’s source matters. Reading the managed symlink separately cost 2.7 and 2.8 ms at the two sizes. A fresh proof cost 128.9 and 161.9 ms. In all 60 pairs, adding the measured link read kept the total lower. Generating a new proof just for this install cost more than the saving every time. A link supplies a candidate name only. It cannot authorize a mismatched output.

## What an input change costs at the limit

[The larger fixture](../tests/manifest.py) gave npm, pnpm and Bun 123 direct imports, 128 instances and 249 internal links. Each manager generated its own frozen lock. For each format we also ran the native manager offline with a new description, then with extra whitespace in the lock. Both preserved the inputs and loaded the same 123 entry points. Three more [plan digests](../fixtures/layers.json) pin this case.

[The 81 timed Clot installs](manifest.csv) rotated all nine combinations. Each number is the median and range in ms across nine runs. The mirror and built packages were ready. Every install had its plan, Nix derivation, Node loads, proof and diff checked separately.

| Lock | Unchanged | Changed description | Extra lock whitespace |
| --- | ---: | ---: | ---: |
| npm | 59.1 (57.0–63.0) | 263.2 (259.1–272.3) | 264.1 (257.4–273.9) |
| pnpm | 57.7 (57.1–61.7) | 262.8 (259.7–275.8) | 263.7 (259.1–271.3) |
| Bun | 58.5 (57.0–59.7) | 263.1 (261.5–268.9) | 263.0 (256.9–268.9) |

All 128 package paths matched across formats. Neither edit changed the graph, package paths or bindings. Both rebuilt a single tree. Only the manifest edit changed the tree’s NAR hash, because the root contains the manifest and canonical plan. All 54 edits received distinct new root paths. There were 135 timed Nix calls and no errors. A deliberately stale dependency pin failed on each adapter before Nix ran. The previous generation still loaded.

## How much evaluation remains

[The archive experiment](../tests/lookup.py) holds the Blood executable and single-process registration constant. Only the flat archive lookup changes. Each cell gives the median and range in ms over 12 alternating pairs per workload. The 16-package case contains about 1 MiB of synthetic data per archive.

| Operation | Ordinary import | Lookup | Faster pairs |
| --- | ---: | ---: | ---: |
| 4 warm, evaluation | 38.3 (37.9–39.6) | 38.0 (37.6–39.9) | 10/12 |
| 4 warm, install | 44.3 (43.9–47.1) | 45.1 (43.9–47.2) | 5/12 |
| 16 large, evaluation after collection | 79.3 (77.8–83.3) | 84.0 (83.6–88.5) | 0/12 |
| 16 large, warm install | 63.9 (63.3–80.7) | 62.1 (61.5–64.3) | 11/12 |
| 128 warm, evaluation | 56.7 (55.0–59.0) | 48.5 (47.2–74.7) | 11/12 |
| 128 warm, install | 64.6 (62.0–66.6) | 55.1 (54.4–56.4) | 12/12 |

[All 216 commands](lookup.csv) passed. Every cold evaluation in this comparison started with the installed closure retained and all tarballs absent in the disposable store. Nineteen setups needed a second collection before the timer started. That condition costs an extra read on large files. At 128 packages the evaluation median fell 14.4%, with one 74.7 ms outlier. The four-package install showed no consistent improvement.

In a separate 12-run rotation, a fresh `nix eval --raw --expr '"measured"'` cost 36.7 (35.9–38.4) ms. Building an existing four-package path directly cost 36.4 (35.3–38.6) ms. Native Blood graph assembly measured 0.51 µs for four direct pins, 136 µs at 128 and 150 µs for a 128-node chain. The [native microbenchmark](../tests/graph_cost.blood) used ten optimized samples per shape with prebuilt input records. It excludes parsing and serialization. Startup and store work dominate here. Keep the graph bound and avoid a new index, service or cache until a larger workload warrants it.

## Which paths match

[Calculated identities](identities.csv) cover eight fixture trees and twelve unique packages. The [identity check](../tests/identities.py) loads pinned public inputs under a separate physical Nix database with the usual logical `/nix/store` prefix. It evaluates without building packages. Results matched earlier realized roots at `452bcc6` and `4aabe33` and the previously built Nixpkgs `importNpmLock` reference.

- All twelve package paths and their derivations match across seven revisions.
- Root refresh preserved all eight roots and derivations from `2fdc024` to `4aabe33`. The archive lookup preserved all eight again from `b612f7e` to `e0119aa`. The receipt option at `1facfbb` and repair at `f16a15c` preserved the same eight pairs. Both ordinary and lookup branches agree with the public flake library.
- Separating the verifier from the CLI changed the tree recipe. Strengthening regular dependency validation changed it again. Both changes intentionally produced eight new root identities. Archive and package reuse survived. Packaging changes also change the CLI itself.

The earlier [standard-store trials](engine.csv) include the discarded first attempt, a three-way comparison and the final proposal for that series. In ten warm pairs the full command fell from 272.9 (261.0–277.7) to 166.6 (161.4–175.4) ms for four packages and 272.5 (265.0–276.6) to 198.0 (191.0–203.5) ms for 128. The first attempt made whitespace-only changes slower by retrying. In 12 balanced rounds with identical inputs, the hint brought that case from 410.0 to 254.6 ms, close to the original 255.5 ms.

In separate four-package workflow trials the unchanged medians were Clot 185.9 ms, npm ci 169.5 ms, pnpm 20.5 ms and Bun 9.2 ms. Native managers used their own populated caches. They perform different work. Direct Clot and Nixpkgs `importNpmLock` warm builds were 639.9 and 634.2 ms in the earlier comparison. See [the original reference study](experiment.md#what-to-reuse) for the scope of `fetchPnpmDeps` and bun2nix. Neither was benchmarked here.

## What the checks establish

**Publication.** Borrowing from Bloodshot's [consuming guard](https://github.com/anomalyco/bloodshot/blob/315e473b39a70b3fcb76b9de99bc66f5edcbb30b/src/host/encode/encoder.blood), each successful transition consumes the preceding Blood value. A failed transition consumes the permit on its error path. The compiler rejects skipped retention, skipped staging, publishing twice and dropping a live permit.

[The bounded model](../src/cli/publication_tests.blood) exhausts 195 states and 654 edges for two cooperating writers, one candidate and at most one late Nix child. It catches six deliberate faults involving retention, exclusion, trusting a moved link, trusting an expected name without registration, keeping a broken live link and sharing a temporary hold. From every unpublished state the model can restart and publish in seven uncontested steps after a pending child completes. It assumes successful primitive operations and atomic rename. It cannot establish power-loss durability, progress under continued contention or safety against unrelated writers.

[Real process tests](../tests/store.py) used SIGKILL, competing installers, delayed Nix completion, two linked Git worktrees and actual collection in a disposable store. Both projects loaded the old tree after interruption and collection. Releasing the last old root collected two unshared outputs and preserved all three shared packages. A late child left a private hold until the next install.

A moved project without reinstallation lost retention. Offline reinstall recovered the identical root. A generation supplied by name stayed live after the original worktree released its root. Killing a pinned install after Nix registration left both trees loadable. Once all its roots were released, Nix rebuilt a collected generation at the required path. This follows the path semantics of [Nix indirect roots](https://nix.dev/manual/nix/2.34/command-ref/nix-store/realise.html#opt-add-root). [Casita's retention model](https://casita.rs/concepts/roots-and-retention/) guided these checks. Nix alone passed them, so no second store was introduced or benchmarked.

**A failed repair used to expose modules.** At `1facfbb`, an existing `node_modules` symlink with no backing root became live during registration. With Nix paused there, Node loaded the packages. An edit to the lock then made the parent exit 2 while the repaired tree remained visible. The installer now detaches a recognized broken pointer under the writer lock before Nix runs. Ordinary and pinned installs both stayed invisible through rejection, for a missing root link and for a previously collected output. This covers broken pointers at recovery. Reinstall a moved worktree before collection.

**Planning and effects.** The [compiler gate](../tests/boundary.py) checks five dependency edges, the one data-only planner operation and both record shapes. Blood 0.0.23 refused direct filesystem provision under `caps: []`. It accepted both a caller-supplied filesystem effect and a callback that read a file while producing identical output. The local source and interface checks rejected both. These checks guard the present package boundary. They cannot prove the compiler sound.

The [isolated builder](../tests/isolated.py) compiles separate plan-only and full workspaces from a single snapshot. An edit between the old builds produced different answers for a 65,536-byte manifest. [The regression test](../tests/staging.py) preserves file size and timestamp and demands that the changed checkout cannot select the candidate. This follows Bloodshot's [build guard](https://github.com/anomalyco/bloodshot/blob/315e473b39a70b3fcb76b9de99bc66f5edcbb30b/scripts/lib/build.sh), [dependency checks](https://github.com/anomalyco/bloodshot/blob/315e473b39a70b3fcb76b9de99bc66f5edcbb30b/scripts/lib/checks.sh) and [full-output checks](https://github.com/anomalyco/bloodshot/blob/315e473b39a70b3fcb76b9de99bc66f5edcbb30b/tools/proof_slice.blood).

**Evidence.** [The receipt tests](../tests/proof.py) independently hash Nix archive dumps, follow links and run the synthetic modules in Node. The CLI checks [Nix contents](https://nix.dev/manual/nix/2.36/command-ref/new-cli/nix3-store-verify.html), reads the recorded integrity from the installed plan and [resolves](https://nodejs.org/api/modules.html#requireresolverequest-options) entries without executing them. A complete closure with crossed links, altered bytes and an unresolvable main each failed. Two rebinding cases reused all four package paths. The diff still showed which import changed. A repack changed the leaf's archive and store path while preserving its bytes. The parent link changed its output bytes.

**Acquisition.** The separate [fixture host](../tools/acquire.py) models [pnpm's absolute user-level helper](https://pnpm.io/npmrc) and [registry scoping](https://docs.npmjs.com/cli/v11/configuring-npm/npmrc/). It accepts only loopback HTTP, exact approved paths, a disposable profile outside the project and fake `clot-demo-` tokens. It runs no shell expansion and refuses redirects. Four simultaneous 401 responses caused one shared renewal. A 403 stopped immediately.

Pinned npm produced a two-scope lock and loaded both modules offline. Pinned pnpm selected the correct path-specific helper for each metadata request. Clot consumed the unmodified lock and refused reuse after we changed a trusted route. A killed download resumed only its missing file. Offline hits rechecked SHA-512 without the helper. [Tests](../tests/auth.py) checked captured output, project files, private archive files and derivations for the synthetic nonce. The scoped test ends at acquisition. Only public synthetic bytes entered Nix. No real registry, credentials, private caching, arbitrary package lifecycle or production TLS was tested.

## Other experiments

- Public Tecnix work on [manifest entries](https://github.com/Shopify/tecnix/pull/72), [persistent validation](https://github.com/Shopify/tecnix/pull/80), [query observations](https://github.com/Shopify/tecnix/pull/87) and [avoiding extra reads](https://github.com/Shopify/tecnix/pull/83) suggested what to measure. At review, 72 was merged, 80 and 83 were drafts and 87 was open. Clot needs none of those features. Its policy and adapter inputs are fixed and versioned. Frozen installs run no transforms or hooks.
- [Floating content addressing](https://nix.dev/manual/nix/development/development/experimental-features.html#xp-feature-ca-derivations) stays optional. [Nix 2.35 changed build trace keys](https://nix.dev/manual/nix/2.35/release-notes/rl-2.35). Our [180 observations](content.csv) use Nix 2.36, a floating leaf and an input-addressed parent. Plain floating output merged two required Node module identities in all 12 context changes. Naming the output by instance preserved separation. For a same-instance repack it rebuilt only the leaf, 181.0 (175.0–184.6) ms against 246.6 (227.8–256.0) ms across 12 pairs. A changed payload rebuilt both. This two-node result does not justify changing the default.
- The optional [Hegel comparison](../tests/hegel.py) builds a fresh isolated CLI for its Node oracle and links a test C host to [libhegel 0.53.9](https://github.com/hegeldev/hegel/releases/expanded_assets/libhegel/0.53.9) and a scratch Blood dynamic library. Both generators shrank and replayed a faulty root-first lookup in fresh processes. Hegel reduced `5 2 1` to `1 0 0`, and Blood reported eleven shrink probes. Both passed on the corrected code. An independently misdirected edge failed the frozen CLI and Node oracle. No runtime FFI dependency was added.

## Reproduce

Use Apple Silicon macOS with Git, Nix and the pinned tools acquired by `./check`. Run serially from the checkout. The paired, lookup, manifest, worktree and content comparisons use disposable Nix stores. Timings and the optional Hegel comparison run separately from the isolated suite. The identity check requires the listed revisions in local Git history. The content-addressing test enables its experimental flag per invocation. Hegel additionally needs the system C compiler and the pinned public assets. Omit `--fetch` once those assets are present.

```sh
export PATH="$PWD/.clot/references/bin:$PATH"
export BLOOD_CACHE_DIR="$(mktemp -d /tmp/clot-blood.XXXXXXXX)" BLOOD_NO_VERDICT_CACHE=1
export HOME="$PWD/.clot/home" NIX_USER_CONF_FILES=/dev/null
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
./check --demo
./check --isolated
./dev test --engine native -k publication -k 'names cannot' -k 'only exact numeric' \
  -k 'a stale request' -k 'Bun separators' -k 'regular pins' src
python3 -B tests/graph_cost.py
python3 -B tests/paired.py --rounds 10
python3 -B tests/lookup.py --rounds 12
python3 -B tests/manifest.py --rounds 9
python3 -B tests/worktrees.py --rounds 10
python3 -B tests/content.py --rounds 12
python3 -B tests/identities.py --csv .clot/build/bin/clot 452bcc6 2fdc024 4aabe33 b612f7e e0119aa 1facfbb f16a15c
python3 -B tests/hegel.py --fetch
```

The latest isolated suite ran the Blood CLI, 14 VM tests, two groups of 128 generated examples, seven native model tests, 17 forced Nix rebuilds and 16 network-denied materializer replays. Each of the verifier and CLI matched seven expected plans and rejected 42 invalid inputs. All three adapters installed and loaded 0 and 128 instances, accepted 1 and 127 and refused 129. All twelve non-generated tests also ran natively. The compiler requires the VM for the two seeded tests.

The isolated store uses host Bash and utilities with explicit pinned Node and Python. It does not exercise the standard flake packaging, fallback or the Nixpkgs reference build. The last full ordinary offline check ran at `0818fd6`. The README’s four manual shell examples ran against a fresh build in the disposable store. Local source reviewers used the same model family. There was no independent external review.

**Next measurement.** Repeat the linked-worktree comparison with the standard Nixpkgs package and daemon on the same machine. The larger remaining opportunity is the cost of one Nix invocation. Any attempt to avoid it needs an independent way to prove retention after a restart, worktree move and collection.
