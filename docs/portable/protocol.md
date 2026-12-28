# Repeating the paired trials

These commands describe `experiment/portable-lock` at `f3ca651`, including the former zone driver. Use [the current protocol](../unified/protocol.md) on `experiment/unified-compiler`.

Run on the normal Apple Silicon Nix daemon after the correctness checks. The measured host used macOS 27.3.1 on arm64 with 18 logical CPUs, Nix 2.36.0, Python 3.14.11, Node 26.15.1 and npm 11.21.3. The [root lock](../../flake.lock) pins nixpkgs and Blood source. The [experiment](../../portable/default.nix) pins both public compiler archives. No global installation or cache flush is needed.

The normal daemon keeps new outputs. Use an unused patch range for the synthetic zone trial on **every** run. The two recorded runs started at 7401 and 7801 and each used 24 consecutive patch values. The benchmark rejects preexisting results when a new build is required. Increase the range on collision. Never collect the shared store to manufacture a cold result.

```sh
./check --portable-fetch
./check --portable
./check --zones
lab="$PWD/.lab/portable"
tools="$lab/check-tools"
run=$(mktemp -d "$lab/trial.XXXXXXXX")
mkdir -m 700 "$run/home" "$run/tmp"
(
  set -eu
  nixbin=$(dirname "$(command -v nix)")
  path="$tools/python/bin:$tools/node/bin:$tools/tools/bin:$nixbin:/usr/bin:/bin:/usr/sbin:/sbin"
  trial() {
    /usr/bin/env -i HOME="$run/home" TMPDIR="$run/tmp" LC_ALL=C PATH="$path" \
      NIX_USER_CONF_FILES=/dev/null NIX_REMOTE=daemon \
      NIX_CONFIG='experimental-features = nix-command flakes
allow-import-from-derivation = false
substituters =
builders =
accept-flake-config = false' \
      GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
      BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1 python3 -B -u "$@"
  }
  c="$tools/clot/bin/clot"
  z="$tools/zones/bin/clot-zones"
  trial portable/test/cohort.py "$c" "$lab/fixture" --size 100 > "$run/cohort.json"
  trial portable/test/trials.py public "$c" --fixture "$lab/fixture" --rounds 16 > "$run/public.json"
  trial portable/test/trials.py zones "$z" --rounds 12 --first-patch 8401 > "$run/zones.json"
  trial portable/test/with_npm.py "$c" "$lab/fixture" --size 16 > "$run/native.json"
  for i in 1 2 3; do
    trial portable/test/spans.py "$c" "$z" "$lab/fixture" > "$run/profile-$i.json"
  done
)
echo "$run"
```

The serial archive used `.lab/portable/pack` and `.lab/portable/zones-pack`. The 16-checkout comparison ran only on the later build. The combined trials used the packaged commands at `142baa3`. The current public executable still has the same store path. The later zone command supports the direct peer case. Use the measured snapshot below to recover the earlier zone executable. Each JSON record identifies the actual immutable executable. For the earlier npm, pnpm and Bun trials, the pinned tools and references from the original `./check` must also be present. Run `./check --worktrees` first to prepare `.clot/worktree-demo`. From the same shell as above, use the following commands with a fresh output directory.

```sh
(
  set -eu
  export HOME="$run/home" TMPDIR="$run/tmp" LC_ALL=C NIX_REMOTE=daemon
  export PATH="$PWD/.clot/references/bin:$PWD/.clot/tools/bin:$(dirname "$(command -v nix)"):/usr/bin:/bin:/usr/sbin:/sbin"
  export NIX_USER_CONF_FILES=/dev/null GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
  export NIX_CONFIG='experimental-features = nix-command flakes
allow-import-from-derivation = false
substituters =
builders =
accept-flake-config = false'
  c=.clot/worktree-demo/bin/clot
  python3 -B -u tests/daemon.py --binary "$c" --revision HEAD --inventory "$run/ordinary.json" --rounds 10 > "$run/ordinary.csv"
  python3 -B -u tests/checkout.py --binary "$c" --inventory "$run/companion.json" --rounds 10 > "$run/companion.csv"
  ./check --paths
)
```

## Compare verification strategies

Use the same local serial release for each comparison. Commit `86569c2` packages the original two commands and all the tool inputs for this trial. The following steps work in the local history containing that commit. Insert these lines inside the first subshell above, immediately after the `trial` function definition. The new trial directory holds an isolated copy of the earlier sources.

```sh
mkdir "$run/measured"
git archive 142baa3 flake.lock portable | tar -x -C "$run/measured"
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false \
  --option substituters "" --option builders "" build --offline --no-substitute \
  --out-link "$run/baseline" -f "$run/measured/portable/tools.nix"
mkdir "$run/serial"
git archive 86569c2 flake.lock portable | tar -x -C "$run/serial"
nix --extra-experimental-features 'nix-command flakes' --option allow-import-from-derivation false \
  --option substituters "" --option builders "" build --offline --no-substitute \
  --out-link "$run/previous" -f "$run/serial/portable/tools.nix"
trial portable/test/first.py "$lab/fixture" \
  --serial "$run/previous/clot/bin/clot" "$run/previous/zones/bin/clot-zones" \
  --combined "$run/baseline/clot/bin/clot" "$run/baseline/zones/bin/clot-zones" \
  --rounds 12 > "$run/first.json"
```

[First admission](../../portable/test/first.py) runs a warm-up pair per workload, then 12 alternating pairs, each in fresh private state. It compares different executables on identical inputs. It rejects builds, foreign destinations, changed frozen inputs and any difference in the full verified results or observed Node behavior. It includes registration, publication and process exit. Recalculation and native output checks run afterward. There is no claim about download speed or concurrent throughput.

## Replay the unchanged zone inputs

[The replay](../../portable/test/replay_zones.py) requires the measured 48 warm targets still present on the original Mac. Use the same `trial` function inside the first subshell, immediately after building the baseline above. Run it separately from the other timers. This regenerates the npm locks at the *recorded* patch values and expects no builds. Use an otherwise idle experiment directory and let the replay finish before starting other trials.

```sh
trial portable/test/replay_zones.py "$run/baseline/zones/bin/clot-zones" \
  "$tools/zones/bin/clot-zones" > "$run/replay.json"
```

The replay takes targets from both archives, always comparing the combined command at `142baa3` with the peer-aware command at `420e7e6`. Each pair runs the two commands in fresh private directories. Each command installs with `--nix` into one fresh linked checkout, then uses `--tracked` on a second with the network denied. The order balances against the archive, patch and edit phase, with each command first in 24 pairs. Each of the 192 installs must match the recorded plan, derivation, root, closure and live Node behavior. The script checks each full proof for equality within the pair. A separate direct Nix evaluation checks every target outside the timer. The [record](replay.json) carries both executables, the original target digest, a digest of the common proof, elapsed time, child CPU and build counts. The archived replay recorded zero builds. A warm replay cannot establish cold build performance.

| Operation on original non-peer targets | Measured build median | Peer-aware median | Median paired ratio | Range | Peer-aware wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| First admission in fresh private state | 376.60 ms | 374.28 ms | 1.003× | 0.72–1.14× | 26/48 |
| Tracked reuse in a new checkout | 41.84 ms | 41.88 ms | 1.004× | 0.87–1.23× | 27/48 |

The host's one-minute load was 3.3 at the start and 3.0 at the end. The differences were small compared with the spread. The table does not support a speedup or a general guarantee of equal performance.

## Linux checks

The isolated guest matched all 59 staged inputs at `420e7e6`, including the Mac target record. The later collection control at `6ba6309` ran only on the Mac. Its final executable roots were `/nix/store/r1b0m3zgj6k3f1si2rql60hx37h5nfaw-clot-portable` and `/nix/store/gqjjmm2phswamjgiy9dhjf5man9dfyzi-clot-zones`. The host supplied local storage, Git and libseccomp. The guest used a private Nix store, a dedicated filesystem namespace and [a socket-denial wrapper](../../portable/test/no_network.py) around the process tree. Inside that environment these commands exercised the packaged Linux entry points after staging. `/fixture` held the pinned two JSON files and public archives. `pins/darwin.lock` was the Mac-only experimental result. The tests used the pinned Node and Python on PATH.

```sh
nix build --offline --no-substitute --max-jobs 2 --cores 2 --out-link pack -f portable/default.nix clot
nix build --offline --no-substitute --max-jobs 2 --cores 2 --out-link zones-pack -f portable/zones/default.nix clot
python3 -B portable/test/differential.py pack/share/clot/select /fixture portable/policy.json
python3 -B portable/test/qualify.py pack/bin/clot /fixture --other pins/darwin.lock > result.json
python3 -B -c 'import json,pathlib; pathlib.Path("pins/both.lock").write_text(json.load(open("result.json"))["lock"])'
python3 -B portable/test/negatives.py pack/bin/clot /fixture pins/both.lock
python3 -B portable/test/interruption.py pack/bin/clot /fixture
python3 -B portable/test/batch.py pack/bin/clot /fixture
mkdir -p oracles
python3 -B portable/test/peer_context.py zones-pack/bin/clot-zones > peers.json
python3 -B portable/test/zones_reference.py "$PWD/oracles"
python3 -B portable/test/zones.py zones-pack/bin/clot-zones
python3 -B portable/test/matrix.py zones-pack/bin/clot-zones
python3 -B portable/test/retention.py zones-pack/bin/clot-zones
python3 -B portable/test/preflight.py pack/bin/clot zones-pack/bin/clot-zones /fixture
python3 -B portable/test/admission.py pack/bin/clot zones-pack/bin/clot-zones /fixture
```

A separate scratch copy exercised the Linux compiler in the same outer sandbox. It used the same four Blood commands as the Mac gate for checking and testing, followed by the fault and replay checks.

```sh
tools=$(nix build --offline --no-substitute --no-link --print-out-paths -f portable/default.nix tools)
export PATH="$tools/bin:$PATH" BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
export BLOOD_CACHE_DIR=$(mktemp -d)
trialdir=$(mktemp -d)
cp -R portable/src portable/workspace.blood "$trialdir/"
(
  set -eu
  cd "$trialdir"
  blood --version
  blood load --stage-only .
  blood check src
  blood lint src
  blood test --engine vm src
  blood test --engine vm --seeds 0:128 src
)
python3 -B portable/test/boundary.py
```

## What the timers count

* The trials ran serially. Each new arm starts a real CLI under a macOS sandbox. Timing includes process startup, checks, work, output and exit. The cohort also includes the dispatch loop and receipt parsing. Preparing Git checkouts, writing the existing companion, oracle setup, subsequent proof and Node invocations and cleanup are outside the timer.
* [Public trial](../../portable/test/trials.py) rotates four arms and reverses order in every second round. All Clot arms see a registered immutable generation. Full repeats Nix evaluation and verification. Local and locked activation use a prior matching receipt. The extra full admission in a new private directory per round accounts for initial setup. npm ci materializes new files, even on repeat. It has a primed native cache. Both routes deliver the tested Node contract and perform different work.
* [Cohort](../../portable/test/cohort.py) rotates all six permutations of three methods. Every group starts with a new private directory. Its first checkout realizes, verifies and registers the existing tree. The other 99 invoke activation separately or in one batch. The third method includes a preexisting single-target record. Each group checks the contents once per immutable generation, verifies the exact hard link and observed Node result in every checkout, then makes full proofs for the first and last.
* [Sixteen worktrees](../../portable/test/with_npm.py) pays for the first checkout in all three methods. It runs scripts-off npm ci in 16 separate linked checkouts, one admission plus 15 separate activations, or one admission plus a batch of 15. All six orders ran. npm starts with verified archives in its native cache. Clot uses the same upstream inputs, existing Nix objects and initially empty private state. No Clot companion participates. Each group holds all 16 trees live until validation finishes. Each distinct payload and all 288 transforms are checked. The native install produces independent writable trees, Clot links a shared read-only generation. This measures time to the tested behavior. It does not compare identical filesystem operations.
* The zone trial alternates which side builds first. Admission and the relevant edit incur unequal build costs, so the report separates novel outputs from existing outputs. The other four phases pair equivalent inputs and equal physical proofs for the two strategies. The harness counts the Nix 2.36 build log records and fails on any unexpected number. It also checks a direct Nix evaluation for each new target. A new patch is cold for the dependency graph only. Compiler, tools and npm cache are warm.
* Ratios are paired within each round and case. The summary reports the median of the ratios, plus min and max. A ratio of arm medians is usually different. This is one busy Mac, with no CPU pinning or cache flush. For the serial release, one-minute load at cohort start/end was 8.8/15.4, at public start/end 14.5/10.6 and at zones start/end 10.6/13.3. One-minute load at the start/end of each later comparison was 2.7/3.1 for first admission, 3.9/21.6 for the large group, 21.6/22.8 for the public project, 22.8/24.0 for zones and 23.1/14.9 for 16 worktrees. A mid-run one-minute load reading after the eleventh group in the later 100-worktree trial reached 23.94. That group took 2.339 seconds with the companion. The full sample remains in the comparison. For the newer timers child CPU omits daemon work. Separate Python instrumentation adds overhead and records nested spans, so those totals cannot be added to the benchmark.
* Timers stop on the first failed command or mismatch. Archive creation requires the entire run to succeed. Recorded trials saw zero errors. Earlier development trials were discarded after fixes and repackaging. All measured orderings of each accepted trial are included.

[The offline checker](../../portable/test/results.py) reconciles the six baseline cases against [the historical inventory](../daemon.json), validates recorded reference graphs, verifies the two-target reconstruction, recomputes within-round statistics and demands that nine deliberately altered reports fail, including a first admission for the wrong root, a missing integrity check, an omitted transform, a swapped peer and a stale replay target. It is a consistency check of local measurements, with no signature or independent attestation.

## Sixteen worktrees on the normal daemon

Six fixed orderings put each method first, middle and last twice. Dividing npm ci time by batch time in each pair gave 21.53×, 22.49×, 25.46×, 11.64×, 12.10× and 24.09× in run order. All six reached 10×. The three methods used 16, 16 and two timed commands respectively. Every Clot method paid for a full initial admission.

| Method | Median ms when first | Middle | Last | Median child CPU ms |
| --- | ---: | ---: | ---: | ---: |
| npm ci | 15562.2 | 10549.2 | 9217.5 | 15237.2 |
| Individual Clot | 1346.3 | 1433.9 | 1338.4 | 1103.4 |
| Clot batch | 509.5 | 595.5 | 694.6 | 451.5 |

The position cells contain just two observations each. CPU time covers children only. The figures omit work performed by the Nix daemon. Sandbox policies also differ. The npm wrapper blocks network and restricts user-directory access. Full admission permits the local daemon socket. Activation denies networking. All timed methods start a sandbox for each command.

After the comparisons we launched `/usr/bin/true` under the same three wrappers, followed by an empty Node or Python command. The npm, full admission and activation wrappers alone took 13.7 / 11.4 / 11.8 ms median. With their interpreters they took 68.0 / 19.1 / 21.8 ms. These diagnostic runs remain separate. No time was subtracted.

## Recheck the measured objects

`./check --portable-results --live` queries only the archived Apple Silicon targets on this Mac's normal daemon. [The live check](../../portable/test/live_archive.py) walks references from each target, recomputes its physical plan hash and closure digest from Nix metadata, checks the derivation map in reverse and runs Nix content and trust verification on the named paths. It also follows the five reader recipes back to the shared verified source and checks each provider. This matched 56 stored plans and their closures, with 235 runtime objects and one build-only reader source verified on the original Mac. It neither builds nor registers roots. If local collection has removed a result, this command will fail. The archived statistics remain readable. `./check --paths` does the independent check for the earlier three-format measurements.
