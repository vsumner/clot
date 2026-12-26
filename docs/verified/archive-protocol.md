# Archive read comparison

The initial compression sweep at `583cdca` reported 8.718× paired locked to retained for the 12,659,047-byte mirror (5/18 above 10×), with both SHA-512 observations. Test a single bounded variant and keep both observations. No service, change to Blood planning, size or timestamp trust, extra cached result, or relaxed archive check.

## Decision before candidate timings

Use synchronous Darwin dispatch for at most four lanes after 256 KiB of actual serial archive reads with at least two archives left. Keep tiny observations serial. Use identical synthetic tar inputs and the normal local Nix daemon. Exclude mirrorless activation. Compare separately registered packages side by side. Require matching validation core, every root, derivation path, NAR, native Node load, proof and frozen input, and no new timed builds.

Run 24 crossover blocks of the three existing sizes and four methods, serial and candidate each with and without the shared root. Cross all six size orders with four balanced method orders for each size. Time each fresh linked worktree identically with process launch, frozen checks, both archive passes and publication. Record child CPU outside the timer and wrapper RSS, excluding the Nix daemon. Keep setup, Git and proof separate. Keep all 288 samples from the first qualifying run.

Ship when the large retained median paired wall-time reduction is at least 10% with at least 18/24 wins, neither tiny nor medium retained median paired regression exceeds 5%, and aggregate large retained child CPU grows at most 25%. Require correct observation order, negative controls and a successful full isolated gate. If these criteria fail, retain the serial implementation. Report the same-run candidate locked-to-retained ratio separately, even if it misses 10×. Never divide one release’s locked times by another’s retained times.

No timed work in parallel. A different release gets its own verified record. Prior charts remain a separate baseline.
