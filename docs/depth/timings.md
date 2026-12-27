# Floating UI timings on Apple silicon

Start with the [results and scope](study.md). See the [reproduction commands](README.md) for the harness and the [receipt hashes](receipts.json) for the exact inputs to this report.

Each row uses six alternating pairs. We repeated all four-job primary comparisons in the opposite order, including the unequal-cost control. We also repeated the other controls when directions split or the median change was within 8%. Read the first and second columns in heading order. The last comparison holds the light consumer first and the heavy consumer second. A positive percentage means the second strategy was faster. Each time in brackets shows the full range around the median. The saving is the median of the six individual pair savings. Base plus edits sums those two times within each arm before comparing pairs.

A material result needs at least 5% median paired change and at least five of six pairs in that direction. A disagreement between the two orders makes the combined outcome inconclusive. Counts compare fresh private stores on the same path within one series. Each series starts in a separately named store, so absolute paths need only match within that series for the same strategy and inputs. The base installs the common tree across the worktrees. The edit step installs every changed tree and accounts for the work of checking and publishing it.

The second table in each section shows first-install time, median edit CPU time for the CLI and its children, the range of individual paired savings and the observed one-minute system load at the start and end of both phases. This Mac has 18 cores. Each builder received a Nix cores setting of one. Node can use background threads. CPU time can exceed elapsed time.

The final table in each section is from one separate instrumented batch per strategy. It reports the Blood command, time inside Nix build calls, verification of the whole batch, the wall span across overlapping admissions, publication of the links, and the full CLI time. The CLI total includes work outside these columns, such as input capture and final checks. Compiler CPU sums the TypeScript subprocesses during the edits. The table uses one trace per configuration for both orders. Neither the trace times nor the warm replays contribute to the paired verdicts.

## Four jobs, direct against layered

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

| Edits | Base, first (s) | Base, second (s) | Edit CPU (s) | Paired range | Load range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Implementation | 2.67 [2.62–2.73] | 3.00 [2.95–3.04] | 304.9 → 106.2 | +36.8% to +56.9% | 5.5–9.6 |
| Implementation · reversed | 2.61 [2.59–2.69] | 2.90 [2.89–2.93] | 298.5 → 104.1 | +54.4% to +55.8% | 5.7–8.9 |
| Mixed | 2.62 [2.60–3.90] | 2.94 [2.90–3.08] | 236.3 → 165.7 | +18.5% to +25.4% | 6.0–24.6 |
| Mixed · reversed | 2.61 [2.60–2.62] | 2.92 [2.92–2.97] | 238.2 → 166.6 | +19.6% to +21.0% | 5.1–9.2 |
| Public type | 2.61 [2.59–2.70] | 2.92 [2.89–3.09] | 299.6 → 308.7 | −7.6% to −6.3% | 6.8–8.6 |
| Public type · reversed | 2.60 [2.57–2.65] | 2.90 [2.87–2.93] | 297.0 → 306.1 | −7.4% to −5.2% | 6.5–9.7 |
| Mixed with two test consumers | 3.59 [3.53–3.65] | 4.03 [3.98–4.08] | 504.3 → 243.7 | +44.5% to +45.4% | 5.5–8.5 |
| Mixed with two test consumers · reversed | 3.58 [3.54–3.64] | 4.04 [3.96–4.10] | 505.1 → 244.3 | +44.1% to +45.4% | 5.9–9.0 |

| Workload | Method | Plan (ms) | Nix calls | Nix (s) | Verify (s) | Admit (s) | Publish (s) | CLI (s) | Compiler CPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Implementation | direct | 18.4 | 1 | 40.10 | 1.22 | 1.27 | 0.28 | 43.65 | 261.6 |
| Implementation | layered | 18.0 | 3 | 15.03 | 1.68 | 1.26 | 0.28 | 19.23 | 76.1 |
| Mixed | direct | 30.8 | 1 | 47.50 | 1.60 | 2.09 | 0.81 | 53.44 | 252.4 |
| Mixed | layered | 27.0 | 3 | 34.62 | 3.03 | 1.74 | 0.47 | 41.47 | 161.3 |
| Public type | direct | 18.5 | 1 | 40.31 | 1.27 | 1.28 | 0.28 | 43.93 | 262.9 |
| Public type | layered | 18.4 | 3 | 42.41 | 1.98 | 1.30 | 0.29 | 47.04 | 263.5 |
| Mixed with two test consumers | direct | 21.2 | 1 | 68.99 | 1.36 | 1.36 | 0.31 | 72.89 | 462.8 |
| Mixed with two test consumers | layered | 20.8 | 4 | 34.54 | 1.93 | 1.34 | 0.30 | 39.37 | 201.6 |

## Four jobs, source against declaration keys

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mixed | 37.84 [37.69–38.13] | 28.05 [27.46–28.29] | +26.2% | 6/6 | +24.3% | Faster |
| Public type | 46.02 [45.73–46.66] | 46.18 [46.01–46.40] | −0.4% | 2/6 | −0.3% | Inconclusive |
| Public type · reversed | 47.35 [45.91–49.35] | 46.21 [45.68–49.28] | +0.8% | 4/6 | +0.8% | Inconclusive |
| Mixed with two test consumers | 80.54 [76.16–83.20] | 41.23 [39.34–48.41] | +48.5% | 6/6 | +46.1% | Faster |

| Edits | Base, first (s) | Base, second (s) | Edit CPU (s) | Paired range | Load range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | 2.91 [2.89–2.93] | 2.91 [2.88–2.93] | 244.6 → 167.1 | +25.2% to +27.5% | 5.7–8.4 |
| Public type | 2.91 [2.90–2.98] | 2.90 [2.89–2.93] | 311.1 → 311.1 | −1.0% to +0.7% | 6.0–9.7 |
| Public type · reversed | 2.97 [2.90–3.20] | 2.99 [2.90–3.12] | 313.9 → 310.1 | −3.2% to +6.8% | 6.5–9.8 |
| Mixed with two test consumers | 4.09 [4.02–4.17] | 4.10 [3.98–5.81] | 536.2 → 252.1 | +40.2% to +50.7% | 6.3–12.9 |

| Workload | Method | Plan (ms) | Nix calls | Nix (s) | Verify (s) | Admit (s) | Publish (s) | CLI (s) | Compiler CPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Mixed | source | 18.0 | 3 | 32.11 | 1.86 | 1.25 | 0.28 | 36.48 | 194.3 |
| Mixed | layered | 18.2 | 3 | 22.94 | 1.78 | 1.25 | 0.27 | 27.23 | 127.6 |
| Public type | source | 18.8 | 3 | 42.41 | 1.89 | 1.29 | 0.27 | 46.90 | 264.6 |
| Public type | layered | 18.2 | 3 | 42.13 | 1.90 | 1.28 | 0.27 | 46.61 | 264.3 |
| Mixed with two test consumers | source | 21.2 | 4 | 73.16 | 2.10 | 1.36 | 0.30 | 78.24 | 466.2 |
| Mixed with two test consumers | layered | 20.9 | 4 | 35.01 | 2.00 | 1.35 | 0.30 | 39.92 | 202.9 |

## Eight jobs, direct against layered

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Implementation | 30.00 [29.13–31.70] | 16.18 [15.62–16.29] | +46.8% | 6/6 | +42.2% | Faster |
| Mixed | 33.09 [23.53–45.87] | 28.72 [22.45–41.24] | +10.4% | 4/6 | +10.0% | Inconclusive |
| Mixed · reversed | 24.82 [24.02–27.12] | 21.59 [21.07–22.86] | +12.9% | 6/6 | +10.4% | Faster |
| Public type | 47.76 [40.87–81.88] | 54.23 [45.20–61.46] | −6.9% | 2/6 | −7.3% | Inconclusive |
| Public type · reversed | 29.05 [28.66–29.74] | 32.92 [32.13–36.42] | −12.5% | 0/6 | −12.4% | Slower |
| Mixed with two test consumers | 73.06 [67.38–80.57] | 47.80 [42.90–55.22] | +37.6% | 6/6 | +34.8% | Faster |

| Edits | Base, first (s) | Base, second (s) | Edit CPU (s) | Paired range | Load range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Implementation | 2.67 [2.59–2.74] | 2.95 [2.92–3.00] | 359.6 → 117.9 | +44.1% to +49.5% | 7.4–14.2 |
| Mixed | 3.79 [2.71–4.85] | 3.43 [2.93–5.38] | 297.8 → 202.0 | −15.3% to +34.7% | 12.7–31.4 |
| Mixed · reversed | 2.64 [2.60–2.99] | 2.95 [2.91–3.08] | 281.3 → 191.3 | +9.5% to +19.4% | 7.0–14.3 |
| Public type | 4.63 [3.62–9.08] | 4.62 [4.28–7.90] | 399.1 → 405.6 | −26.9% to +32.8% | 15.9–49.5 |
| Public type · reversed | 2.62 [2.58–2.64] | 2.91 [2.89–3.24] | 350.2 → 357.6 | −25.7% to −11.4% | 10.8–16.8 |
| Mixed with two test consumers | 5.94 [5.27–7.06] | 6.41 [5.47–7.95] | 674.4 → 324.8 | +18.0% to +41.5% | 18.1–38.9 |

| Workload | Method | Plan (ms) | Nix calls | Nix (s) | Verify (s) | Admit (s) | Publish (s) | CLI (s) | Compiler CPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Implementation | direct | 18.7 | 1 | 26.31 | 1.31 | 1.25 | 0.28 | 29.95 | 306.0 |
| Implementation | layered | 18.7 | 3 | 15.06 | 1.98 | 1.37 | 0.32 | 19.80 | 93.3 |
| Mixed | direct | 23.8 | 1 | 20.65 | 1.19 | 1.27 | 0.28 | 24.32 | 231.9 |
| Mixed | layered | 27.0 | 3 | 20.81 | 2.22 | 1.69 | 0.38 | 26.45 | 156.2 |
| Public type | direct | 18.3 | 1 | 25.87 | 1.36 | 1.44 | 0.29 | 29.79 | 303.0 |
| Public type | layered | 18.9 | 3 | 31.79 | 1.92 | 1.26 | 0.28 | 36.32 | 306.1 |
| Mixed with two test consumers | direct | 28.4 | 1 | 75.86 | 2.69 | 2.59 | 0.71 | 83.91 | 604.5 |
| Mixed with two test consumers | layered | 39.5 | 4 | 33.63 | 2.02 | 1.50 | 0.33 | 39.29 | 256.4 |

## Four jobs, reuse the light or the heavy consumer

| Edits | First (s) | Second (s) | Paired saving | Faster pairs | Base + edits | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Equal count, unequal cost | 14.57 [13.57–20.00] | 11.89 [8.43–13.82] | +26.3% | 5/6 | +19.1% | Faster |
| Equal count, unequal cost · reversed | 9.60 [9.27–9.92] | 6.67 [6.39–6.84] | +31.1% | 6/6 | +23.3% | Faster |

| Edits | Base, first (s) | Base, second (s) | Edit CPU (s) | Paired range | Load range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Equal count, unequal cost | 4.89 [4.52–6.64] | 5.30 [4.38–6.25] | 72.4 → 49.4 | −1.9% to +41.9% | 12.4–31.1 |
| Equal count, unequal cost · reversed | 3.13 [3.12–3.16] | 3.15 [3.13–3.16] | 58.0 → 37.6 | +29.6% to +31.8% | 4.7–6.5 |

| Workload | Method | Plan (ms) | Nix calls | Nix (s) | Verify (s) | Admit (s) | Publish (s) | CLI (s) | Compiler CPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Equal count, unequal cost | hold-light | 7.3 | 4 | 9.06 | 0.42 | 0.31 | 0.06 | 10.25 | 52.4 |
| Equal count, unequal cost | hold-heavy | 6.6 | 4 | 6.27 | 0.40 | 0.32 | 0.07 | 7.48 | 31.7 |
