# Frozen install experiment

This report records the original installer. See [the prepared builder](evaluation.md) and [the incremental installer](engine.md) for later measurements.

**Proceed with the importer and isolated Nix layout.** The narrow graph works. A dependency edit reused three of four package paths, and equivalent npm, pnpm and Bun graphs shared those paths. Clot is too slow on this tiny project to recommend as an everyday installer. There is no demonstrated speed advantage over Nixpkgs `importNpmLock`.

## Measured results

Each cell is the median in milliseconds with the minimum and maximum in parentheses. Each tool completed five rounds per scenario. All 120 timed commands in the linked Git worktree comparison passed their Node and frozen-input checks. A separate 120-command series used plain directories and also passed. [The individual measurements](measurements.csv) include elapsed time, maximum resident set size, derivation counts and a digest of the archives for each round.

| Command | Fresh project | Unchanged | Change one pin | Linked worktree | Fresh RSS, MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clot CLI | 4911 (3094–6119) | 1777 (1668–2332) | 2943 (2341–3211) | 1861 (1304–2657) | 188.9 |
| npm ci | 316 (260–355) | 286 (273–318) | 316 (240–449) | 378 (261–500) | 93.3 |
| pnpm | 95 (82–169) | 45 (36–48) | 100 (83–129) | 93 (83–109) | 28.7 |
| Bun | 16 (13–32) | 16 (15–19) | 16 (15–19) | 16 (12–18) | 8.6 |
| Clot Nix build | 3896 (3324–4994) | 1475 (1349–1666) | 2784 (2356–3072) | 1427 (1204–1861) | 190.5 |
| importNpmLock | 3386 (2668–4249) | 1438 (1166–1939) | 3496 (3014–4163) | 1606 (1352–2290) | 190.5 |

The first four rows time complete frozen install commands, including startup. Clot consumed the npm lock and published a retained generation. Each upstream manager used its own native lock and cache. npm ci replaces a populated tree. These timings describe user-visible workflows with different semantics.

The last two rows use the same `nix build --offline --out-link` entry point, npm lock, verified mirror, Node and project contents. Both deliver a loadable tree. Clot built 5, 0, 2 and 0 derivations respectively. The Nixpkgs path built 2, 0, 2 and 0. Both reused the same root for unchanged and linked worktree installs. Clot took longer on all five fresh pairs and finished sooner on four of five updates. The ranges overlap in every scenario. Five pairs on a busy Mac do not establish which approach scales better.

**Cold means a new install after acquisition.** Each round used a fresh directory and changed only a gzip timestamp to force new archive identities without clearing any caches. Manager caches were prefilled, the Clot mirror and plan were ready, and all compilers and tooling were present. We excluded lock generation, initial plan emission, acquisition and the post-install oracle. Clot still recomputed and compared the plan at install. The second checkout was a fresh detached Git worktree of the changed graph. We checked its inputs byte for byte and excluded Git setup from the timing. We rotated command order, timed one process at a time around `/usr/bin/time -lp` and rejected unexpected Nix work. Client RSS excludes the independent Nix daemon. This was a busy machine with one-minute load averages of 21–31 at the measurement boundaries.

Five extra instrumented warm installs took a median 1.247 s (1.051–2.065). The `nix build` subprocess took 1.110 s (0.920–1.800) and `nix-store` took 0.100 s (0.100–0.110). These are a separate sample. A scratch evaluator using already-realized tool paths reproduced the imports but changed Nix output identities. We kept one shared builder. The next experiment should reduce evaluation cost while requiring byte-identical plans, identical store paths for CLI and flake, and zero new derivations on an unchanged install. Repeat the paired measurement before considering another cache or a resolver.

## Reproduce

Run from the checkout. First acquire tools with `./check`, then use the following commands. The check starts a local fixture server even in offline mode. The timed frozen installs run after it closes.

```sh
./check --offline
export PATH="$PWD/.clot/references/bin:$PATH"
python3 -B tests/bench.py .clot/build/bin/clot --stamp 1698020100 --runs 5
python3 -B tests/bench.py .clot/build/bin/clot --nix-pair --stamp 1698020200 --runs 5
python3 -B tests/dispatch.py .clot/build/bin/clot
```

These are the recorded stamp ranges. If they are already in the store, use two fresh ranges of five integers, each starting at a different unused gzip timestamp. The harness rejects warm results on the cold path. The linked-worktree harness is in `0da1d71`. The directory-only series used `6fbfc85` with stamps 1698012200 and 1698012300. Both used the same release with store basename `qw4w8xbsq6j8asfanc3ym541l5lqjasf-clot`. The directory-only series is labeled `directory` in the CSV and excluded from the table.

## What ran

On an Apple M5 Pro with 18 cores and 64 GiB, macOS 27.3.1 arm64, Nix 2.36.0 installed [Blood 0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23) into the tool environment from the published macOS archive. Its SHA-256 was `f211878a859e2c230a952092a10b07979783afc18d68ab321f4ea927c3e34355`. The executable reported `#d1b78d0b` and store vintage `#ce5d0f30`. The library source and Nixpkgs are pinned by [flake.lock](../flake.lock). The reference tools were Node 26.15.1, npm 11.21.3, pnpm 12.9.0, Bun 1.4.5 and Python 3.14.11.

[Blood's edit loop](https://github.com/anomalyco/blood/blob/dev/docs/compiler-workflow.md) guided the split between the persistent local compiler cache and a fresh Nix release build. Following [its invariants](https://github.com/anomalyco/blood/blob/dev/docs/invariants.md), the adapters decode source semantics, the pure graph code checks identity and reachability, and only the CLI reads files or starts processes. Nix owns verified byte acquisition. Clot calls no Blood crypto or TLS. See [Blood's trust boundaries](https://github.com/anomalyco/blood/blob/dev/docs/blood-defaults.md).

1. [The reference harness](../tests/reference.py) builds deterministic local tarballs, starts a loopback registry, generates locks with the three real managers and demands byte agreement with committed fixtures. It stops the registry before clean frozen installs. The ordinary check restricts outbound reference traffic to that endpoint. All use `--ignore-scripts`.
2. [The planner oracle](../tests/plans.py) checks exact expected links, SHA-512 computed independently from the tarballs and byte-stable plans. Seven paths passed. It rejected 39 invalid inputs, including lock drift, conflicting pins, ambiguity, unsupported fields, bad peers and unsupported policy.
3. [The Nix check](../tests/install.py) loads every tree using [Node](../tests/oracle.cjs). It compares equivalent paths, tests missing and corrupt inputs, a stale plan and correctly hashed archives carrying `scripts` or `os`. After repair the same output path is reused from another directory.
4. [The publication check](../tests/recovery.py) drives the installed command from a separate project, including a decoy `nix/project.nix`, an unmanaged directory and a dangling link. It repeats a successful install without replacing the link, kills the test installer after retention, edits a lock during a second attempt, then retries with an abandoned stage. The original generation stays readable. In a disposable clone we replaced root registration with a plain symlink. The real test caught the missing call. Restoring the source made it pass.

### What the Node checks exposed

| Input | Observable result |
| --- | --- |
| Base, each manager | `clot-a` loads leaf 1.0.0 and `clot-b` loads 2.0.0. Withholding npm's nested copy makes the assertion fail. |
| One dependency changed | `clot-b` moves to 1.1.0 and still reads leaf 2.0.0. Only its package path and the root change. |
| pnpm peer contexts | Five archives produce six instances. The same adapter archive loads leaf 1 for red and 2 for blue. |
| Repeated npm location | A derived lock adds a second copy of leaf 1 under `clot-a`. Frozen npm keeps two real paths. Clot originally coalesced them. Its Nix key now includes the location when one archive occurs multiple times. |

The last case matters even when both versions print the same value. [Node keys its CommonJS cache by resolved filename](https://nodejs.org/api/modules.html#module-caching-caveats). A separate local experiment symlinked just `index.js` to an archive outside its dependency directory. Node could no longer find the leaf. Each Clot instance therefore contains its own package files and symlinks to its declared dependencies.

### Offline and recovery boundaries

The mirror is an explicit directory of tarballs. [Nix](../nix/archive.nix) copies each requested file into the store and compares SHA-512 with the lock-derived SRI. The plan is an ordinary evaluation input. Nix reads it, creates one derivation per effective instance and verifies the regenerated Blood plan byte for byte during the root build. No generated plan is imported from a derivation. The direct Nix path spent build work on a deliberately stale plan, then refused to produce a root. The CLI compares the plan before asking Nix to build.

The qualification builds used `--offline` with `allow-import-from-derivation=false`. The local Nix daemon did not enforce network isolation. A separate `sandbox-exec` replay first observed `EPERM` on a loopback connection, then reproduced the bytes and symlink targets of 16 distinct package and root steps using their recorded inputs. This checks the materializer with networking denied. It does not attest to daemon isolation.

The flake check evaluated four check targets but scheduled zero builds on the populated store. To require actual work we ran [Nix rebuild comparisons](https://nix.dev/manual/nix/stable/command-ref/new-cli/nix3-build) separately. The nine package instances, seven roots, npm reference, compiled Blood core and packaged executable all matched their existing store outputs. That is 19 observed matches on this host. We did not rebuild the Blood compiler or test a second OS.

```sh
PATH="$PWD/.clot/references/bin:$PATH" python3 -B tests/install.py --rebuild
```

The one-writer protocol realizes a candidate, registers a [Nix store root](https://nix.dev/manual/nix/2.36/command-ref/nix-store/realise), rechecks the inputs, stages a symlink and renames it into place. It retains previous generations. The original Blood model exhausted nine states and thirteen edges. It required a complete and retained candidate at publication. Four uninterrupted steps after a restart sufficed. Skipping retention produced the witness **build → stage → rename**. The [current model](../src/cli/publication_tests.blood) covers additional failure modes. This is a finite model with an atomic rename and successful primitive operations. The live kill test covers one particular interruption. Neither establishes power-loss durability, simultaneous writers, GC under load or safe extraction of hostile archives.

### Replay

Both publication tests passed on the VM and native engine. The full VM suite passed eight tests. A second run exercised 128 seeds each for nearest-ancestor lookup and repeated-location graph construction. Blood 0.0.23 requires the VM for tape tests.

```sh
./dev test --engine vm src
./dev test --engine vm --seeds 0:128 src
./dev test --engine native -k publication -k publishing src
./dev test --engine vm --replay 'bt1_58_clot.nearest package wins across generated ancestor chains_3_0_0'
```

An intentionally wrong lookup that picked the root before a nested package failed on seed 3. Blood reduced it in eleven probes. The token above failed on that mutant and passed after the fix. Blood warns that a previously failing witness passed if the code is unchanged. Here the implementation changed.

## What to reuse

| Public work | What it provides | Qualification |
| --- | --- | --- |
| [Nixpkgs importNpmLock](https://github.com/NixOS/nixpkgs/blob/c6886d43ba48ee635b6fdd0959ce725b4d72efd2/doc/languages-frameworks/javascript.section.md#javascript-buildNpmPackage-importNpmLock) | Rewrites npm package and lock references to store sources using lock integrity. | Ran with verified local `packageSourceOverrides` and `npm ci --offline --ignore-scripts` in [a Nix build](../tests/import-npm-lock.nix). The upstream config hook and network fetchers were outside the test. |
| [Nixpkgs fetchPnpmDeps](https://github.com/NixOS/nixpkgs/blob/c6886d43ba48ee635b6fdd0959ce725b4d72efd2/pkgs/build-support/node/fetch-pnpm-deps/default.nix) | A versioned fetcher builds a pnpm store with a recursive output hash, frozen input and scripts disabled. A configuration hook makes the store available to a later build. | Source review only. Clot tests whether per-archive inputs can avoid maintaining a second package-manager store. |
| [bun2nix](https://nix-community.github.io/bun2nix/) | A Rust generator translates Bun locks into Nix expressions. | Documentation review only. Clot's comparable handoff is a checked JSON plan shared across formats. |

The adapters follow the upstream [npm locations](https://docs.npmjs.com/cli/v11/configuring-npm/package-lock-json/), [pnpm package and snapshot split](https://pnpm.io/lockfile-format) and [textual Bun locks](https://bun.sh/docs/pm/lockfile). The experiment uses the actual tuples written by the pinned Bun version. No lock conversion runs on install.

[Casita](https://casita.rs/concepts/) inspired retaining verified objects before switching a named root. [Blaze](https://github.com/indexable-inc/blaze) suggested checking which outputs changed and explaining why. Clot leaves both storage and reuse to Nix. [pnpm hooks](https://pnpm.io/13.x/pnpmfile) can change dependency metadata, and [Bun](https://bun.sh/docs/pm/lifecycle) makes lifecycle trust explicit. This prototype fixes policy version 1 to isolated links and denied scripts. A future transform would need versioned, explicit inputs and a newly reviewed plan. Native outputs would need separate target and toolchain keys.

[Hegel](https://hegel.dev/intro/getting-started) exposes its engine through a C ABI. Native Blood generation, shrinking and replay already surfaced useful counterexamples. No Hegel comparison ran and no production FFI was added.
