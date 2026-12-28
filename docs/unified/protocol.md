# Reproduce the combined study

See [the results and limitations](../unified.md). The [offline verifier](../../portable/test/unified_results.py) reads the checked-in data for both platforms. It checks the selected graph, changed paths and recorded Node outcomes. It recomputes each mixed closure digest and the timings. `--live` additionally checks the Nix objects available on the current platform.

```sh
./check --unified-results --json
python3 -B portable/test/unified_controls.py
```

The second command rejected all 27 deliberately corrupted records, including misplaced providers, a missing native invocation, a changed receipt and an impossible timing. This checks internal consistency. It cannot authenticate a fabricated entire run.

## Try the CLI with the public lock

Use Git, Nix 2.36 and the pinned tools on Apple Silicon. Run `./check --portable-fetch` once for the public fixture. It checks the two JSON hashes and archive integrity. The following commands use only the local mirror and store. They leave a new private example under the ignored `.lab/portable` directory.

```sh
(
set -eu
lab="$PWD/.lab/portable"
cli="$lab/check-tools/clot/bin/clot"
demo=$(mktemp -d "$lab/try.XXXXXXXX")
export CLOT_ROOTS="$demo/roots"
mkdir -m 700 "$CLOT_ROOTS" "$demo/first" "$demo/second"
for project in "$demo/first" "$demo/second"
do
  cp "$lab/fixture/package.json" "$lab/fixture/package-lock.json" "$project"
done
"$cli" plan "$demo/first" --from npm > "$demo/plan.json"
"$cli" install "$demo/first" --from npm --mirror "$lab/fixture/mirror"
"$cli" activate-many --tracked --from npm "$demo/first" "$demo/second"
"$cli" proof "$demo/second" --from npm > "$demo/proof.json"
test "$(readlink "$demo/first/node_modules")" = "$(readlink "$demo/second/node_modules")"
readlink "$demo/second/node_modules"
printf 'Inspect the plan and proof under %s\n' "$demo"
)
```

`--from npm`, `--from pnpm` and `--from bun` name a standalone project’s lock format. Omit `--from` for the linked npm fixture. The public mirror uses SHA-512 filenames. The small three-format control uses the archive filenames in `fixtures/archives`. The private root directory must remain at its original absolute path. A same-volume Git worktree move preserved its lease. Copying the symlink broke it. Keep the directory for as long as any checkout uses it. To retire the temporary example, remove its two worktrees first, then run `clot prune` with that same private root directory. This only releases unused Clot registrations and records. It does not collect the store.

## Reproduce the comparisons

On the Mac, `./check` prepares the older, separately pinned reference managers for `--unified-formats`. The other current gates use the tools built by `--portable-fetch`. After staging, use the normal local daemon.

```sh
./check --unified
./check --unified-formats
./check --unified-roots
./check --zones
./check --unified-gc
./check --zones-gc
./check --portable
./check --portable-worktrees
./check --offline
./check --isolated
```

`--unified` generates five projects from public and synthetic inputs. It runs [the independent npm and Node control](../../portable/test/mixed.py) and [the installed Clot commands](../../portable/test/unified.py). The native control uses `npm ci --offline --ignore-scripts --no-audit --no-fund --include=dev --include=optional` in each project. Every case also checks the derivation from `portable/default.nix` with import from derivation disabled. The GC gates and the original isolated suite use disposable stores. `--unified-roots` checks Nix’s own named roots path by path, without running collection. Its evidence strips the random temporary store directory and keeps each store basename. The verifier reconstructs the map from each output to its registered app roots, including empty lists, and checks the saved SHA-256 for every checkpoint. The [format test](../../portable/test/formats.py) checks eight frozen cases through the same compiler. On the Mac it also invokes the pinned native managers from the [original oracle](../../tests/reference.py). npm’s duplicated location case has four archives for five instances. The pnpm peer case has five archives for six instances. npm, pnpm and Bun agree on the four base package paths and retain three on a leaf change.

For a same-version replay on the original Mac, compare the reports directly. The combined report matched twice on each platform after sorting the output labels. Fresh private stores use randomized paths, so compare the root relationships there.

```sh
cmp docs/unified/unified-aarch64-darwin.json .lab/portable/unified-aarch64-darwin.json
cmp docs/unified/formats-aarch64-darwin.json .lab/portable/formats-aarch64-darwin.json
```

## Measure worktrees

The recorded run used `--start 672000`. Choose a fresh block of 24 consecutive patch numbers for each repeat on a warm daemon. The harness fails if a supposedly new edit no longer causes four builds. No cache clearing is necessary.

```sh
./check --unified-bench paired --rounds 12 --start 673000 > .lab/portable/paired.json
./check --unified-bench worktrees --rounds 12 --size 16 > .lab/portable/groups.json
.lab/portable/check-tools/python/bin/python3 -B portable/test/unified_summary.py .lab/portable/paired.json
.lab/portable/check-tools/python/bin/python3 -B portable/test/unified_summary.py .lab/portable/groups.json
```

## Linux replay

The disposable Linux guest used a local Nix store. A filesystem namespace and [a socket-denial wrapper](../../portable/test/no_network.py) surrounded the commands. We checked 97 staged source and fixture files against Mac hashes before running the combined entry point. The same production files were used for the new root census. Inside it, `/fixture` supplied the public files, `.lab/portable/fixture` pointed there and `pins/darwin.lock` was the prior single-system experiment. With the pinned Python, npm, Node and Blood on PATH, the commands were

```sh
nix build --offline --no-substitute --max-jobs 2 --cores 2 --out-link .lab/portable/check-tools -L --file portable/tools.nix
python3 -B -u portable/test/gate.py --unified
python3 -B -u portable/test/gate.py --unified-formats
python3 -B -u portable/test/gate.py --portable pins/darwin.lock
python3 -B -u portable/test/gate.py --zones
export NIX_REMOTE=local
./check --unified
./check --unified-formats
./check --unified-roots
```

Linux ran native npm and Node on all mixed cases. It ran the eight synthetic cases against frozen expectations and Node. Only the Mac ran the native three-manager comparison, GC exercises and timing trials. The guest refused an unbound local Unix socket even before the test wrapper. That prevents the [Nix GC listener](https://github.com/NixOS/nix/blob/2.36.0/src/libstore/gc.cc). The guest still checked the exact named roots after SIGKILL, retry, a Git move and both releases. A deliberately added extra root failed that check. Removing it changed the root listing while leaving its object present. Live verification of the guest's 14 roots and 55 distinct store paths ran before leaving the guest. Its retained proofs are under [this directory](./).
