# Clot 🩸

An experimental, Nix-native JavaScript package manager written in [Blood](https://github.com/anomalyco/blood).

**Status:** Research and feasibility. Not a usable npm replacement yet. Do not use it with production workloads or credentials.

## Hypothesis

A JavaScript package manager can treat reproducible dependency graphs and reliable installs as its primary contract, with Nix as a first-class execution and storage backend rather than an afterthought.

- Import an existing npm lockfile and produce a deterministic installation plan.
- Separate resolution, acquisition, materialization and optional lifecycle execution.
- Use Nix to acquire hash-pinned archives, reuse immutable inputs and build offline. Never mutate the Nix store from Clot.
- Pin the toolchain and distinguish portable sources from platform-specific native build outputs.
- Reject unsupported inputs explicitly; do not silently change the lockfile or fall back to the network.
- Retain ordinary Node.js module-resolution compatibility.

A Nix-independent backend may become useful later, but must not dictate the first design.

## How we will build it

Inspired by Blood's own [compiler workflow](https://github.com/anomalyco/blood/blob/dev/docs/compiler-workflow.md) and [architecture invariants](https://github.com/anomalyco/blood/blob/dev/docs/invariants.md):

- Start with pure functions over explicit inputs. Isolate filesystem, registry, clock and process effects behind small interfaces.
- Give each invariant a single implementation owner. Prefer types and executable checks to duplicated prose or workarounds.
- Keep warm, isolated build stores and a fast edit/check/test loop. Pin the compiler release; upgrade deliberately.
- Use generated dependency graphs, deterministic simulation, model checking and replayable failures. Verify actual installed output with an independent reference.
- Benchmark cold and warm paths with identical fixtures, platform, and configuration. Report correctness, elapsed time and resource use rather than assuming the language is inherently faster.

## First feasibility milestone

A frozen, offline install of a small synthetic npm lockfile from already acquired, verified archives. No arbitrary lifecycle scripts, credentials, registry network calls, or global install. Exercise duplicate and conflicting graph entries, dependencies missing from the store, invalid inputs, interrupted installation, and restart. Compare the installed fixture against npm and the existing Nixpkgs JavaScript builders. Run on Darwin arm64 and Linux x86-64 before making portability claims.

Later milestones may add semver resolution, peer dependencies, workspaces, platform conditions and explicitly authorized build scripts. No feature is supported merely because it appears in this list.

## References

- [Blood releases](https://github.com/anomalyco/blood/releases)
- [Blood runtime defaults and trust boundaries](https://github.com/anomalyco/blood/blob/dev/docs/blood-defaults.md)
- [Nixpkgs manual: JavaScript](https://nixos.org/manual/nixpkgs/stable/#javascript)
- [npm lockfile specification](https://docs.npmjs.com/cli/configuring-npm/package-lock-json/)
- [npm clean install](https://docs.npmjs.com/cli/commands/npm-ci/)

Blood is pre-alpha. Its maintainers warn that its cryptography and TLS are unaudited. Clot's first experiment uses trusted existing acquisition tools and offline fixtures; this is not a security guarantee.

MIT licensed.
