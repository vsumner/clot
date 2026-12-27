# When TypeScript compilation reuse pays off

**Keep declaration-based reuse for batches where edits often preserve a shared dependency’s types.** In 100 mixed worktrees with seven consumers, Clot saved **140 compilations**. Median time to install those edits fell from **61.76 s to 47.87 s**. It won all six pairs and all six repeats. When A’s return type changed on every branch, it saved zero compilations. Checking already retained worktrees took about the same time.

I held the installer fixed and changed only what invalidates a compilation. On this Mac, with four Nix jobs and a shared initial build, the first repeatable saving of at least 5% took **two stable edits out of twenty with four or seven consumers**, or **three with one or two**. That is a local decision rule for this fixture. I would keep the existing limit and avoid an automatic switch based on consumer count.

```sh
./check --fan-results --faults
./check --fan-results --html
```

Open `.lab/portable/fanout-review.html`. The offline view lets you select a workload, inspect individual pairs and compare real Git branches with a shared compilation. The [measurements](fanout/commands.txt) compare two versions of Clot. pnpm supplied independent reference builds.

## One compilation, different code at runtime

The [public workspace](https://github.com/HaasStefan/my-pnpm-workspace/tree/ee8b2ed9e0a24ad0243947f42cefdd423743980c) has a producer A and one consumer B. The [fixture](../portable/test/fan_cases.py) keeps the original one-consumer project and widens it to two, four or seven consumers. C through H are controlled copies of B that return A’s result. Each has its own package name, two source files and a pnpm importer. The wider projects use derived pnpm v9 locks. Lock bytes stay fixed across all branches of a given width. The live and frozen planners both refused a ninth member.

The [split installer](declaration-reuse.md#how-the-boundary-works) builds A, reads its complete verified declarations and compiles consumers against them. It binds the actual A separately in each frozen tree. Here are two of the [seven-consumer mixed branches](fanout/mixed-7x100.json). These are Nix store hash prefixes.

| Branch | B compilation | H compilation | Runtime A | Frozen tree | A printed |
| --- | --- | --- | --- | --- | --- |
| `edit-003` | `ny8n6ywk` | `4qg8558x` | `gv1la6x5` | `q8b0d914` | `edit-003` |
| `edit-008` | `ny8n6ywk` | `4qg8558x` | `6b91adhr` | `l93s9zg8` | `edit-008` |

H’s compilation appears in 40 frozen trees bound to 21 different A outputs. Twenty branches changed only B, so even the original builder kept C through H. The other twenty changed A’s message and preserved its declarations. Those edits explain all 140 additional hits across B through H.

| Seven consumers × 100 branches | Mixed edits | Type-only edits |
| --- | ---: | ---: |
| Consumer outputs identical to the seed, maps included | 420 | 0 |
| Direct compilations kept | 120 | 0 |
| Split compilations kept | 260 | 0 |
| New consumer builds, direct → split | 580 → 440 | 700 → 700 |
| All new Nix builds, direct → split | 760 → 621 | 900 → 901 |
| Generated files matched per view | 6,480 | 6,400 |
| Declarations matched per view | 1,620 | 1,600 |

The split rebuilt 160 consumers whose files turned out identical. In 140 cases A added an unused exported type. In 20, B ignored A’s changed return value. **Equal output bytes alone cannot justify skipping the check.** In a [separate test](../portable/test/fan_failure.py), a new required parameter left all 16 JavaScript files and all 56 consumer artifacts byte-identical. The pnpm build and Clot’s Nix build both diagnosed all seven missing arguments with TS2554. Clot refused stale admission, preserved the previous frozen tree and verified it again after the source was restored.

## Where the savings start

Each [20-worktree sweep](../portable/test/fan_cases.py) changes A’s message on every branch. All consumers forward the result. The number of branches with unchanged A declarations varies while the JavaScript for each branch stays fixed. With `k` consumers and `h` unchanged declaration sets, the original builder performed `20 × (k + 2)` builds. The split saved `k × h` compilations and built one additional temporary index. A stable edit means all of A’s emitted declaration paths and bytes stayed unchanged. Setup also costs an extra index.

To isolate the compilation key, the [control](../portable/test/fan_control.py) uses the same split installer on both sides. One arm additionally hashes A’s complete source packet into each consumer derivation. Each actual derivation was checked for this input. The control adds no producer store edge. Both arms still build both stages and bind the runtime separately. Hashing, paths and scheduling can still affect the difference.

| Stable edits | 1 consumer | 2 consumers | 4 consumers | 7 consumers |
| ---: | ---: | ---: | ---: | ---: |
| 0 / 20 | 1.4% | −0.8% | 0.5% | 0.1% |
| 1 / 20 | 0.7% | 2.0% | 3.3% / 7.0% | 3.8% / 3.8% |
| 2 / 20 | 3.6% / 4.4% | 4.982% / 4.960% | **6.9% / 6.7%** | **7.7% / 8.0%** |
| 3 / 20 | **5.3% / 6.7%** | **8.1% / 7.9%** | 10.0% / 10.1% | 11.5% / 9.1% |
| 4 / 20 | 7.1% / 8.1% | 10.1% | 13.6% | 15.6% |

Bold marks the first repeatable win at each width. Each cell gives the median percentage of edit time saved in the first series and, where available, the repeat with the opposite starting order. A material result requires at least 5% median paired savings and five of six pairs faster. Apply the same rule to slowdowns. Both series must agree where repeated. This practical threshold was set before timing. It is not a statistical confidence bound.

One stable edit with four consumers illustrates the uncertainty. Both series won every pair, but the medians of 3.3% and 7.0% disagreed under the rule. With two consumers, two stable edits won all twelve pairs but fell just short at 4.982% and 4.960%. At seven consumers, two stable edits saved 7.7% and 8.0% while skipping fourteen compilations. One of the first six pairs was slower. Counting the seed still yielded 6.9% and 7.1% savings. With a single consumer, three stable edits saved only 4.3% including setup in the first round and 5.4% in the repeat.

Comparing **complete installers** changes the answer. At four jobs the first passing points were 3/20 for one consumer, 2/20 for two, and 1/20 for four or seven. The 2/20 results for four and seven consumers were inconclusive. Only four of six original pairs won in each case. Repeat savings were 9.3% and 11.4%. One-minute load reached 48.5 on 18 cores during the seven-consumer 2/20 run and peaked at 52.2 during the sweep. All samples remain in the report. At seven consumers with every edit preserving declarations, the repeat fell from 13.61 s to 3.08 s.

At **eight jobs**, the seven-consumer comparison needed more reuse. Two stable edits won all twelve pairs but straddled the threshold at 5.185% and 4.966%. Three saved 6.0% and 5.7%, yet the second series won only four pairs. Four stable edits cleared the rule twice at 13.1% and 10.4%. At the same four stable edits, the split was 4.1% slower with one consumer, 0.4% slower with two and 6.9% faster with four in single series. CPU savings can coexist with a slower batch when more jobs can overlap.

## Both 100-worktree benchmarks

Each mixed run has twenty edits of each kind. They change A’s return value, edit B alone, change only A’s implementation, add an exported type, or add a nested A module while also changing B. In the type-only runs B also forwards the result. Only A’s return annotation varies. At seven consumers, all 16 JavaScript files remain identical on every branch. Eight of sixteen declaration files change per branch, covering A’s result and the return types of all seven consumers. That gives 700 changed consumer declarations. Source maps can also change.

| Consumers | Mixed builds of consumers | Mixed time saved, first / repeat | Type-only builds of consumers | Type-only time saved, first / repeat |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 100 → 80 | 11.24% / 10.37% | 100 → 100 | 1.85% / 1.62% |
| 2 | 180 → 140 | 11.00% / 15.11% | 200 → 200 | −0.28% / 3.25% |
| 4 | 340 → 260 | 19.82% / 19.64% | 400 → 400 | 5.13% / 5.37% |
| 7 | 580 → 440 | 21.67% / 22.99% | 700 → 700 | 5.12% / 5.37% |

All 48 mixed pairs at four jobs favored the split. Wall savings are the median of the six differences or percentage reductions calculated within each pair before rounding. CPU percentages compare the two arms’ median CPU times.

| Seven consumers, four jobs | Direct seconds, median (range) | Split seconds, median (range) | Paired seconds saved, median (range) |
| --- | ---: | ---: | ---: |
| [Mixed](fanout/mixed-7x100.json) | 61.76 (60.17–62.37) | 47.87 (46.38–52.16) | 13.26 (10.21–14.41) |
| [Mixed repeat](fanout/repeat/mixed-7x100.json) | 55.54 (55.34–55.72) | 42.78 (42.51–43.53) | 12.77 (12.04–12.94) |
| [Types](fanout/types-7x100.json) | 71.12 (70.71–71.60) | 67.52 (65.57–68.06) | 3.65 (2.97–5.66) |
| [Types repeat](fanout/repeat/types-7x100.json) | 66.43 (66.07–66.53) | 62.73 (61.38–63.34) | 3.56 (3.11–5.04) |

The initial mixed install cost 2.22 s direct and 2.32 s split. Including that setup, the split saved 20.7% and 22.0% across the two mixed series. Median edit CPU time fell 15.5% and 16.1%. In the type-only series CPU time **rose** 3.9% and 5.4% despite shorter wall time. At eight jobs mixed edits took 32.58 s versus 26.93 s, saving 17.2%. Type-only took 37.94 s versus 38.23 s, losing 0.8%.

**Changing only the key** saved [18.9% on mixed edits](fanout/source/mixed-7x100.json) at four jobs. The source-sensitive arm took 52.16 s (51.10–52.68) and the declaration arm took 42.37 s (41.83–42.55). All six pairs improved by 9.27–10.32 s, with median savings of 9.85 s. Including the initial install still saved 18.1%. Median CPU time fell 20.9%.

In the [type-only control](fanout/source/types-7x100.json), the same two keys took 62.65 s (61.96–63.17) and 62.75 s (61.83–65.55). The median paired change was a 0.15% slowdown. Both arms built 901 outputs. The four-job type-only advantage in the full installer comparison therefore cannot be attributed to compilation reuse.

In a separate mixed profile, Nix build calls accounted for 52.76 of 60.86 s direct and 39.38 of 48.55 s split. Blood selection took 29 and 33 ms. The next test I would run is a second public workspace with a deeper dependency chain and uneven consumer costs. Measure which consumer compilations dominate Nix time before narrowing the declaration inputs.

## What the normal Mac daemon retained

All 1,600 edited frozen roots were distinct across the two engines, four widths and two workloads. The one-consumer runs reproduced all 400 earlier targets exactly. Widening preserved A, the TypeScript compiler and every existing consumer compilation. Both engines shared the same A and compiler paths. Their different runtime recipes produced different frozen roots.

All 384 unchanged replay batches on the normal daemon preserved their exact targets with zero builds, changes or errors. Median times below cover 100 worktrees at seven consumers. The first install on this populated store could reuse earlier outputs, so it has no comparative ranking.

| Unchanged workload | Retained live, ms | Retained frozen, ms | Full frozen Nix check, ms |
| --- | ---: | ---: | ---: |
| Mixed, direct → split | 1,279 → 1,284 | 704 → 712 | 2,841 → 3,043 |
| Type only, direct → split | 1,278 → 1,281 | 703 → 706 | 2,890 → 3,081 |

Across both seven-consumer cohorts, counting the common compiler and live tree once, the held output count fell from 1,669 to 1,530. Serialized Nix archive size rose 6.3% from 39,323,104 to 41,798,112 bytes. Each runtime tree contains consumer files and holds a reference to the reusable compilation. Physical disk use can differ. No normal-store collection ran.

## How to check the result

- [pnpm 12.9.0](../portable/test/ts_fixture.py) used a disposable loopback registry primed with the pinned TypeScript 5.8.3 archive. Each reference ran offline with a frozen lock, scripts and pnpmfile disabled, then invoked `tsc --build --force` directly. Live Clot views ran incremental TypeScript. Frozen builds went through Clot and Nix.
- The [independent probe](../portable/test/fan_probe.mjs) checked declaration origins, inferred types, intentional assignment errors, actual Node 26.15.1 ESM resolution, values and messages. It loaded every consumer in both orders. The consumers inherit an upstream missing `index.js`. The probe confirms that failure and explicitly loads `dist/index.js`. A resolves through its real package name.
- [Daemon checks](../portable/test/fan_daemon.py) compared live and frozen output hashes with pnpm and verified that the first edit left 99 sibling views and every earlier frozen snapshot unchanged. The two widest workloads had 17,700 private writable files per engine. Stale proof failed on every edit. At each width we deliberately crossed the last consumer’s workspace link on the first type-only branch, then separately substituted a same-length declaration from the second branch. Both faults were detected. The [path checks](../portable/test/fan_paths.py) matched emitted file hashes against pnpm after each timed batch. On the daemon they also inspected compiler packets, Nix inputs, roots and references.
- The [timer](../portable/test/fan_pairs.py) ran `clot install-many --frozen --nix --mirror …` after a common seed. It included admission, realization, verification, roots and publication. Git checkout, edits, reference builds, profiling and independent probes ran outside the measured intervals. The Nix database agreed with the build log. Six alternating pairs used three starts per arm. Repeats reversed the first arm. CPU time comes from child processes.
- Each arm used an empty private local store at the same pathname within a series. The [test harness](../portable/test/isolated.py) disables sandboxing only there, with pinned host tools, local archives, no substitutes and no import from derivation. Host caches remain warm. These are local build times on one 18-core Apple Silicon Mac running Nix 2.36.0. They do not predict remote acquisition or a cold machine.
- One mixed two-consumer attempt stopped during Git setup of `edit-070`. Git failed to read its tree after one unpaired direct run. The full series restarted from scratch at the same revision. A stress check also found temporary pack index errors. Disabling automatic Git maintenance only in the disposable fixture repositories removed the repacks in five reconstructions while preserving every branch digest. This mitigated the failure. Its cause remains unconfirmed. All 400 kept tips and trees passed `git fsck`. The later harness at `bbde40b` also ran this integrity check after each timed batch. Earlier sweep repeats at `3310951` predate that check.
- The [existing TypeScript limits](typescript.md#limits) apply. Blood 0.0.23 is pre-alpha. The measurements cover one public workspace and controlled variants on macOS. They do not establish general pnpm compatibility, Linux behavior, lifecycle script support or a production policy.

## Reproduce on Apple Silicon

For offline review, use Python 3.10 or newer and the two `--fan-results` commands above. The `--faults` flag checks the reviewer against 23 deliberately corrupted records. Use `./check --fan-results --json` for medians, full ranges, paired differences, CPU, load and decision outcomes. Run `./check --ts` for the actual seven-consumer type failure.

The [277 recorded commands](fanout/commands.txt) include 77 native controls, eight normal-daemon qualifications, 79 profiled pairs and 113 timed series of six pairs. Across 678 accepted pairs, the edited batches checked 46,320 worktrees counting repeats and realized 254,400 new Nix outputs. All installs in these completed pairs exited successfully. The reviewer checks the 277 saved invocation digests, pnpm expectations, pairs, repeats, controls, widening and daemon evidence. The digest comparison catches accidental changes and relies on the local Git history for provenance.

To rerun, start with a separate clean checkout. Follow the [tool and public fixture setup](typescript.md#reproduce-on-apple-silicon) through `./check --ts-gc` and prepare the [original pinned CLI](declaration-reuse.md#reproduce). The two Clot revisions are `3a17d54723bec14b0519a7c6620ebcbebaf57827` and `2cf6e74a7e6d27d288dc377f60b8eba3440d18a9`. A short example of a primary measurement follows.

```sh
./check --ts-fanout native sweep --width 7 --size 20 --stable 2
./check --ts-fanout profile sweep --width 7 --size 20 --stable 2
./check --ts-fanout pairs sweep --width 7 --size 20 --stable 2
./check --ts-fanout pairs --reverse sweep --width 7 --size 20 --stable 2
```

The [full command sequence](fanout/commands.txt) takes several hours. Run it serially with `sh -e docs/fanout/commands.txt` on the prepared checkout. It writes new measurements in `.lab/portable/fanout` and keeps two groups of 200 linked worktrees. The original primary harness was `3310951`. The repeat and source-key harness was `bbde40b`. Today’s harness includes the Git mitigation for both. After the full sequence, verify the new measurements with `./check --fan-results --fresh --faults`.

On the original Mac, pass the two directories printed by `qualify --keep` to inspect the actual worktrees, frozen leases, daemon paths and running programs again.

```sh
./check --fan-results --kept "$mixed" --kept "$types"
```

Keep those directories in place while reviewing. Nix indirect roots and live links depend on their location.
