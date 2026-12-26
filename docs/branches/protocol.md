# Reproduce the divergent worktree test

Use an Apple Silicon Mac, Git, and the local Nix 2.36 daemon for the live tests. The [results](../branches.md) describe the two apps and the limits of the comparison. Run one check at a time in a clean personal Clot checkout.

## Check the recorded results

Use Python 3.10 or newer. The first three commands need no Nix store or network.

```sh
./check --branches-results
./check --branches-results --html
python3 -B portable/test/branch_controls.py
```

Open `.lab/portable/branches-review.html`. Select 001, 002 and 003 to compare an Orders edit, a Report edit and a change to both locks.

The [record checker](../../portable/test/branch_records.py) rebuilds the expected changes and reference edges for every checkout. It recalculates the commits from the recorded tree IDs, the 26 input observations, both Node results and the digest over installed file inventories. The file check uses the [original npm file hashes](../portable/proofs.json) and [ten added inventories](payloads.json). It also checks the owner and archive identity in every registry output name against the [base pins](../unified/unified-aarch64-darwin.json) and [new pins](../../portable/test/ts_releases.json). It recomputes the closure hash from the recorded paths, NAR hashes and references. The [timing checker](../../portable/test/branch_stats.py) checks the trial order, input digests, expected receipts, call counts and sampled worktrees before calculating paired ratios. It rejects single calls with conflicting durations and total CPU time beyond the recorded cores' capacity, allowing one millisecond for the timer boundaries. The controls exercise 48 corrupt records. These checks detect inconsistent evidence. They cannot authenticate the recording.

On the original Mac, check the surviving outputs and derivations.

```sh
./check --branches-results --live
```

The command reads all 101 stored plans and checks each output against its derivation. It compares NAR hashes and references, then asks Nix to verify the store objects. It does not rebuild or check a particular worktree link.

## Build the two apps

Run the first command once to fetch the pinned public inputs and tools. The remaining steps run offline. Only `--twins-gc` runs collection here, in disposable stores. The controls also compare the SHA-512 and file inventory of each public archive to the pinned inputs.

```sh
./check --twins-fetch
./check --twins
./check --twins-gc
python3 -B portable/test/branch_controls.py --archives
```

Orders starts with the original Restate lock. The [fixture generator](../../portable/test/two_apps.py) asks npm to write the lock for Report from a subset of those packages. It then gives npm each candidate transitive pin and requires npm to preserve it. The reference uses `npm ci --offline --ignore-scripts --no-audit --no-fund --include=dev --include=optional` in six sibling projects per case. The [Node checks](../../portable/test/two_apps.cjs) load the peers and run the two synthetic TypeScript examples after checking installed files. The fixture never runs template or dependency lifecycle scripts.

## Inspect a live change

Keep two linked worktrees and their base for inspection. The command prints `Keeping` and the path to the synthetic repository, worktrees, and private state.

```sh
./check --branches --size 2 --keep > .lab/portable/inspect-two.json
```

Set `h` to that absolute path. The commands also work after a run with `--size 100 --keep`.

```sh
(
	set -eu
	h=/absolute/path/from/Keeping
	cli="$PWD/.lab/portable/check-tools/clot/bin/clot"
	mirror="$PWD/.lab/portable/fixture/mirror"
	export CLOT_ROOTS="$h/roots"
	"$cli" install-many --mirror "$mirror" "$h"/edit-*/app
	cd "$h/edit-001/app"
	"$cli" why get-tsconfig
	"$cli" diff main
	"$cli" proof
)
```

Expect two chains through `tsx`, five changed paths, 27 reused paths and a live proof. Give `diff` the exact name of a local branch with a linked worktree. Both projects need a current verified install. The comparison includes local edits to the checked dependency inputs. To specify directories, run `clot diff PROJECT BASE_PROJECT`.

Keep `CLOT_ROOTS` private with mode `0700` and outside the projects. Use the worktrees' volume and keep the absolute path stable. Each active link shares an inode with its registered anchor. Copying the link breaks this relationship.

- To force a full check, use `install-many --nix --mirror DIR PROJECT PROJECT...`. A new CLI store path requires admission again.
- To check retained roots without a mirror, omit `--mirror DIR`. A checkout that needs an unavailable archive will fail.
- If an interruption leaves some worktrees installed, rerun the group.
- After retiring the demo checkouts, use `clot prune` with the same `CLOT_ROOTS` to drop unused registrations. It never collects the Nix store.

## Recheck all 100 retained worktrees

Use this example after `./check --branches --size 100 --keep` on the same CLI release. Set `h` to the new directory. All 100 inputs must still match their admissions. The example hides the Nix commands and expects `100 unchanged checkouts`.

```sh
(
	set -eu
	h=/absolute/path/from/Keeping
	export CLOT_ROOTS="$h/roots"
	python3 - "$PWD/.lab/portable/check-tools/clot/bin/clot" "$h"/edit-*/app <<'PY'
from concurrent.futures import ThreadPoolExecutor
import json, os, subprocess, sys

cli, *paths = sys.argv[1:]
assert len(paths) == 100
groups = 12

def check(i):
    part = paths[i * len(paths) // groups:(i + 1) * len(paths) // groups]
    raw = subprocess.check_output([cli, "install-many", *part], env=dict(os.environ, PATH="/no-nix"))
    rows = json.loads(raw)["installs"]
    assert len(rows) == len(part) and all(r["route"] == "tracked" and not r["changed"] for r in rows)
    return len(rows)

with ThreadPoolExecutor(max_workers=groups) as pool:
    print(sum(pool.map(check, range(groups))), "unchanged checkouts")
PY
)
```

The caller splits the paths into twelve groups of eight or nine. Each group takes shared access to the same private roots directory. A new admission needs exclusive access. For new inputs, use one `install-many` with the mirror instead.

## Repeat the paired measurements

Use the same pinned inputs for every command. Leave the store populated after qualification. These runs use temporary worktrees and write ten JSON files. The full test makes thousands of CLI calls. The last build comparison uses two fresh disposable stores in succession at the same path.

```sh
(
	set -eu
	run=$(mktemp -d "$PWD/.lab/portable/trials.XXXXXXXX")
	printf 'Saving results under %s\n' "$run"
	for n in 2 16 100
	do
		./check --branches --size "$n" > "$run/$n.json"
	done
	./check --branches-bench --size 16 --against "$run/16.json" --rounds 6 --tune > "$run/tuning.json"
	workers=$(./check --branches-results --input "$run" --workers)
	./check --branches-bench --size 100 --against "$run/100.json" --profile > "$run/profile.json"
	for n in 2 16 100
	do
		./check --branches-bench --size "$n" --against "$run/$n.json" --rounds 6 --workers "$workers" > "$run/trials-$n.json"
	done
	./check --branches-results --input "$run" --primary-only
	./check --branches-bench --size 100 --against "$run/100.json" --rounds 6 --retained > "$run/retained.json"
	./check --branches-builds --against "$run/100.json" > "$run/builds.json"
	./check --branches-results --input "$run" --live
)
```

Keep the checkout at the same clean commit throughout the run. The [qualification](../../portable/test/branches.py) creates a new Git repository with deterministic commits. Each [timed run](../../portable/test/branch_bench.py) starts in a fresh repository with the same commits and frozen inputs. A failed command or a mismatch stops the run before it writes JSON. Keep stderr for diagnosis.

Use `--primary-only` to check the first eight files without the retained and empty-store comparisons. To keep the full numeric summary, replace `--live` with `--json` in the last command.

For the earlier one-producer study and the npm, pnpm and Bun controls, follow [the combined compiler protocol](../unified/protocol.md).
