# When a TypeScript edit can skip a build

**Keep declaration reuse for work that can actually skip compilation. Leave the direct build as the default.** On this Mac, a mixed set of 100 edits across Floating UI’s utils, core and DOM packages took 34.95 s with direct builds and 27.72 s with layered builds. The median saving within matched pairs was 20.1%. Reversing the starting order gave 20.5%. All twelve pairs improved.

That advantage depended on what changed. When every edit changed a public type, the layered installer lost all twelve pairs. It also kept 26.3% more serialized bytes in the mixed case. Those costs matter for short builds, frequently changing interfaces and small storage budgets.

[Inspect the worktrees](README.md) · [All timings and CPU ranges](timings.md) · [Hex and reader lifetime](hex.md)

## What changed on 100 branches

We compared two Clot strategies using [pnpm as the reference](#exactly-what-ran) for output files and behavior. The direct strategy gives each compiler its dependencies’ full output paths. The layered strategy gives it the visible declarations and package metadata, then links the correct JavaScript for each checkout. After a shared initial build, we changed one file in each of 100 real linked Git worktrees and timed a frozen install across the batch. The first time is direct and the second is layered. Each row shows six alternating pairs at four Nix jobs. Times are medians in seconds with the full range. For each pair we divided the time saved by the direct time. The reported saving is the median of the six percentages. A negative value is a slowdown.

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Implementation | 44.81 [43.96–45.68] | 19.68 [19.51–27.79] | +56.1% | 6/6 | +52.3% | Faster |
| Implementation · reversed | 42.77 [41.86–43.39] | 19.10 [19.07–19.30] | +55.4% | 6/6 | +51.5% | Faster |
| Mixed | 34.95 [33.98–37.19] | 27.72 [27.43–28.21] | +20.1% | 6/6 | +17.8% | Faster |
| Mixed · reversed | 35.02 [34.84–35.37] | 27.89 [27.69–28.39] | +20.5% | 6/6 | +18.2% | Faster |
| Public type | 43.09 [42.96–43.89] | 45.93 [45.79–47.23] | −6.5% | 0/6 | −7.0% | Slower |
| Public type · reversed | 42.73 [42.43–43.36] | 45.46 [45.01–46.06] | −6.3% | 0/6 | −6.6% | Slower |
| Mixed with two test consumers | 71.97 [70.65–72.59] | 39.57 [39.13–39.99] | +45.0% | 6/6 | +42.3% | Faster |
| Mixed with two test consumers · reversed | 72.14 [70.70–73.07] | 39.65 [39.30–40.11] | +45.2% | 6/6 | +42.5% | Faster |

A material result needs at least a 5% median paired change and five of six pairs pointing the same way. The rule works in both directions. If we repeat a series, both orders must agree. We set the rule before timing and kept all observations, including a slow 27.79 s layered implementation run. This is a practical threshold on one Mac.

The median time for the common first install increased in each four-job, 100-worktree comparison between the direct and layered strategies. On the original mixed run, the median rose from 2.62 to 2.94 s. Including that cost, the paired saving was 17.8%. The timed interval covers both import and publication. A cold Nix output store used prepared archives, pinned host tools and existing OS caches.

## Which builds disappeared

Every edit still produced a distinct frozen tree. In the implementation case, 100 different utils outputs all presented the same declarations to core and DOM. Their compiler outputs stayed at the shared base while Node picked up the right implementation on every branch. In the opposite case, all 100 public types differed. Unchanged core and DOM declaration files still led the type checker back to the changed utils declaration, so Clot rechecked and recompiled both. A fourth-level consumer that assumed the original type failed under all three builds.

| Edits | Utils | Core | DOM | Light | Heavy | Total project builds | All Nix builds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Implementation | 100 → 100 | 100 → 0 | 100 → 0 | — | — | 300 → 100 | 400 → 202 |
| Mixed | 50 → 50 | 75 → 50 | 100 → 50 | — | — | 225 → 150 | 325 → 252 |
| Public type | 100 → 100 | 100 → 100 | 100 → 100 | — | — | 300 → 300 | 400 → 402 |
| Mixed with two test consumers | 50 → 50 | 75 → 50 | 100 → 50 | 100 → 25 | 100 → 25 | 425 → 200 | 525 → 303 |

These are **new builds** in fresh private Nix stores after the base install. Each layered batch also built two temporary provider indexes, or three with the two extra consumers. A trace matched each project build to a successful compiler process. The uninstrumented runs compared every logged Nix build against new store paths. The normal Mac daemon already held some outputs, so its initial build counts differ.

### What happens when another package starts using DOM

Adding two downstream consumers preserved the exact Nix paths for TypeScript, the two type packages and the utils, core and DOM compilations. **All 244 comparisons** kept those six paths and changed the final root. For each strategy we compared the 100 mixed edits and 20 implementation edits that had counterparts in the extended workspaces, plus the two initial states recorded at admission. We also checked the new derivation and plan identities for all 240 edited pairs. The runtime layout changed while the upstream compilation inputs stayed the same.

The [cross-workspace check](../../portable/test/depth_results.py) caught a deliberately exchanged pair of core compiler paths between two type edits. That swap had preserved the aggregate counts and the number of unique paths. The actual retained worktrees and the recorded digests were correct.

## What caused the savings

The [comparison of compilation keys](../../portable/test/depth_control.py) keeps the layered installer, compiler, topology, final binding checks and number of Nix calls fixed. The first arm also observes the source hashes of every reachable provider. This deliberately invalidates more builds. The second arm reads providers’ declarations and package metadata. Every newly compiled consumer must contain the expected input fingerprints.

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mixed | 37.84 [37.69–38.13] | 28.05 [27.46–28.29] | +26.2% | 6/6 | +24.3% | Faster |
| Public type | 46.02 [45.73–46.66] | 46.18 [46.01–46.40] | −0.4% | 2/6 | −0.3% | Inconclusive |
| Public type · reversed | 47.35 [45.91–49.35] | 46.21 [45.68–49.28] | +0.8% | 4/6 | +0.8% | Inconclusive |
| Mixed with two test consumers | 80.54 [76.16–83.20] | 41.23 [39.34–48.41] | +48.5% | 6/6 | +46.1% | Faster |

Changing only those keys saved 26.2% on mixed edits and 48.5% on the mixture with two extra consumers. When every public type changed, the median differences were −0.4% and +0.8%. Neither order produced a reliable winner. The direct builder’s advantage in the type-only workload is consistent with the extra staging and verification in the layered path.

The [separate mixed trace](timings.md#four-jobs-direct-against-layered) spent 34.62 of its 41.47 s in three Nix build calls. Blood planning took 27 ms, batch verification took 3.03 s and overlapping admissions spanned 1.74 s. This is one instrumented run. The next performance experiment should target work inside those calls and verification. Further planner tuning could only recover a small fraction of this runtime.

The public packages had fairly similar compilation costs. In the five-project direct trace, median compiler CPU time per edited build was 772 ms in utils, 923 ms in core and 933 ms in DOM. We added [two synthetic packages](../../portable/test/depth_presets.py) with only a DOM dependency. The base offers 792 type-level choices in the light project and 63,360 in the heavy one. Adding a third Strategy variant raises those counts to 1,188 and 95,040. Their JavaScript and JavaScript maps were byte-identical. Their declarations differed. The corresponding compiler medians were 738 and 1,743 ms.

In a separate 20-worktree control, each side compiled **40 projects and built 63 Nix outputs**. We changed which one of the synthetic consumers needed recompilation. The first arm reused light and rebuilt heavy. The second did the opposite.

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Equal count, unequal cost | 14.57 [13.57–20.00] | 11.89 [8.43–13.82] | +26.3% | 5/6 | +19.1% | Faster |
| Equal count, unequal cost · reversed | 9.60 [9.27–9.92] | 6.67 [6.39–6.84] | +31.1% | 6/6 | +23.3% | Faster |

Reusing the heavy consumer saved 26.3% in the first series and 31.1% in the repeat. In the trace this choice cut compiler CPU time from 52.4 to 31.7 seconds. Counting builds alone would miss this difference.

## How parallelism changes the answer

The eight-job runs keep the same compiler pins, edits and output requirements as the four-job runs. More builds can overlap. They also compete for the same CPU. Each percentage compares the strategies at eight jobs.

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Implementation | 30.00 [29.13–31.70] | 16.18 [15.62–16.29] | +46.8% | 6/6 | +42.2% | Faster |
| Mixed | 33.09 [23.53–45.87] | 28.72 [22.45–41.24] | +10.4% | 4/6 | +10.0% | Inconclusive |
| Mixed · reversed | 24.82 [24.02–27.12] | 21.59 [21.07–22.86] | +12.9% | 6/6 | +10.4% | Faster |
| Public type | 47.76 [40.87–81.88] | 54.23 [45.20–61.46] | −6.9% | 2/6 | −7.3% | Inconclusive |
| Public type · reversed | 29.05 [28.66–29.74] | 32.92 [32.13–36.42] | −12.5% | 0/6 | −12.4% | Slower |
| Mixed with two test consumers | 73.06 [67.38–80.57] | 47.80 [42.90–55.22] | +37.6% | 6/6 | +34.8% | Faster |

At eight jobs, the combined results for **mixed and public type edits are inconclusive**. The original series gave the layered path four wins and two wins respectively. Reversing the start gave it six wins and zero wins. The one-minute system load reached 49.47 on this 18-core Mac during the first public type series. That makes a clean comparison harder. It does not establish a cause for the spread. The implementation-only and five-project series each cleared the threshold in a single order.

## What happens when nothing changed

On the normal Mac daemon, six alternating replays per route and strategy had the exact same targets, the same links and zero builds. The forced path invoked Nix on existing objects. The tracked path checked local admissions, inputs and retained roots with external commands unavailable on PATH. Both include CLI startup and all 100 checkouts. The direct and layered strategies have distinct frozen roots. Their compiler, ambient types and utils paths agree on every corresponding edit. Identical inputs within a strategy reproduced identical paths across 25 shared implementation edits and 25 shared type edits in separate cohorts.

| Edits | Direct, Nix (s) | Direct, tracked (s) | Layered, Nix (s) | Layered, tracked (s) |
| --- | ---: | ---: | ---: | ---: |
| Implementation | 5.536 [3.890–9.270] | 1.218 [0.821–1.438] | 7.235 [4.400–8.789] | 1.325 [0.811–1.930] |
| Mixed | 3.686 [3.654–3.761] | 0.784 [0.775–0.790] | 4.469 [4.448–4.534] | 0.786 [0.778–0.831] |
| Public type | 6.330 [5.604–8.120] | 1.371 [1.084–2.420] | 7.597 [6.437–9.265] | 1.413 [1.185–1.641] |
| Mixed with two test consumers | 6.945 [6.013–9.696] | 1.462 [1.299–2.588] | 8.174 [7.750–9.669] | 1.474 [1.374–2.686] |

The figures above are frozen replays. The local report also shows live replays. A local admission relies on a private state directory and an immutable store. It does not replace independent verification of a newly acquired artifact.

## What remained in Nix

The storage figures include everything reachable from the live and edited frozen trees for each strategy on the daemon. We counted every path once. The change is the percentage change in serialized Nix archive bytes. Physical disk usage can differ.

| Edits | Paths | Direct bytes | Layered bytes | Change |
| --- | ---: | ---: | ---: | ---: |
| Implementation | 404 → 206 | 70,221,408 | 69,910,096 | −0.4% |
| Mixed | 331 → 257 | 63,547,376 | 80,235,216 | +26.3% |
| Public type | 404 → 404 | 70,207,080 | 95,228,680 | +35.6% |
| Mixed with two test consumers | 531 → 309 | 66,106,144 | 82,713,392 | +25.1% |

In the mixed three-package case, the generated files grew by 13,352,656 regular file bytes, accounting for about 80% of the increase in serialized size. Both inventories contained the same 282 distinct generated file hashes. The layered tree keeps the compiler output for reuse and copies its files into packages with the correct runtime links. The [link control](../../portable/test/depth_readers.py) used the same bytes and the same package dependencies. Replacing core’s `dist` copy with a symlink to the compilation made Node lose `@floating-ui/utils` when it resolved the physical file.

## What to try next

Keep the compiler and runtime identities separate. First test a hold that protects a running CI command through its last import and releases the old tree on exit. The current CLI leaves that lifetime to the caller. Then try to reduce the duplicate bytes while preserving Node’s real paths and the transitive type checks. Require a smaller mixed closure and rerun the slower type-only case before changing the default.

## Exactly what ran

[Floating UI at 267c995](https://github.com/floating-ui/floating-ui/tree/267c995f139f2beabf9d38a2e3c5fa2f02ddaddd) has a real dependency chain. `@floating-ui/dom` depends on `core` and on `utils` directly. `core` also depends on `utils`. We used the 44 original TypeScript files across those three packages, including the `@floating-ui/utils/dom` subpath. A baseline build emits 44 JavaScript files, 44 declarations and 88 source maps.

The first reference installed the upstream lock and manifests with pnpm 9.6.0’s production filter. Only five workspace projects were present. We supplied the compiler and Node types separately and used eight forwarding files to reach the existing export paths without running the release bundler. The second reference used the exact source files with a focused lock, direct CommonJS entry points and project references. We compared all 176 generated outputs from both references before checking Clot. See [the fixture extraction](../../portable/test/depth_fixture.py) and [the native oracle](../../portable/test/depth_oracle.py).

Clot consumes the focused pnpm v9 inputs. The public lock has 12 importers, 2,006 packages and 2,018 snapshots. The focused fixture has four importers and three registry records, adding two importers for the cost experiment. The compiler is TypeScript 5.6.3 with `@types/node` 20.10.6 and `undici-types` 5.26.5. All builds use the same strict Node16/CommonJS profile with `skipLibCheck`. The oracle checks public declarations in separate TypeScript programs. Everything was local on Apple silicon with Node 26.15.1, Nix 2.36.0 and the pre-alpha Blood 0.0.23 compiler.

The [Blood planner](../../portable/src/select/solution.blood) validates direct locked edges and computes the full set of upstream declarations needed by each compilation. The [host](../../portable/typescript.py) checks the planner’s evidence. [Nix](../../portable/tree.nix) owns the compiler inputs and outputs. Direct builds pass provider output paths to downstream compilers. Layered builds temporarily retain the providers, compile against reachable declaration bytes, and bind the selected runtime packages into a separate tree. The host checks the compiled input fingerprints against those exact bindings before publishing. The normal CLI keeps the direct build for this profile. The layered strategy is opt-in under `portable/depth.nix`. There is no new lock or persistent graph database.

We kept 420 linked Git worktrees per strategy on this Mac. Four cohorts had 100 checkouts each, and the equal-count experiment used 20. Some workloads share edits, so these are 840 checkout instances with matching pairs. Each live and frozen view in each strategy matched pnpm on **71,200 generated files** across the four larger cohorts, plus 3,680 files in the smaller one. These totals count observations across checkouts, including identical files.

Twenty series of six pairs gave 240 timed samples. Each sample included a common first install and the subsequent edits. Twelve more pairs provided instrumented traces. The Mac daemon handled another 200 warm replay batches, with eight in the smaller experiment. We checked all 42 receipts against the [recorded digests](receipts.json). The verifier rejected 31 deliberately altered records, including the compiler path swap. The timing runs compared the generated bytes and executed the Node probes after the timer. The separate traces, daemon checks and pnpm controls also ran the type checker against the results.

## What the checks caught

An initial filter with pnpm 12.9 wanted unrelated offline metadata. We pinned the workspace’s own 9.6.0 release. The first compiler run exposed the missing `NodeJS` ambient types with TS2503. The first synthetic extension incorrectly asked the production-filter reference to build extra packages and failed with TS5083. Giving the reference its original three projects fixed that comparison. The first broken fourth-level build was rejected but its diagnostic was buried under the source listing. The builder now keeps the TypeScript error in Nix’s failure output.

Separate review found that the two negative controls could accept a generic error heading that mentioned TS2322. At the [measured revision](README.md) `5e82365`, successful type probes already required the exact diagnostic and position of the single failing assignment. The stricter checks now require every expected failing assignment in the two negative cases too.

The retained check verified the successful probes again. For each strategy it also asked the first type-only checkout to prove the second checkout’s type. The three wrong assignments all failed with TS2322. We kept those files intact. On four fresh type-only checkouts at `893dd08`, we tested a stale expected type against the pnpm base and replaced one live declaration with its sibling’s same-length file in each Clot strategy. Both controls produced the expected diagnostics. Clot’s proof caught the stale bytes before we restored the original file. The new checkout reproduced the exact original Git commits, tool paths, Nix targets and output maps of the first four branches in the 100-worktree type series for both strategies. These checks happened outside the timing runs.

## What could have gone wrong

- A leaf implementation edit changes positioning behavior without changing a public declaration. A middle edit changes an offset. A DOM edit changes the final vertical coordinate. A type-only edit adds a branch-specific `Strategy` literal without changing JavaScript. The mixed cohort has 25 edits of each kind. The [Node probe](../../portable/test/depth_probe.cjs) checks the loaded modules, a deterministic geometry calculation with and without middleware, and both directions of type assignability.
- A root type can change even when the immediate provider’s declaration file is byte-identical. Adding a literal to utils changes what a reader sees through core and DOM. A deliberately exhaustive fourth-level reader failed with TS2741 under both strategies and pnpm. Both prior frozen roots remained loadable.
- Two equal-version projects in one TypeScript program can redirect to a single declaration. In `edit-004` and `edit-008`, checking both together exposed the first branch’s type twice. Reversing the order exposed the other type twice. Independent programs returned the correct two literals. The [regression check](../../portable/test/depth_redirect.cjs) pins this behavior for 5.6.3.
- An independent review found code that could read the root package name live but failed in frozen builds. The fix includes the root manifest with each scoped runtime package. Rechecking both workspace names demonstrated the fix. A separate review found four malformed planner responses the host had failed to reject. The [mutation checks](../../portable/test/depth_mutations.py) cover these and four other changes.
- During a replacement, the [interruption test](../../portable/test/depth_safety.py) killed the installer after it retained intermediate providers and just before it switched the published link. A competing writer was refused. After pruning and collecting only the disposable store, the surviving checkout still ran. A corrupted intermediate failed before publication. Recovery recreated the intended target. This tests those process boundaries, without simulating power loss or proving crash durability for arbitrary filesystems.
- A second [publication test](../../portable/test/depth_readers.py) held a Node import until after replacement and private collection. An open file kept the old closure alive. A saved pathname alone lost the old tree after the last handle closed. [What we learned from Hex](hex.md) explains the remaining lifetime gap.

The study covers the three selected upstream packages, controlled edits and two explicitly synthetic consumers. It does not qualify the entire monorepo, Rollup, ESM, browser layout, arbitrary workspace layouts, dependency resolution, private registries, other operating systems or production deployment. No project or lifecycle script ran. pnpm supplies the correctness reference. The timing comparison is between Clot strategies.
