# Clot 🩸

An experimental, Nix-native JavaScript package manager written in [Blood](https://github.com/anomalyco/blood).

Clot reads an existing lock and installs a small, script-free dependency tree from local archives. It rejects a stale plan or missing pin. It has no dependency resolver, update command or network fallback.

**Research prototype for Apple Silicon macOS.** Use the synthetic fixtures here. Keep production workloads, untrusted tarballs and credentials out of the experiment. Blood is pre-alpha. Clot uses Nix for acquisition and integrity checks.

## Run the experiment

You need Git and Nix with a working local store. The test harness uses macOS `sandbox-exec` and a temporary registry on `127.0.0.1:48737`. The first check can download pinned public tools. It installs nothing globally.

```sh
./check
./check --offline
```

The second command works with the inputs already available to Nix. Both regenerate native locks in temporary projects, close the registry, compare frozen installs and run real Node loads. The harness also tests publication, interruption and recovery.

To install one project after the check, start at the checkout root.

```sh
demo=$(mktemp -d "$PWD/.clot/demo.XXXXXXXX")
cp fixtures/base/package.json fixtures/base/package-lock.json "$demo/"
.clot/build/bin/clot plan npm "$demo/package.json" "$demo/package-lock.json" policy.json > "$demo/npm.plan.json"
cmp "$demo/npm.plan.json" fixtures/base/npm.plan.json
.clot/build/bin/clot install npm "$demo" fixtures/archives policy.json
.clot/references/bin/node tests/oracle.cjs "$demo" base
```

The two imports should print `{"clot-a":"1.0.0/1.0.0","clot-b":"1.0.0/2.0.0"}`. Those last two versions come from different copies of `clot-leaf`. Run the install again to reuse the same generation.

## What the commands accept

```text
clot plan <npm|pnpm|bun> MANIFEST LOCK POLICY
clot install <npm|pnpm|bun> PROJECT MIRROR POLICY
```

`plan` writes JSON to stdout. Review it and save it beside the manifest as `npm.plan.json`, `pnpm.plan.json` or `bun.plan.json`. The lock remains authoritative. `install` checks the plan again, asks Nix to verify `NAME-VERSION.tgz` files from the mirror and switches a managed `node_modules` symlink. It leaves earlier generations rooted in `PROJECT/.clot/roots`. Only use one writer. There is no pruning command.

| Adapter | Tested input | Instance identity |
| --- | --- | --- |
| npm | `package-lock.json` v3 | Nearest declared package location |
| pnpm | `pnpm-lock.yaml` v9.0 | Full snapshot key including one direct wildcard peer |
| Bun | Text `bun.lock` v2, config v1 | Package path from the registry tuple, trailing commas accepted |

The supported subset has one importer, at most 128 acyclic instances, lowercase unscoped names, exact numeric versions and SHA-512 integrities. The versioned [policy](policy.json) selects a registry identity, isolated layout and disabled scripts. No workspaces, aliases, bins, optional or native packages, general semver, arbitrary hooks, binary Bun locks or general JSONC. The layout preserves declared imports on the fixtures. It does not promise upstream hoisting or access to undeclared dependencies.

## Use Nix directly

With `nix-command` and `flakes` enabled, these targets consume the checked-in plans. The public interface is `lib.aarch64-darwin.install` in [flake.nix](flake.nix).

```sh
nix build --offline --option allow-import-from-derivation false --no-link --print-out-paths \
  .#npm .#pnpm .#bun .#pnpm-peers
```

For the edit loop use `./dev check src`, `./dev lint src` and `./dev test --engine vm src`. The wrapper pins Blood 0.0.23 and checks the local library copy. Blood requires its cache outside the checkout. Set `BLOOD_CACHE_DIR` to an isolated directory to override the default Clot cache.

The packaged CLI prepares its Nix builder once. See [the evaluation benchmarks](docs/evaluation.md) for timings and store-path checks, and [the original experiment](docs/experiment.md) for the design and qualification limits.

[MIT licensed](LICENSE).
