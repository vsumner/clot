# Clot 🩸

Clot is an experimental JavaScript package manager in [Blood](https://github.com/anomalyco/blood). It reads an existing npm, pnpm or Bun lock and uses Nix to build an isolated `node_modules` tree from local archives. The native managers still resolve dependencies.

## How a type change travels through a workspace

Clot built [three linked Floating UI packages](docs/depth/study.md) in 100 Git worktrees on Apple silicon. With a mix of implementation and type edits, compiling against declarations reduced new project compilations from **225 to 150**. At four Nix jobs, median edit time fell from **34.95 s to 27.72 s**. The median paired saving was 20.1%, or 20.5% with the starting order reversed.

When every branch changed a public type, both strategies ran all 300 compilations. Layered builds took 6.5% and 6.3% longer in those two series. Clot keeps the direct build as the default for this profile. The two strategies matched fresh offline pnpm builds on all 17,600 generated files per 100-worktree public cohort, including declarations and both kinds of source map.

```sh
./check --depth-results --html
./check --depth-results --branch mixed-100 edit-004
```

Open `.lab/depth/review.html` in the checkout that holds the measurements. The [reproduction guide](docs/depth/README.md) covers the pins, the focused pnpm v9 inputs and the two synthetic consumers used to vary compile cost. [The reader experiment](docs/depth/hex.md) checks what happens when a process imports a dependency after its frozen checkout changes.

## Seven consumers across 100 worktrees

In the [consumer study](docs/consumer-fanout.md), seven TypeScript packages depended on one local producer. Across 100 mixed edits, moving from direct builds to declaration-based reuse cut new consumer compilations from **580 to 440**. Median batch time fell from **61.76 s to 47.87 s** at four Nix jobs. The median saving within matched pairs was 21.7%. Reversing the starting order yielded 23.0%.

Changing only the producer’s return annotation forced all 700 consumer compilations. Both workloads matched fresh offline pnpm builds across 12,880 generated files per view. The [controlled comparison](docs/consumer-fanout.md#where-the-savings-start) isolates the effect of the compilation key.

```sh
./check --fan-results --faults
./check --fan-results --html
```

Open `.lab/portable/fanout-review.html` to compare one, two, four or seven consumers and inspect individual branches. The study uses controlled variants of one public project on Apple Silicon.

## One compilation, twenty different runtime results

In a [public TypeScript workspace](docs/declaration-reuse.md), twenty branches changed what a local dependency printed while keeping its declarations intact. All twenty reused one Nix compilation of their consumer. Each frozen tree loaded the right implementation. Across 100 mixed edits, Clot compiled the consumer 80 times after the shared initial build. The original builder compiled it 100 times.

We also [changed the consumer](docs/typescript.md) to return its producer’s result. Changing only the producer’s return annotation then gave the consumer **100 different declarations across 100 Git worktrees**. All four JavaScript files stayed byte-identical. Swapping two equal-length declarations failed both Clot’s frozen comparison and an independent TypeScript check.

Across both groups, live and frozen Clot builds matched fresh offline pnpm builds for **3,280 generated files**, including 820 declarations. Each group kept the upstream pnpm v9 lock. The study covers one pinned public project and controlled edits on Apple Silicon.

```sh
./check --ts-results --split
./check --ts-results --split --html
```

Use Python 3.10 or newer and open `.lab/portable/ts-split-review.html` to inspect any branch. The [reproduction guide](docs/typescript.md#reproduce-on-apple-silicon) includes the actual CLI, compiler and isolated collection checks.

## Live workspaces and frozen CI

The [pnpm workspace study](docs/live.md) follows a shared local package through 100 real Git worktrees with different peer bindings. An in-place source write reached both readers in its own checkout on the next Node load. After an atomic save, the direct link saw the new file and the injected reader needed `clot install --live` to refresh its hardlink. All 100 frozen applications kept their original code. Removing the live views and collecting a disposable Nix store left all 300 frozen outputs usable. A [second run with one shared lock](docs/live.md#one-lock-one-frozen-snapshot-100-separate-edits) checked every app after each individual edit.

```sh
./check --live-results
./check --live-results --html
```

Open `.lab/portable/live-review.html` to compare the recorded reads for each branch. This is a bounded pnpm v9 experiment with synthetic CommonJS packages. Identical provider paths share mutable exports inside one Node module cache. Independent processes or Node workers give each app its own cache. [Run the checks](docs/live.md#reproduce-the-study) on Apple Silicon with the pinned tools.

## Two TypeScript apps in 100 worktrees

The [Mac study](docs/branches.md) uses two separate npm v3 locks and a different pair of dependency versions on each branch. A change in one app left **27 of 32 Nix paths untouched**. All 101 checkouts, including main, held 212 distinct paths. Node matched the offline npm result in both load orders with lifecycle scripts disabled.

With every output already in the local Nix store, one `clot install-many` command checked and linked 100 different resolutions in **2.746 seconds** at the median. Across six paired trials the gain was 1.43× over up to 16 parallel clients and 13.31× over serial calls. Once all roots were retained, 12 concurrent groups recreated 100 links in 195 ms. The [paired measurements](docs/branches/measurements.md) also show when parallel individual calls won.

```sh
./check --branches-results
./check --branches-results --html
```

Use Python 3.10 or newer. Open `.lab/portable/branches-review.html` to choose a real branch and see which paths changed. [Run the live checks](docs/branches/protocol.md) to compare the installed trees with `clot diff main` or trace both versions with `clot why get-tsconfig`.

This is a controlled experiment with pinned public archives and synthetic code. Keep credentials, untrusted tarballs, and production projects out of the test. The pure Blood 0.0.23 planner is pre-alpha. A Python host checks inputs, calls Nix, and manages links. This implementation uses private receipts and registered Nix roots. It needs no committed Clot lock.

## Earlier studies

The [single-producer study](docs/unified.md) compares two platforms and measures 16 linked worktrees with identical dependencies. Replay its results with `./check --unified-results`. The [compiler protocol](docs/unified/protocol.md) covers standalone npm, pnpm, and Bun controls. Use `.lab/portable/check-tools/clot/bin/clot` for the combined implementation. The [portable study](docs/portable.md) covers the first public fixture.

The rest of this README describes the original CLI, which has different commands.

## Original three-format experiment

**Apple Silicon macOS, synthetic packages only.** Blood is pre-alpha. Keep untrusted tarballs, production projects and credentials out of these experiments. The original CLI can explain which packages an edit reused. Its optional `clot.lock` pins an exact generation for another checkout.

Run `./check --results` with Python 3 to validate the [archived Mac trials](docs/companion.md) locally without invoking Nix. Add `--json` for the full summary. If the measured outputs are still in the local Nix 2.36.0 daemon, `./check --paths` verifies the same 134 paths and derivations and asks Nix to verify their contents and trust. The [395-byte peer example](docs/verified/clot.lock) shows exactly what the companion records.

## Run the demo

You need Git, Nix and macOS `sandbox-exec`. On a new checkout, start with `./check` to acquire public inputs pinned by [the flake](flake.nix) and [its lock](flake.lock). Nothing is installed globally.

Once the pinned tools and reference managers are present, run this from the checkout.

```sh
./check --demo
```

It builds the current CLI and verifier in a disposable Nix store. You’ll see Node load both leaf versions, a second worktree reuse the same generation, one changed dependency and two peer contexts for one archive. It also pins the peer example in `clot.lock`, installs four linked worktrees with zero install-time Nix calls, then verifies each with Node and `clot proof` and rejects a one-byte change. The fourth checkout uses `clot activate` without a mirror. The demo uses the supplied fixtures offline and removes its temporary projects and store on exit.

### Compare lock formats

Run `./check --formats` to test a single packed file against the two separate files. It uses synthetic packages, a loopback registry to prime isolated caches and a disposable Nix store. It checks exact rebuilds after collection and then runs each manager offline with frozen inputs. [The results](docs/companion.md#does-clot-need-a-replacement-lock) explain why Clot keeps the upstream filename.

## Replay 100 worktrees

With the pinned tools present, run this from the checkout on the local Nix 2.36.0 daemon.

```sh
./check --worktrees
```

This live example generates a frozen pnpm v9 project with 128 package instances and creates 100 linked Git worktrees. Each gets the upstream lock and `clot.lock`. Clot admits the generation once. During `install-many` the test blocks network access and detects attempts to launch `nix` or `nix-store`. It checks all 12,300 declared Node loads against pnpm, compares two full proofs, changes one byte of the lock and verifies that the previous install survives. Finally it releases the last lease and removes the temporary worktrees.

The command uses a temporary loopback registry for synthetic fixtures and keeps Nix outputs in the normal store. It never runs collection. The timer covers one guarded batch including sandbox startup. For the paired measurements, see [the full protocol and results](docs/companion.md).

## Try a shared generation

Use this on Apple Silicon macOS with the pinned inputs already present. This example uses the normal local Nix daemon and leaves three synthetic installs for inspection. `lock` is an explicit build. Keep the upstream lock and `clot.lock` together. No saved plan JSON is required.

```sh
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false \
  build --offline --no-write-lock-file --out-link .clot/confirmed .#clot
(
  set -eu
  demo=$(mktemp -d "$PWD/.clot/locked.XXXXXXXX")
  export CLOT_ROOTS="$demo/pins"
  mkdir -m 700 "$CLOT_ROOTS" "$demo/one" "$demo/two" "$demo/three"
  cp fixtures/peers/package.json fixtures/peers/pnpm-lock.yaml "$demo/one/"
  clot="$PWD/.clot/confirmed/bin/clot"
  "$clot" lock pnpm "$demo/one" fixtures/archives policy.json
  cat "$demo/one/clot.lock"
  for dir in "$demo/two" "$demo/three"
  do
    cp "$demo/one/package.json" "$demo/one/pnpm-lock.yaml" "$demo/one/clot.lock" "$dir/"
  done
  "$clot" install-many pnpm fixtures/archives policy.json "$demo/one" "$demo/two"
  "$clot" install pnpm "$demo/two" fixtures/archives policy.json --locked
  "$clot" activate pnpm "$demo/three" policy.json
  "$clot" proof "$demo/one" > "$demo/one.json"
  "$clot" proof "$demo/two" > "$demo/two.json"
  "$clot" proof "$demo/three" > "$demo/three.json"
  cmp "$demo/one.json" "$demo/two.json"
  cmp "$demo/one.json" "$demo/three.json"
  .clot/references/bin/node tests/oracle.cjs "$demo/three" peers
  echo "Review the three installs in $demo"
)
```

Keep `CLOT_ROOTS` in a trusted, dedicated directory outside the target projects and archive mirror. It must be an absolute physical path, owned by the user, with mode `0700`. For the shared route it must be on the worktrees’ filesystem. The portable companion cannot authorize a local shortcut. The first admission uses Nix. Later locked installs can reuse the same registered root after input, archive, release and retention checks. If you omit `CLOT_ROOTS`, `--locked` asks Nix on every install.

See [the paired Mac measurements, fault tests and limits](docs/companion.md).

## Run the checks

```sh
./check --isolated
./check --offline
```

The isolated run also uses a disposable store with host build tools. It adds larger graphs, boundary checks and forced rebuilds. Both disposable modes leave the standard package links alone. The ordinary `./check` and `./check --offline` build standard packages under `.clot` and test the Nixpkgs comparison and flake fallback. Offline mode needs the inputs already present.

The full checks use temporary registries on `127.0.0.1` ports 48737 and 48738. Run one check at a time. All three upstream managers generate real locks with scripts disabled. The harness closes the registry before frozen reference installs and checks what the resulting modules load. Garbage collection tests run only in disposable stores.

## Install and inspect

For a manual run, first refresh the standard build with `./check --offline` after setup. Start at the checkout root. This demo uses the synthetic npm lock with two versions of `clot-leaf`.

```sh
demo=$(mktemp -d "$PWD/.clot/demo.XXXXXXXX")
cp fixtures/base/package.json fixtures/base/package-lock.json "$demo/"
.clot/build/bin/clot plan npm "$demo/package.json" "$demo/package-lock.json" policy.json > "$demo/npm.plan.json"
cmp "$demo/npm.plan.json" fixtures/base/npm.plan.json
.clot/build/bin/clot install npm "$demo" fixtures/archives policy.json
.clot/references/bin/node tests/oracle.cjs "$demo" base
.clot/build/bin/clot proof "$demo" > "$demo/old.json"
.clot/build/bin/clot why "$demo" clot-b/clot-leaf > "$demo/why.json"
old=$(.clot/references/bin/python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["root"])' "$demo/old.json")
```

The oracle prints `{"clot-a":"1.0.0/1.0.0","clot-b":"1.0.0/2.0.0"}`. The explanation in `$demo/why.json` names `clot-b` as the parent of the nested leaf. Repeat the install to refresh the retained root without changing the live symlink.

To require the same result in a second project, pass the generation name from the proof. This lets Nix calculate the output and register the new root in a single command. If the declared inputs produce a different path, Clot fails before switching the link.

```sh
copy=$(mktemp -d "$PWD/.clot/copy.XXXXXXXX")
cp "$demo/package.json" "$demo/package-lock.json" "$demo/npm.plan.json" "$copy/"
.clot/build/bin/clot install npm "$copy" fixtures/archives policy.json --expect-root "$old"
.clot/build/bin/clot proof "$copy" > "$copy/proof.json"
cmp "$demo/old.json" "$copy/proof.json"
```

If you already have a managed link, you can read the name without generating a new proof. Clot still asks Nix to verify the inputs. Here the final line checks the result against the earlier proof.

```sh
link=$(readlink "$demo/node_modules")
generation=${link#.clot/roots/}
generation=${generation%/node_modules}
test "$generation" = "$old"
```

Now replace the first project’s inputs with a reviewed change and compare the two generations.

```sh
cp fixtures/change/package.json fixtures/change/package-lock.json fixtures/change/npm.plan.json "$demo/"
.clot/build/bin/clot install npm "$demo" fixtures/archives policy.json
.clot/build/bin/clot diff "$demo" "$old" > "$demo/diff.json"
.clot/build/bin/clot proof "$demo" > "$demo/new.json"
.clot/references/bin/node tests/oracle.cjs "$demo" change
cat "$demo/diff.json"
```

The result shows three package paths reused. Only `clot-b` changed, from 1.0.0 to 1.1.0. The old generation remains loadable.

## Commands

```text
clot plan <npm|pnpm|bun> MANIFEST LOCK POLICY
clot lock <npm|pnpm|bun> PROJECT MIRROR POLICY
clot install <npm|pnpm|bun> PROJECT MIRROR POLICY [--locked | --expect-root GENERATION]
clot activate <npm|pnpm|bun> PROJECT POLICY
clot install-many <npm|pnpm|bun> MIRROR POLICY PROJECT PROJECT...
clot prune
clot proof PROJECT
clot why PROJECT INSTANCE
clot diff PROJECT PREVIOUS_GENERATION
```

`lock` records the exact manifest, upstream lock and policy digests plus the system, adapter and root name. `install --locked` requires that companion and an unchanged upstream lock. `install-many` checks that all projects have matching frozen inputs, calculates one plan, and publishes each project separately. If a later install fails, earlier successes remain live. Fix the failed checkout and rerun the group. Both install commands require the verified mirror. All companion commands require plain input files and a policy named `policy.json`.

`activate` links an existing generation after the same release has verified and retained it locally. It rechecks the frozen inputs, planned graph, registration and lease. It accepts no archive mirror and never runs Nix. It fails if the exact admission is unavailable. Use `install --locked` when you need to check the archives again or rebuild.

If a shared anchor disappears, `lock` or `install --locked` can register the exact recorded generation again using the mirror. Run `activate` in each affected checkout to reconnect its lease. If a recipe change produces a different root, review the change and run `clot lock` to update the pin. The writer preserves malformed or unsupported companions.

The original saved-plan route remains available. `plan` writes schema 1 JSON. Review and save it beside the manifest as `npm.plan.json`, `pnpm.plan.json` or `bun.plan.json`. `install` recomputes that plan, verifies the mirror’s `NAME-VERSION.tgz` files in Nix and retains the generation before switching a managed symlink.

Nix checks the imported manifest, upstream lock, policy and saved plan against the bytes and owner execute bits captured by the CLI. Each link or companion replacement is atomic. If a late edit fails the final check, the new link or companion may already be present. Finish the edit and rerun the command.

A second cooperating writer fails while the first holds the project lock. The optional `--expect-root` accepts a generation name from a prior receipt or managed link. It still requires all frozen inputs and the archive mirror. On retry Clot detaches a broken managed link before rebuilding. Earlier generations stay under `PROJECT/.clot/roots`. Deleting a disposable worktree releases its links. `clot prune` only removes registered, unused Clot anchors in the selected `CLOT_ROOTS`. It never invokes the Nix garbage collector or deletes a worktree’s links.

**Reinstall after copying or moving a worktree.** Direct Nix roots depend on the original absolute path. A same-volume rename preserved shared leases in the isolated tests, but the registered anchor directory itself must stay at its original path.

The inspection commands emit schema 2 JSON. They check installed Nix contents, actual links and CommonJS entry resolution. They read the published tree even if the working lock has changed. Use the exact `id` and `root` fields from `proof` for `why` and `diff`. Inspection does not run package code, authenticate a publisher or prove that a moved root will survive collection.

| Adapter | Supported lock | Instance identity |
| --- | --- | --- |
| npm | `package-lock.json` v3 | Nearest locked package location |
| pnpm | `pnpm-lock.yaml` v9.0 | Full snapshot key, including one direct wildcard peer |
| Bun | Text `bun.lock` v2, config v1 | Package path and registry tuple, including trailing commas |

The original CLI supports one importer, up to 128 acyclic instances, lowercase unscoped names, exact numeric pins and SHA-512 integrities. The planner accepts up to 64 KiB of manifest text, 1 MiB of lock text and 4 KiB of policy. The [policy](policy.json) selects a registry identity, isolated layout and disabled scripts. Clot rejects unsupported graph features.

Workspaces, aliases, bins, optional or native packages, general semver, binary Bun locks, arbitrary hooks and general JSONC are outside the original three-format CLI. [The separate portable study](docs/portable.md) covers a small npm project with optional native packages and executable links. Declared imports are the compatibility target. Upstream hoisting and undeclared imports may differ.

A separate [Python acquisition experiment](tools/acquire.py) accepts `clot-acquire --loopback PROJECT` or `clot-acquire --offline PROJECT`. It uses a temporary fixture profile and simulated token helpers. Run `./check --isolated` to exercise it safely. It accepts scoped npm downloads. The original Blood installer still requires unscoped names. There is no production registry client.

The fixture mirror reserves `.partial-<archive filename>` for each download. A retry discards only private, single-link staging files for the requested archives. It leaves older random temporary names alone. Before reporting success the helper rechecks every archive in the captured lock, including reused files.

## Use Nix directly

With `nix-command` and `flakes` enabled, these targets consume the checked-in plans. The public function is `lib.aarch64-darwin.install` in [flake.nix](flake.nix).

```sh
nix build --offline --option allow-import-from-derivation false --no-link --print-out-paths \
  .#npm .#pnpm .#bun .#pnpm-peers
```

For the edit loop use `./dev check src`, `./dev lint src` and `./dev test --engine vm src`. The wrapper checks the local libraries against Blood 0.0.23. Keep `BLOOD_CACHE_DIR` outside the checkout.

See [incremental results and verification](docs/engine.md), [the prepared builder study](docs/evaluation.md) and [the original qualification](docs/experiment.md).

[MIT licensed](LICENSE).
