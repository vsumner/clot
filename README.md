# Clot 🩸

Clot is an experimental JavaScript package manager written in [Blood](https://github.com/anomalyco/blood). It reads a frozen lock, checks a saved plan and asks Nix to build an isolated `node_modules` tree from local archives. It can explain which packages an update actually reused.

**Apple Silicon macOS, synthetic packages only.** Blood is pre-alpha. Keep untrusted tarballs, production projects and credentials out of this experiment. The installer has no resolver, script runner or network fallback.

## Run the demo

You need Git, Nix and macOS `sandbox-exec`. On a new checkout, start with `./check` to acquire public inputs pinned by [the flake](flake.nix) and [its lock](flake.lock). Nothing is installed globally.

Once the pinned tools and reference managers are present, run this from the checkout.

```sh
./check --demo
```

It builds the current CLI and verifier in a disposable Nix store. You’ll see Node load both leaf versions, a second worktree reuse the same generation, one changed dependency and two peer contexts for one archive. The demo uses the supplied fixtures offline and removes its temporary projects and store on exit.

## Run the checks

```sh
./check --isolated
./check --offline
```

The isolated run also uses a disposable store with host build tools. It adds larger graphs, boundary checks and forced rebuilds. Neither isolated command updates the standard package links. The ordinary `./check` and `./check --offline` build standard packages under `.clot` and test the Nixpkgs comparison and flake fallback. Offline mode needs the inputs already present.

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
clot install <npm|pnpm|bun> PROJECT MIRROR POLICY [--expect-root GENERATION]
clot proof PROJECT
clot why PROJECT INSTANCE
clot diff PROJECT PREVIOUS_GENERATION
```

`plan` writes schema 1 JSON. Review and save it beside the manifest as `npm.plan.json`, `pnpm.plan.json` or `bun.plan.json`. `install` recomputes that plan, verifies the mirror’s `NAME-VERSION.tgz` files in Nix and retains the generation before switching a managed symlink.

A second cooperating writer fails while the first holds the project lock. The optional `--expect-root` accepts a generation name from a prior receipt or managed link. It still requires all frozen inputs and the archive mirror. On retry Clot detaches a broken managed link before rebuilding. Earlier generations stay under `PROJECT/.clot/roots`. There is no pruning command. **After moving a worktree, reinstall before collection.** A Nix indirect root refers to the original absolute path.

The inspection commands emit schema 2 JSON. They check installed Nix contents, actual links and CommonJS entry resolution. They read the published tree even if the working lock has changed. Use the exact `id` and `root` fields from `proof` for `why` and `diff`. Inspection does not run package code, authenticate a publisher or prove that a moved root will survive collection.

| Adapter | Supported lock | Instance identity |
| --- | --- | --- |
| npm | `package-lock.json` v3 | Nearest locked package location |
| pnpm | `pnpm-lock.yaml` v9.0 | Full snapshot key, including one direct wildcard peer |
| Bun | Text `bun.lock` v2, config v1 | Package path and registry tuple, including trailing commas |

The supported subset has one importer, up to 128 acyclic instances, lowercase unscoped names, exact numeric pins and SHA-512 integrities. The planner accepts up to 64 KiB of manifest text, 1 MiB of lock text and 4 KiB of policy. The [policy](policy.json) selects a registry identity, isolated layout and disabled scripts. Clot rejects unsupported graph features.

Workspaces, aliases, bins, optional or native packages, general semver, binary Bun locks, arbitrary hooks and general JSONC are outside the experiment. Declared imports are the compatibility target. Upstream hoisting and undeclared imports may differ.

A separate [Python acquisition experiment](tools/acquire.py) accepts `clot-acquire --loopback PROJECT` or `clot-acquire --offline PROJECT`. It uses a temporary fixture profile and simulated token helpers. Run `./check --isolated` to exercise it safely. It accepts scoped npm downloads. The Blood installer still requires unscoped names. There is no production registry client.

## Use Nix directly

With `nix-command` and `flakes` enabled, these targets consume the checked-in plans. The public function is `lib.aarch64-darwin.install` in [flake.nix](flake.nix).

```sh
nix build --offline --option allow-import-from-derivation false --no-link --print-out-paths \
  .#npm .#pnpm .#bun .#pnpm-peers
```

For the edit loop use `./dev check src`, `./dev lint src` and `./dev test --engine vm src`. The wrapper checks the local libraries against Blood 0.0.23. Keep `BLOOD_CACHE_DIR` outside the checkout.

See [incremental results and verification](docs/engine.md), [the prepared builder study](docs/evaluation.md) and [the original qualification](docs/experiment.md).

[MIT licensed](LICENSE).
