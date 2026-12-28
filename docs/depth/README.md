# Reproducing the Floating UI study

[Read the study](study.md) or [inspect every series](timings.md). The measurements used local commit `5e82365d1330e720bb98b869b3dc07b657503ca5` on an Apple silicon Mac with the normal Nix daemon. The current branch adds stronger diagnostic checks and the report commands. For a new run, use one clean revision in a separate checkout. The daemon tests keep their own Git repositories under `.lab/depth/`. The private stores run under temporary `zone-gc-depth-*.noindex` directories in the checkout.

For the retained run, stay in the checkout with the evidence. No downloads are required.

```sh
./check --depth-results
./check --depth-results --faults
./check --depth-results --branch mixed-100 edit-004
./check --depth-results --kept all
./check --depth-results --html
./check --depth-results --json
```

The single-branch command reads the real links, runs both installed CLIs, and compares the branch to its pnpm result. The summary compares SHA-256 hashes of the compact, sorted JSON receipts with [the measured catalog](receipts.json). Artifact equality uses the original file bytes. Open `.lab/depth/review.html` to inspect the numbers, change the workload and compare a branch’s compilation paths with its base. The HTML uses no external resources. The raw JSON, linked checkouts, private test tools and command transcripts are excluded from Git. Git contains only the receipt digests and the written results. A fresh checkout needs a new run to reconstruct the interactive report. In this checkout, `.audit/depth/` holds the command lines, outputs and exit codes for the original runs.

`--kept all` takes longer because it rechecks the real CLI proofs, compiler inputs, Git origins, store closures, output bytes, live and frozen type signatures, and Node resolution. Choose `leaf-100`, `mixed-100`, `types-100`, `mixed-100-uneven`, `leaf-20-uneven` or `all`. The retained paths are local to the original checkout. Moving those checkouts requires fresh admission.

## Fresh run

Use the repository’s pinned toolchain and the package archives named in [depth_fixture.py](../../portable/test/depth_fixture.py). The `./check` bootstrap and public preparation step need access to the pinned Nix, GitHub and npm artifacts. The bootstrap creates ignored tools under `.clot/` and copies Blood’s pinned YAML package into `pkg/`. The measurements use the prepared local inputs. Do not point the fixture at a personal registry or add lifecycle scripts.

```sh
set -eu
export BLOOD_CACHE_DIR="$(mktemp -d /tmp/clot-depth.XXXXXXXX)"
./check
./check --depth fetch
./check --depth check

./check --depth native leaf 20 --uneven
./check --depth qualify leaf 20 --uneven --keep
./check --depth profile leaf 20 --uneven --control cost

for change in mixed leaf types; do
  ./check --depth native "$change" 100
  ./check --depth qualify "$change" 100 --keep
done
./check --depth native mixed 100 --uneven
./check --depth qualify mixed 100 --uneven --keep
```

Stop on the first failure. The real measurements use the same clean source and the same tools for each arm. Run each sequence serially without competing benchmarks. Preparation, setup of the linked Git worktrees, source edits, reference builds and postchecks sit outside the timer. The seed and edit timers each cover one frozen `install-many --nix` invocation. That includes importing the lock, planning, checking the inputs, invoking Nix, verifying the outputs, admitting the targets and publishing the links.

```sh
set -eu
clot_depth_pair() {
  ./check --depth profile "$@"
  ./check --depth pairs "$@"
}
./check --depth pairs leaf 20 --uneven --control cost
for change in mixed leaf types; do
  clot_depth_pair "$change" 100
done
clot_depth_pair mixed 100 --uneven
clot_depth_pair mixed 100 --control source
clot_depth_pair types 100 --control source
clot_depth_pair mixed 100 --uneven --control source
clot_depth_pair mixed 100 --jobs 8
clot_depth_pair types 100 --jobs 8
clot_depth_pair mixed 100 --uneven --jobs 8
clot_depth_pair leaf 100 --jobs 8

./check --depth pairs leaf 20 --uneven --control cost --reverse
./check --depth pairs mixed 100 --reverse
./check --depth pairs leaf 100 --reverse
./check --depth pairs types 100 --reverse
./check --depth pairs mixed 100 --uneven --reverse
./check --depth pairs types 100 --control source --reverse
./check --depth pairs mixed 100 --jobs 8 --reverse
./check --depth pairs types 100 --jobs 8 --reverse

./check --depth-results --fresh
./check --depth-results --fresh --faults
./check --depth-results --fresh --kept all
./check --depth-results --fresh --html
```

For a repeat with reversed first order, add `--reverse` to a `pairs` command. Repeats have separate receipts and do not replace the original series. `--fresh` skips only the recorded digest catalog. The internal checks on measurements and identities still apply. The summary alone checks recorded relationships. Use `--fresh --kept all` to compare those records with the actual files, Nix paths and per-checkout bindings.

## Small end-to-end check

After the bootstrap, `fetch` and `check` steps above, this shorter sequence tests the pnpm oracle, both Clot modes, an instrumented pair and six alternating private-store pairs. It needs a clean checkout. It does not contribute to the 100-worktree results.

```sh
set -eu
./check --depth native types 4
./check --depth qualify types 4
./check --depth native leaf 4 --uneven
./check --depth qualify leaf 4 --uneven
./check --depth profile leaf 4 --uneven --control cost
./check --depth pairs leaf 4 --uneven --control cost
```

The `types 4` case checks a deliberately stale native type and temporarily replaces a live declaration with a sibling’s file in newly created checkouts. The retained review keeps the original files intact and compares a branch to its sibling’s expected type instead.

The harness refuses to overwrite scaled or timed receipts. It binds the native, daemon, trace and timing stages to the same Git revision. Start again in a separate checkout when switching revisions.

## Boundaries

The native reference primes a temporary pnpm store from a loopback registry of verified public archives. All subsequent reference installs use `--offline --frozen-lockfile --ignore-scripts --ignore-pnpmfile`. The upstream production filter adds `--prod --filter-prod @floating-ui/dom...`. pnpm selects three of the five present workspace projects. The comparison replaces the upstream release build with the same strict Node16 project-reference profile on both sides.

The Mac daemon run uses the installed Clot binaries. The direct binary is at `.lab/depth/tools/clot/bin/clot`. The opt-in binary is at `.lab/depth/tools/layered/bin/clot`. Warm replays require the exact same targets, unchanged links, successful exits and zero builds. The private stores use a guarded local driver with pinned host tools outside each store, an absolute store path that stays fixed across arms, and substitutions disabled. The disposable local driver changes the absolute store assertion in the unpacker and strips the host tool store context. These are empty output stores with prepared inputs and warm system caches. Only the isolated lifetime and interruption tests request collection. The test stores never substitute outputs or call a remote builder.

`profile` traces compiler CPU and elapsed time in a separate pair. Each compiler event must match a unique realized output and its derivation. The timed runs omit instrumentation and reconcile each logged build with the new store outputs. `--control source` hashes each consumer’s reachable provider sources into a private copy of the layered expression. The cost control adds this key to just one synthetic terminal. Every affected derivation must contain the independently calculated key. No control changes the CLI default or upstream lock.
