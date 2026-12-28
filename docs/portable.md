# A lock for the graph, a receipt for the machine

This is the earlier study at `f3ca651`. See [the combined compiler](unified.md) for current commands and measurements.

**Keep the existing manager locks. Store verified Nix results locally.** On the three-zone fixture, a producer changed the running app while the app's own lock stayed identical. Following the locked links to their producers found the change. Adding a second lock to the app would only help if something still did that work.

**On 16 linked checkouts of the same TypeScript fixture, the Clot batch finished in 581 ms median.** Sequential scripts-off npm ci took 12.57 s. The median paired speedup was 22.01×, with all six orderings above 10×. The first checkout alone was 1.04×, with three wins apiece. Batching versus individual Clot calls gave 2.29×. npm started with a primed cache and made writable files. Clot started with existing Nix outputs, verified the first install and shared a read-only tree with the other 15. This is the case for reuse. The result does not measure cold installation.

The two experiments here are separate from [the original three-format CLI](companion.md). The public project uses a bounded flat npm v3 adapter. The zone experiment handles a different npm v3 subset with local links. Neither resolves dependencies. The original npm, pnpm and Bun commands and their optional companion remain available.

At this checkpoint the TypeScript and zone inputs passed independently. [The follow-up](unified.md#what-changes) ran them together on both systems.

See [the Mac measurements](#mac-results), [commands and timing boundaries](portable/protocol.md), or [the guarantees and failure cases](portable/checks.md).

## Run it

From the checkout on Apple Silicon macOS with Git, Nix 2.36 and `sandbox-exec` available, start with the archived checks or use the live checks. The archived checks require Python 3.10 or later. They validate internal consistency and recompute statistics. Only the live tests execute the programs and ask Nix to verify the store.

```sh
./check --portable-results
./check --portable-results --html
./check --portable-fetch
./check --portable
./check --zones
./check --portable-worktrees
./check --zones-gc
```

The second command writes a self-contained review to `.lab/portable/review.html`. The fetch step gets pinned public tools, two JSON files and the selected archives. The next four steps use local inputs. On this checkout `./check --portable .lab/portable/linux.lock` also checks a second native record. Run `./check --portable-results --live` to recheck the Mac study against the original daemon while its measured objects and recipes still exist. The worktree demo uses the normal daemon. Only `--zones-gc` runs collection, inside newly created local stores with a checked directory, marker, store URI and database. It never collects the normal store.

### Try the public CLI

Use a new directory after fetching the inputs. The release has a pinned interpreter. Keep `CLOT_ROOTS` private on the same filesystem as the projects. The commands leave two live links for inspection.

```sh
(
  set -eu
  lab="$PWD/.lab/portable"
  demo=$(mktemp -d "$lab/example.XXXXXXXX")
  export CLOT_ROOTS="$demo/holds"
  mkdir -m 700 "$CLOT_ROOTS" "$demo/one" "$demo/two"
  clot="$lab/check-tools/clot/bin/clot"
  for p in "$demo/one" "$demo/two"; do
    cp "$lab/fixture/package.json" "$lab/fixture/package-lock.json" "$p/"
  done
  "$clot" install "$demo/one" "$lab/fixture/mirror" portable/policy.json --local
  "$clot" activate "$demo/two" portable/policy.json --local
  "$clot" proof "$demo/two" portable/policy.json --local
  echo "$demo"
)
```

The first install plans, realizes, checks and retains. The second validates a private receipt and publishes the same tree. The third recomputes the plan and verifies the live Nix closure. `activate-many POLICY PROJECT PROJECT... --local` checks a group before publishing each checkout in turn. Remove only the owned links when finished, then run `clot prune` with the same `CLOT_ROOTS` to release unleased roots. Pruning never invokes collection.

The CLI checks the inputs and leases again after publication. If an edit races a switch, the command can fail with some or all links already in place. Finish the edit and retry. A tracked install can recover a valid receipt whose anchor disappeared during an earlier prune. Supply the mirror when the project needs registry archives. Activation and proof still require a live admission.

## The result that changed the design

The [synthetic generator](../portable/test/zones_reference.py) uses scripts-off npm to produce three actual v3 locks. The app binds `@zone/lib` and `@zone/binding` using sibling `file:` links. The library uses a local leaf archive. The binding chooses a synthetic platform-specific variant for the host. The real native binary is tested separately in the public project. No absolute worktree path enters a recipe.

* Starting with just `npm ci` in the app completed successfully. Node then reported `MODULE_NOT_FOUND`. Installing both producers supplied the dependencies.
* Replacing only a producer's leaf lock and archive, then running app-only ci, left Node on `leaf@1.0.0`. Installing the producer changed the result to `leaf@1.0.1`. Clot followed the frozen link and produced the second result directly. The sibling checkout kept the old behavior.
* npm accepted an edited producer version with stale declarations in this particular file-link case. Both Clot modes refused the mismatch before replacing the live tree. A lock that lied about the version inside an otherwise intact archive passed planning and failed at unpack. Planning alone cannot attest to archive contents.

The following counts compare five realized store paths per system. A changed path can already exist in the store. The separate timed trials below count actual builds.

| Edit with the app lock untouched | Mac arm64 | Linux x64 |
| --- | --- | --- |
| Leaf 1.0.0 → 1.0.1 | Leaf, lib, app | Leaf, lib, app |
| Darwin variant 1.0.0 → 1.0.1 | Variant, binding, app | All five reused |
| Linux variant 1.0.0 → 1.0.1 | All five reused | Variant, binding, app |

[Explicit Nix edges](../portable/tree.nix) already encode a producer output as an input to each consumer. An unrelated producer retains its path. [The tracked path](../portable/host.py) repeats the reachable reads, validates absent files and rehashes selected archives. It runs the Blood planner again. It skips Nix only if the resulting product matches a private admission for this engine and the lease is still registered. A miss uses the same Nix recipe. Both modes produced identical target records, store paths, content hashes, references and Node results within each platform.

| Representation tested | What it caught or cost | Decision |
| --- | --- | --- |
| Upstream locks and a private admission | Transitive edits changed the consumer despite its unchanged lock. Opposite-platform edits retained all five paths. | Default for the zone experiment. |
| Exact pins for each zone | The proof emits the records a per-zone companion would need. An irrelevant platform edit still changed the binding's raw lock pin. A relevant edit changed the app's imported output pin as well. | Useful for review. No per-zone lock writer or reader shipped. |
| Optional composition policy | A correct `clot.zones.json` changed the evidence and reused the same product. Missing reachable edges were refused. A producer could run by itself under the same policy. | Use only to constrain explicit links. It cannot invent a dependency. |
| One optional portable record | Native records for the same public input merged to exactly 1,361 bytes in both orders and by target addition. The two systems had different actual trees. | Keep as a pinning experiment for reviewed artifacts. No new lock required or checked in. |

If an edge between projects is absent from the upstream locks, it still needs an explicit, reviewable declaration. This experiment handles links that already exist. Cycles and mixed managers are outside its contract.

### What can actually be shared

A [second npm fixture](../portable/test/peer_context.py) put the same `reader@1.0.0` archive in two zones. It imports a peer named `provider`. One zone supplied 1.0.0, the other supplied 1.0.1. An edit to the second zone's lock and archive alone moved its provider to 1.0.2. The application lock never changed.

With scripts-off npm, each reader saw its own provider. We made both paths point at one reader directory. Node then reported 1.0.0 twice, with no exception. Hard-linking the same files into two distinct package directories restored the correct results. This agrees with [Node's realpath lookup](https://nodejs.org/docs/latest-v26.x/api/modules.html#package-manager-tips) and [pnpm's separation of peer sets](https://pnpm.io/how-peers-are-resolved). The files can be shared here. The directory Node resolves must preserve the binding. Before the extension, at `f7f2d5d`, Clot refused this input in both modes. The current zone command handles this one direct-peer shape.

[Blood binds each reader](../portable/src/select/zones.blood) to the provider declared in its own zone. A single [verified Nix source](../portable/zones/peer_source.py) supplies the reader files. Each bound instance gets its own real package directory and a direct link to its provider. The producer and reader agree on the provider's exact path. They can share one module cache entry within a zone. The two zones retain distinct entries even when the bytes match.

| Case | Library reads | Binding reads | Compared with the first case |
| --- | --- | --- | --- |
| Initial | 1.0.0 | 1.0.1 | Seven runtime paths |
| Change one provider | 1.0.0 | 1.0.2 | Four paths change |
| Same version as the library, different payload | 1.0.0 | `alternate` | Four paths change |
| Same version and payload as the library | 1.0.0 | 1.0.0 | Four paths change, two provider paths with equal NAR hashes |

Both hosts matched scripts-off npm on the four cases and both load orders. Each change preserved the library, its reader and its provider. The binding provider, its reader, the binding and the app changed together. Reverting reused the original admission with Nix unavailable. Across all four cases [the five reader outputs](portable/peers.json) used one verified source derivation per host. The two hosts extracted identical reader files with the same NAR hash. Each used its own store path. That source is a build input. In a disposable Mac store both trees remained loadable after Nix reclaimed it. Removing one checkout's lease and pruning reduced live outputs from eleven to seven. Removing the last released the remaining seven.

A separate control used an actual local package named `path`. Node [gave the built-in module priority](https://nodejs.org/docs/latest-v26.x/api/modules.html#built-in-modules) even though a valid symlink and archive were present. The first implementation accepted that tree. The packaged CLI now rejects such collisions using [the pinned Node runtime's own module list](https://nodejs.org/docs/latest-v26.x/api/module.html#modulebuiltinmodules). A correct store closure by itself cannot establish Node behavior.

## Real public package check

At [Restate revision 8db21cb](https://github.com/restatedev/lambda-typescript-template/tree/8db21cba0cb7c9276e3228ed13e244fa3ff40c30), only [the manifest](https://github.com/restatedev/lambda-typescript-template/blob/8db21cba0cb7c9276e3228ed13e244fa3ff40c30/package.json) and [lock](https://github.com/restatedev/lambda-typescript-template/blob/8db21cba0cb7c9276e3228ed13e244fa3ff40c30/package-lock.json) enter the experiment. The earlier adapter rejected `devDependencies`. This adapter validates all 36 non-root records, including excluded optionals, before selecting a target. [Fixture policy](../portable/policy.json) requires the expected native packages.

| Host that ran the check | Selected | Regular files | Resolutions | Native selection |
| --- | ---: | ---: | ---: | --- |
| Apple Silicon Mac | 12 | 1,240 | 13 | `@esbuild/darwin-arm64`, `fsevents` |
| Isolated x86-64 Linux | 11 | 1,234 | 12 | `@esbuild/linux-x64`, no `fsevents` |

[The independent oracle](../portable/test/reference.py) primed an empty npm cache from verified public archives. It ran `npm ci --offline --ignore-scripts --no-audit --no-fund --include=dev --include=optional` with outbound network denied. Before [the Node probe](../portable/test/oracle.cjs), it compared regular-file contents with the pinned tarballs. Each target matched npm on package versions, files, declared Node resolutions, missing optionals, four executable targets and the actual output of esbuild 0.25.5 transforming one TypeScript snippet. No project or lifecycle scripts ran. This is a contract for observed behavior, with no claim about arbitrary programs, undeclared dependencies, hoisting or filesystem layout.

The [Linux tool derivation](../portable/default.nix) patches the official Blood binary's dynamic loader and library path. The first builds could not find clang, then rejected the release's prebuilt standard store under the changed compiler identity. Supplying pinned LLVM, clang and lld and rebuilding the standard store from pinned Blood source fixed native linking. Linux ran inside a disposable local Nix store and an outer filesystem sandbox with networking denied. Its Nix sandbox was disabled inside that boundary. No production host or private packages participated.

Nix used explicit inputs, no substitution during realization and `allow-import-from-derivation = false`. Direct and prepared evaluations selected identical derivations and outputs per host. Each native target passed locked install, activation, lock-free install and lock-free activation on four checkouts with one shared generation. [The proofs](portable/proofs.json) preserve exact paths and NAR hashes for every object. Platform results are compared independently.

## Mac results

These are command times in milliseconds on the Mac using its normal Nix 2.36.0 daemon where applicable. Each row reports two arm medians, then the median and range of paired ratios. The last two columns count wins and pairs at or above 10×. No measured command failed. [Protocol and rerun commands](portable/protocol.md) explain which work is timed. [Review the raw results](portable/combined/) to see every sample.

| Operation, reference → candidate | Before | After | Paired | Range | Wins | ≥10× |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original, ordinary → pinned root | 276.0 | 181.2 | 1.51× | 0.90–2.05× | 59/60 | 0 |
| Original, locked → retained | 214.4 | 12.3 | 17.94× | 8.84–43.66× | 60/60 | 58 |
| Public, first admission, serial → combined | 590.4 | 449.2 | 1.32× | 1.14–1.41× | 12/12 | 0 |
| Zones, first admission, serial → combined | 503.0 | 356.9 | 1.39× | 1.33–1.50× | 12/12 | 0 |
| Public, fresh, full → local reuse | 559.1 | 56.1 | 10.10× | 8.13–18.12× | 16/16 | 9 |
| Public, repeat, full → local reuse | 554.1 | 57.4 | 10.56× | 7.34–23.39× | 16/16 | 9 |
| Public, fresh, npm ci → local reuse | 774.5 | 56.1 | 16.48× | 8.75–21.46× | 16/16 | 14 |
| Public, fresh, companion → local reuse | 66.5 | 56.1 | 1.17× | 0.73–1.72× | 15/16 | 0 |
| Zones, fresh, Nix → tracked | 512.3 | 74.6 | 6.58× | 5.08–8.67× | 12/12 | 0 |
| Zones, repeat, Nix → tracked | 645.0 | 69.8 | 8.46× | 4.86–11.26× | 12/12 | 5 |
| Zones, other platform edit, Nix → tracked | 462.6 | 81.7 | 5.96× | 3.99–11.16× | 12/12 | 1 |
| Zones, revert, Nix → tracked | 530.0 | 70.9 | 7.65× | 5.46–12.73× | 12/12 | 3 |
| First of 16, npm ci → full admission | 555.2 | 518.3 | 1.04× | 0.74–2.13× | 3/6 | 0 |
| 16 including setup, npm ci → individual Clot | 12568.1 | 1388.1 | 8.70× | 5.93–10.78× | 6/6 | 1 |
| 16 including setup, npm ci → Clot batch | 12568.1 | 580.7 | 22.01× | 11.64–25.46× | 6/6 | 6 |
| 16 including setup, individual → batch | 1388.1 | 580.7 | 2.29× | 1.85–2.79× | 6/6 | 0 |
| 100 worktrees including setup, singles → batch | 5679.6 | 831.4 | 5.91× | 4.65–16.46× | 6/6 | 1 |
| 99 after admission, singles → batch | 5096.9 | 151.6 | 27.27× | 23.28–58.85× | 6/6 | 6 |
| 100 in a batch, companion → local | 731.8 | 831.4 | 0.90× | 0.59–4.13× | 1/6 | 0 |

The zone timings above use the pre-peer builds at `86569c2` and `142baa3`. The public executable kept the same store path when peer handling was added to the separate zone command. [The warm replay](portable/protocol.md#replay-the-unchanged-zone-inputs) compares `142baa3` with `420e7e6` on the original non-peer targets. All 48 original targets matched across 192 installs, including the plan, derivation, output, references, content hashes and observed Node behavior. No builds ran. Both paired medians rounded to 1.00×. This is a compatibility result. The peer fixture itself was untimed.

**First admission.** The paired comparison uses different CLIs against the same warm objects in new private directories. The serial commands at `86569c2` and the combined commands at `142baa3` produced identical plans, output paths, recipes and NAR hashes. The revised command asks Nix for [all outputs of a derivation](https://nix.dev/manual/nix/2.36/command-ref/new-cli/nix.html) and their closure in one call. It overlaps that read with [recursive content and trust verification](https://nix.dev/manual/nix/2.36/command-ref/new-cli/nix3-store-verify.html), waits for both, checks the root and references and rechecks the inputs before retention. It supports the two single-output recipes tested here. The speedup includes all those changes. It cannot be attributed solely to concurrency. Child CPU medians were 363.7 → 335.6 ms for the public fixture and 254.4 → 231.3 ms for zones. They exclude work inside the daemon.

**Where the time went.** Three instrumented runs counted 5 → 4 client calls for admission, 4 → 3 for full verification of an already registered public tree, and zero for reuse. Median time inside the verification function fell from 275.9 to 133.4 ms in those instrumented runs. Child spans overlap. On a zone hit 35.5 of 45.4 ms elapsed before the Python entry function. The current limiter on hits is process and interpreter startup. Batching shares that cost.

**Reuse.** Each public round pays 749.8 ms median to register a generation in new private state. The fresh and repeat hit rows exclude this cost. npm ci uses a primed cache and still writes fresh files. Clot reuse needs an earlier verified tree and publishes a lease. No install-time network or lifecycle scripts enter either comparison. The earlier three-format measurements cover 17 and 128 synthetic instances across six cases with 60 pairs per comparison. All 134 original store paths, derivations, NAR hashes and six proofs matched the [prior inventory](daemon.json). Original retention setup cost 221.7 ms median, outside the hit timing.

**New dependencies.** Across 12 zone rounds there were 96 builds. The first side built five novel paths in 1533.9 ms median (989.65–2382.86). The second side used existing outputs in 647.6 ms. Changing one leaf built three paths in 1284.2 ms (814.27–2038.00), with 807.6 ms for the second side. Who built first alternated. These are different workloads, so there is no cold speedup ratio.

**16 fresh worktrees.** All three arms include the first checkout. Each of six rounds started with a primed npm cache and warm Nix outputs. Each Clot arm used empty private state. The first row for this group uses the npm and batch arms. The three methods passed 288 transforms. npm gave each checkout its own writable files. Clot linked a shared read-only tree. The comparison applies to that tested task. It excludes downloads, Git setup, follow-up checks and cleanup.

**100 worktrees.** One checked activation batch installed the last 99. Each of the 18 groups checked all 100 Node and TypeScript results, one shared symlink inode and two complete physical proofs. All 1,800 transforms matched. The 99 activations consumed 4577.8 ms median child CPU individually and 142.9 ms in the batch. Full-group time includes registration and subsequent activations. Creating the Git worktrees, generating an optional companion and validating afterward were outside the timer. The prewritten companion batch finished sooner in five of six pairs. The range crosses 1× and includes a large reversal under load. This trial does not time writing, updating or resolving conflicts in a companion.

The [earlier serial trials](portable/) remain available. Their 100-worktree paired median was 5.84× including admission and 28.92× after admission. Machine load differed between runs. Only the first-admission rows above directly pair the two releases.
