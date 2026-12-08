# Changelog

## v0.2.2

- **Per-phase `error_tail` & reporter stderr mirroring:** `scripts/review_replay.py`
  now surfaces `error_tail` on non-`PASS` phases (`null` on `PASS`) with
  `error_tail_scope: "stderr_last_attempt"`, while the Cargo, Node.js, and V
  TAP bridges mirror the last 15 lines (`<= 900` chars) of failing compiler or
  runtime diagnostics to stderr before `Bail out!`. Updated `SKILL.md` §4 to
  keep `--out-dir` and `--cache-dir` outside `$TMP` and `$REPO`.
- **Scoped intake (`cg intake --scope <path_prefix>`) & cross-file sibling fix:**
  Added component-boundary `--scope` filtering in `cg/intake` + `cmd/cg` so
  large multi-file diffs can focus the `<= 3 KiB` Markdown brief and
  `callee_consumers` / `unpatched_sibling_callers` on one subsystem while
  retaining global changed-doc detection and excluding already-edited
  cross-file callers (`all_ranges`). Briefs with omitted frames now print
  sibling coverage and `--scope` guidance.
- **Deterministic pre-commit worktree snapshots (`scripts/worktree_snapshot.py`):**
  Pure stdlib MIT helper that builds a deterministic unreachable Git commit
  from a dirty working tree via an ephemeral `GIT_INDEX_FILE` (zero index/ref
  mutations, `.gitignore`-honored, cache-stable SHA, fail-closed on unmerged
  conflicts/dirty submodules/sparse checkouts, plus `--tracked-only`).
- **V test TAP bridge (`scripts/reporters/v_test_tap.py`) & runner profile:**
  Pure stdlib MIT TAP 14 bridge wrapping `v ... -stats run <file_test.v>` that
  strictly separates genuine assertion failures from propagated errors, panics,
  and compile errors (`Bail out!` + stderr tail → `ERROR`), plus
  `examples/runners/v-hermetic.toml`.

## v0.2.1

- **LLM-first `SKILL.md` (`<= 2,500` est. tokens):** Turn-minimized 2–4 turn
  workflow with inline `review_replay.py` template, exact 7-value oracle enum,
  trapped Turn-3 scratch auto-cleanup (`0` lifecycle hooks), HEAD-first
  `R1`/`R2`/`R3` obligation falsification, `callee_consumers` sibling check
  before any exit, anti-inversion oracle direction, and conditional
  `gap_witness` gate defaulting to `completed` on clean PRs.
- **Deterministic intake & `cg intake --as md`:** Added `<= 3 KiB` Markdown
  briefing (`--as md`) with intact unchanged BASE oracles, `[CONTEXT_ONLY]`
  two-revision obligation frames, verified HEAD `callee_consumers` and
  `unpatched_sibling_callers`, 2-lane BASE retrieval with dominant-subtree
  parallel-tree deduplication, 6-way path classification, scope-local `option`
  novelty, HEAD-based `suite_sensitivity`, prose-free symbol extraction, and
  changelog exclusion from `spec_changed`.
- **LLM-first `scripts/review_replay.py`:** Added `--oracle PATH:LINE`
  shorthand, `--candidate-file`/`--variant-file` patch synthesis,
  `--cache-dir`/`--config`/`--runner`/`--env-set` passthrough, 2 MiB default
  for `go_json`/`tap`, decision-ready additive stdout JSON (eliminating
  post-replay card/record reads), `/etc/alternatives` & pre-mkdir preflights,
  and non-blocking `variant_restores_base` advisory warning.
- **Native runner, sandbox & adapter hardening:** Added `--skip-base-candidate`
  for `R3` head-only attribution, `--proc /proc` and `--tmpfs /tmp` in `bwrap`,
  automatic `-count=1` injection on direct `go test` (`attempt-evidence-v3`),
  `report_over_limit` detection (including `SIGPIPE`) into receipt
  `failure_signature`, `suite_on_variant` inventory verification
  (`INVENTORY_MISMATCH`), and hardened hermetic runner profiles.
- **Shadow pilot, CI & dual-surface binary distribution:** Made
  `evals/s4_shadow_pilot.py` fail closed on missing pinned oracle blobs,
  exposed bounded `max_output_bytes`, `expect_failure`, and `cache_dir` plus
  row `witness_class`/`completion_state`, gated
  `templates/workflows/countergreen-shadow.yml` card publishing on dual V↔MIT
  parity using precompiled SHA-256-verified Free releases, added Observatory
  SVG assets (`assets/`), `LICENSE-BINARY`, `install.sh`, `EDITIONS.md`,
  `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `VERSION`, `make install`,
  `make dist`, a self-contained 5-second false-green demo (`scripts/cg_demo.py`),
  public Open Surface GitHub Actions CI (`.github/workflows/ci.yml`), tracked
  `evals/fixtures/.gitkeep` in public exports so frozen `validate_skill.py`
  passes out of the box, and binary-only Open Surface verification (`0` `.v`
  files) in `scripts/export_public.py --check`.
- Enterprise replay can use rootless OCI for `untrusted_pr`, with explicit
  limits, no implicit pulls, and no fallback to host execution.
- Signed policy bundles can bind a runner profile. Free verification supports
  an expected signer, and governed commands require a matching, valid signature.
- The Free export includes the security policy and changelog.

## v0.2.0

- Expanded mutation triage and replay adapters across languages.
- Added Blind Oracle tooling, anti-overconstraint checks, OCI planning,
  OpenSSH policy bundles, and shadow CI support.

## v0.1.0-stage0

- Established the COUNTERGREEN v1 reference, frozen parity fixtures, and
  Stage 0 baseline.
