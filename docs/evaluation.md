# Faster Nix evaluation with identical install paths

**Keep the prepared builder.** On the four-package npm fixture, the median warm `clot install` fell from 1,238 to 318 ms. All eight fixture roots, their derivations and twelve package paths matched. The installer package itself changed. The Blood executable is byte-identical and the installer’s Nix closure grew by 4,000 bytes.

## Same inputs, alternating releases

Each cell gives the median in milliseconds and the range over ten runs. Each command started a new process on the same already-installed project. The harness alternated which release ran first. The three commands are independent measurements. Percentages compare their medians.

| Command | Before | After | Time saved |
| --- | ---: | ---: | ---: |
| 4 packages, `nix eval` of `drvPath` | 1085 (979–1370) | 226 (193–309) | 79.2% |
| 4 packages, `nix build --no-link` | 1023 (956–1187) | 202 (193–299) | 80.2% |
| 4 packages, `clot install` | 1238 (1106–1891) | 318 (295–465) | 74.3% |
| 128 direct pins, `nix eval` of `drvPath` | 619 (589–670) | 197 (186–218) | 68.1% |
| 128 direct pins, `nix build --no-link` | 610 (594–644) | 199 (185–211) | 67.4% |
| 128 direct pins, `clot install` | 718 (655–730) | 283 (265–295) | 60.6% |

The first project has two versions of one transitive dependency. The second has 128 independent synthetic packages, the prototype limit. Node loaded every expected module. The checks saw zero builds, the same live link and unchanged frozen input bytes after every warm command. The prepared builder finished sooner in all 60 pairs. Load was lower during the 128-package run, so compare across each row only.

In five separate instrumented installs per version, `nix build` fell from 990 (880–1,170) to 190 (180–220) ms. Registering the retained root with `nix-store` took 100 ms in both medians. Each install still verifies archives, constructs the graph and talks to the store.

## What changed

[Preparation](../nix/prepare.nix) evaluates the pinned Nixpkgs `runCommand` defaults once when packaging Clot. It records the defaults and their [Nix string contexts](https://nix.dev/manual/nix/2.36/language/builtins), including the Node and Blood derivation references. The immutable JSON file holds these as data. `unsafeDiscardStringContext` strips references from the serialized text only. The small installer can then omit the toolchain from its closure.

[The packaged entry point](../nix/project.nix) restores those references with [`appendContext`](https://github.com/NixOS/nix/blob/2.36.0/src/libexpr/primops/context.cc#L227-L300) before constructing derivations. Removing just the Node reference in a test copy changed the npm root derivation from `syc6ybp…` to `q5hraal…`. A missing recipe, unsupported context builtin or different host selects the pinned flake instead. The simulated missing-recipe case returned the original root. Offline fallback requires the pinned flake inputs to be present.

Both routes share [the graph builder](../nix/install.nix). It reads the project, plan, policy and archives on every call. No cached project decision, daemon or import from derivation is required. The flake library remains the independent Nixpkgs control. The prepared defaults depend on the pinned Nixpkgs revision. Rerun the identity check when changing inputs.

**Packaging cost.** Forcing Nix to evaluate and rebuild just the installer with the flake evaluation cache disabled took 608 (580–788) ms before and 1108 (950–1356) ms after. The Blood core and dependencies were already built. The previous closure was 947,704 bytes and the new one is 951,704 bytes.

## Fresh installs, edits and a second worktree

| Workflow | Fresh | Unchanged | One pin changed | Linked worktree |
| --- | ---: | ---: | ---: | ---: |
| Clot CLI before | 2383 (2240–3543) | 1085 (1065–1682) | 1918 (1607–2198) | 1087 (1042–1346) |
| Clot CLI after | 1578 (1363–1815) | 318 (299–543) | 1066 (856–1166) | 322 (302–639) |
| npm ci | 217 (179–295) | 232 (174–304) | 225 (194–317) | 227 (175–278) |
| pnpm | 75 (66–82) | 27 (21–37) | 77 (68–102) | 78 (68–126) |
| Bun | 14 (12–16) | 12 (10–14) | 14 (12–23) | 13 (11–16) |
| Clot flake library | 2542 (2025–2923) | 1069 (940–1504) | 1942 (1648–2130) | 1071 (922–1214) |
| Nixpkgs `importNpmLock` | 2023 (1869–2447) | 1047 (908–1219) | 2090 (1836–2512) | 1080 (867–1286) |

These are ten more rounds per workflow with the same units. The Clot CLI improved in all 40 paired comparisons. Client peak RSS on a fresh install fell from 188.9 to 31.8 MiB at the median, excluding the Nix daemon. Both releases built 5, 0, 2 and 0 derivations. The edit rebuilt only `clot-b` and the root. The final install used a real detached Git worktree of that edit.

Fresh means a new project after acquisition. The local fixture server had closed, native caches were populated and each Clot plan was ready. Timers included command startup and publication. Setup, plan generation and the Node oracle ran outside the timer. Varying the gzip timestamp gave each cold Clot trial unique archive identities with identical unpacked bytes. After each fresh install and edit, the other release evaluated those exact inputs outside the timer. All 40 root derivations matched.

Each upstream manager used its native frozen workflow with scripts disabled. Clot also publishes and retains a Nix generation. The last two rows compare direct Nix builds on the same npm input. Neither goes through the packaged CLI. The ranges overlap for the two Nix builds in all four scenarios. The native managers still have lower medians here.

[All 420 observations](evaluation.csv) passed on an 18-core Apple M5 Pro, macOS 27.3.1, Nix 2.36.0, Blood 0.0.23, Node 26.15.1, npm 11.21.3, pnpm 12.9.0 and Bun 1.4.5. One-minute load averages at sample boundaries ranged from 5.3 to 26.1. These are local synthetic workloads. The next experiment should measure whether Clot can skip repeated root registration while preserving retention through a crash.

## Reproduce locally

Run `./check` once to acquire the pinned inputs. Run the following commands in a fresh shell at the checkout root with the baseline commit available locally. Use fresh stamps for every trial. The recorded runs started at 1699000100 and 1699000200.

```sh
./check --offline
export PATH="$PWD/.clot/references/bin:$PATH"
export HOME="$PWD/.clot/home" NIX_USER_CONF_FILES=/dev/null
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
base=412d78d3cbfdc627cdcaa70c62527354830469ca
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false \
  --offline build -o .clot/eval-base "git+file://$PWD?rev=$base#clot"
old=.clot/eval-base/bin/clot
new=.clot/build/bin/clot
python3 -B tests/evaluation.py "$old" "$new" --runs 10
python3 -B tests/evaluation.py "$old" "$new" --runs 10 --width 128
stamp=$(date +%s)
python3 -B tests/bench.py "$new" --baseline "$old" --stamp "$stamp" --runs 10
python3 -B tests/bench.py "$new" --nix-pair --stamp "$((stamp + 20))" --runs 10
python3 -B tests/dispatch.py "$old"
python3 -B tests/dispatch.py "$new"
python3 -B tests/install.py --rebuild
```

Use `--runs 0` with `tests/evaluation.py` to check just the eight fixture roots, their derivations and twelve package paths. The set includes both peer contexts and separate locations of one identical archive. The wide project is generated only for timed runs. The full offline check also passed the stale-plan, archive, interruption and recovery cases. Nix matched all 19 outputs on a forced rebuild. A separate network-denied replay reproduced 16 sets of files and symlinks.

For the packaging measurement, alternate `$base` and `46e83c8532b46a0a606bcea354a4ec1047a2cf7a` as `rev` for ten rounds, reversing the order each round. Time each complete command.

```sh
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false \
  --offline --option eval-cache false build --no-link --rebuild --print-out-paths \
  "git+file://$PWD?rev=$rev#clot"
```
