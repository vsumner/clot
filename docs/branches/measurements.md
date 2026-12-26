# Worktree measurements on Apple Silicon

[What each branch changes](../branches.md) · [Reproduce the measurements](protocol.md)

## First admission of 100 worktrees

The [100-worktree trials](trials-100.json) ran on an 18-core Apple M5 Pro with macOS 27.3.1. The clean revision was `f2a3bd8d3dd283b92e5654a3537ec56522c5e20c`. The trial files record 18 logical CPUs, Nix 2.36.0, Node 26.15.1, and npm 11.21.3. Separate checks identified the hardware, macOS, Git 2.54.0, and Blood 0.0.23.

Each worktree started without an active link or a prior Clot admission in the test state. The normal Nix daemon already had every output. Admission verifies the full closure, records a local receipt, registers a root, and publishes a link.

| Admission method | Median s | Full range s | Median child CPU s | Paired gain | Paired range | Batch wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 serial calls | 36.551 | 36.506 to 36.677 | 33.746 | 13.31× | 13.24 to 13.49× | 6 of 6 |
| Up to 16 concurrent clients | 3.928 | 3.871 to 4.114 | 41.979 | 1.43× | 1.41 to 1.50× | 6 of 6 |
| One batch with a Nix map | 4.245 | 4.195 to 4.369 | 7.029 | 1.55× | 1.53 to 1.59× | 6 of 6 |
| One batch with shared archives | 2.746 | 2.715 to 2.766 | 5.750 | 1.00× | baseline |  |

All times cover the group. The table reports six interleaved rounds. The paired gain is the median of six ratios. Each divides the other method's time by the shared batch time in that round. A value over 1 favors the shared batch. The decision rule for 100 admissions was at least 1.25× against serial and at least five wins. The shared batch passed. It also won all six comparisons against parallel calls and the ordinary Nix map. The ratio against parallel calls was 1.429× in the first three rounds and 1.430× in the last three.

- Serial ran one installed `clot install` per checkout. The parallel comparison used separate state directories so each admission could take its own writer lock.
- Both batches ran `clot install-many`. Each compiled all 100 requests in one Blood process. Each used one stock `nix build`, one recursive query, and one recursive verification. The control mapped the same Nix recipe independently over the requests. It changed only the batch expression in a test copy.
- The [shared recipe](../../portable/tree.nix) checks each combination of archive kind, absolute path, and SHA-512 once per evaluation. It never merges dependency instances by version. Clot matches outputs by the actual installed plan, checks each closure, and registers roots with up to eight workers.

## What changed in Nix

A separate [profile](profile.json) counted 1,290 evaluations of the registry archive hash check with the ordinary map and 22 with shared inputs. The count measures Nix expressions. Disk reads may differ. Both checked 500 checkout-local archives. The profiled `nix build` span fell from 2,037 to 564 ms. The 100 registration processes overlapped across 1,185 ms. Blood selection took 58 ms. These spans include process overhead and can overlap. The profile runs outside the trials.

The profiled build command saved 1.47 seconds. The median end-to-end difference between the batch methods was 1.50 seconds. Eliminating the entire 58 ms selector call would save about 2% at this scale. Registering the roots still takes the longest. Skipping registrations would change retention guarantees.

During admission the parallel CLI processes used 10.7 CPU seconds per wall second at the median. The shared batch used 2.1. Both fit the 18-core machine. These counts exclude the daemon.

## At smaller sizes

[Calibration](tuning.json) ran six rounds each at 2, 4, 8, 12, and 16 clients on 16 worktrees. The driver divided each median by the fastest median for that operation. The lowest sum across admission and link creation selected 16 clients. The two-worktree run can use only two clients. The table shows medians and paired gains. The fastest calibration setting was the largest one tested, so it does not establish an optimum.

| Edits | Serial ms | Parallel ms | Nix map ms | Shared batch ms | Gain vs parallel | Wins vs parallel |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [2](trials-2.json) | 780.3 | 430.4 | 443.5 | 425.8 | 1.00× | 3 of 6 |
| [16](trials-16.json) | 5883.8 | 678.7 | 1001.5 | 717.6 | 0.94× | 0 of 6 |
| [100](trials-100.json) | 36551.2 | 3927.8 | 4244.8 | 2746.0 | 1.43× | 6 of 6 |

At two worktrees, the shared batch and parallel calls each won three rounds. At 16 worktrees, parallel first admissions won all six. The 100-worktree gain does not generalize to small groups.

## Retained worktrees

One batch was slower on retained links in the primary run. It took 541.9 ms (537.6 to 544.6 ms) against 371.1 ms (367.2 to 373.4 ms) for up to 16 concurrent clients. The [separate retained test](retained.json) first used the daemon to admit all 100 roots into one shared directory in 2,760.6 ms. After setup, each timed calibration and evaluation command ran with network and daemon access blocked and Nix clients hidden. The separate store checks still used Nix. The test tuned individual and grouped clients independently on all 100 fresh links. Each method used the width with the lowest median time for recreating links across six calibration passes. The evaluation used six new interleaved rounds.

| Retained operation | Serial ms | Parallel ms | One batch ms | Concurrent groups ms | Group range ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Recreate 100 links | 3405.9 | 372.0 | 544.3 | 194.9 | 192.8 to 198.4 |
| Check unchanged | 3327.8 | 364.8 | 491.0 | 178.6 | 177.1 to 179.4 |
| Edit all | 3412.8 | 375.6 | 557.0 | 205.6 | 204.3 to 207.6 |
| Restore all | 3418.1 | 376.6 | 556.0 | 204.7 | 202.1 to 205.6 |

The caller split the 100 paths across 12 concurrent groups. The individual comparison used up to 16 concurrent clients. Recreating all links took 194.9 ms (192.8 to 198.4 ms). The paired gain was 1.91× against concurrent individual calls (1.87 to 1.97×, six wins in six rounds) and 2.80× against one batch (2.73 to 4.66×, six wins in six rounds). Both passed the threshold of 1.25× and at least five wins. The gain over serial calls was 17.44× (17.06 to 17.80×).

The parallel calls ranged from 371.1 to 380.7 ms. One batch ranged from 541.1 to 906.0 ms, including a slow first round. We kept that sample. Against parallel calls, the paired gain was 1.91× in the first three rounds and 1.89× in the last three.

The median for 12 groups in calibration was 196.7 ms. Eight groups took 198.1 ms. The ranges overlap. The result supports concurrent groups here, with little evidence for a precise width.

The edit rotates known resolutions across the checkouts. At 100 worktrees this changes only Report in each checkout, for 500 path changes. All requested roots already existed. Rotation at two worktrees changes both locks. A fresh link means the test removed the checkout's active link and kept its admission. No clone or setup time is included.

## One new combination

Changing the Orders lock in `edit-001` to match `main` required a first admission for that root in the test state. The store already held the output. Checking all 100 and republishing the changed one took 964.0 ms in one batch (960.5 to 967.7 ms) and 3707.8 ms serially (3685.7 to 3732.0 ms). If the caller already knew which checkout changed, checking just that one took 411.7 ms (406.2 to 416.5 ms). That command skips 99 checks.

## What the timer counted

The [driver](../../portable/test/branch_bench.py) starts the timer before launching Clot and stops it after parsing the last receipt. It includes sandbox startup, worker setup, input checks, admission when needed, and publication. It excludes Git setup, writing locks, reference npm runs, and subsequent independent checks. The 100-worktree primary run spent 8.202 seconds generating its Git repository, locks, and branches before measurement.

After timing, the driver checked each evaluation sample against the qualification. It compared the receipts, installed links, checkout inputs, and Nix closure and ran a separate Clot proof for one checkout. Node checked all 100 worktrees after the first shared batch admission and on each method's first fresh run in the retained comparison. It checked one checkout for each remaining evaluation sample. The extra checks can warm the next operation. The 66 primary tuning samples, 60 retained calibration samples, and retained setup run skipped the separate proof and Node checks. No samples were dropped.

The 100-worktree evaluation reported 6,648 timed CLI calls, 10,806 receipts, 7,818 link changes, and 2,418 receipts that required Nix. The retained comparison checked 9,600 more receipts and 7,200 link changes. Neither test reported errors or builds.

One-minute load on the 18 logical CPUs went from 2.55 to 3.40 in the primary run and from 3.13 to 1.72 in the retained run. Child CPU times exclude the Nix daemon. Median driver CPU in the primary group was 1.8 ms for the batch and 203.7 ms for parallel admission. Median child CPU for retained links was 3146.0 ms with serial calls, 4856.9 ms with 16 concurrent individual clients, 547.6 ms with a single batch, and 2052.0 ms with 12 concurrent groups.
