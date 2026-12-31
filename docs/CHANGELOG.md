# Changelog

## v0.6.0 (2026-12-31)

- **`cg qualify`:** Run a repository's own suite in the hermetic sandbox with one command, without a BASE, oracle or candidate. Emits `countergreen.qualify/1`: exit `0` qualified, `1` not qualified. It is a preflight, so `cg verify` does not accept it.
- **Automatic read-only mounts:** Under `hermetic`, `check`, `try`, `history` and `qualify` now find `.venv`, `venv` or `VIRTUAL_ENV` with its base Python, and the Gradle or Maven installation, dependency cache and JDK. Symlinked or unrecognized layouts are refused. **Changed default:** pytest suites in a virtual environment now run `hermetic` instead of `local_trusted`; pass `--sandbox-profile local_trusted` if they need the network.
- **Gradle and Maven reports:** Only JUnit files written by the current run count. Stale or committed reports, and reports copied as test resources, were previously counted as executed tests. A build that fails before testing is now `report_missing`, not `ZERO_TESTS`. Gradle runs with `--no-build-cache`.
- **Maven offline note:** The suggested flags now disable Maven's lock files, which cannot be created in a read-only repository.
- **`cg intake` noise:** `callee_consumers` and `unpatched_sibling_callers` now require a production definition of the callee in the repository, so builtins, standard-library and third-party calls no longer trigger them. This adds one bounded `git grep` per frame.
- **`cg intake` sources:** Sponsor links, badges and image-only lines no longer take `normative` spans, and Sphinx `docs/conf.py` counts as build configuration.

## v0.5.0 (2026-12-29)

- **Zero-argument `cg` and `cg check`:** Run BASE's test files on HEAD's code in private copies and flag a possible false green when they fail there while HEAD's own suite passes. A failure counts only if the same test passes on BASE. Emits `countergreen.check/1`, re-derived by both `cg verify` and the MIT verifier.
- **`cg try <test> --because <path:line>`:** Replay one test file against HEAD and BASE, quoting one line that already exists on BASE. Emits `countergreen.witness/2` and the review card. Its two repeats run in parallel under `hermetic` only; other profiles share ports and caches and stay sequential, as does `cg replay`.
- **`cg history`:** Read-only backtest of `cg check` over past first-parent commits (`--limit`, `--since`), emitting `countergreen.history/1`.
- **GitHub Action `mode: check`:** One read-only step that reports a warning and a job summary. **Changed default:** `mode` is now `check`, which runs repository tests; set `mode: advisory` to keep the previous behavior. Published releases pin their own tarball digest.
- **`minimize` is now Free, and `cg shrink --max-attempts` has no cap.** Pro keeps `batch` and `blind`; Enterprise keeps `attest`, `untrusted_pr`, and signed policy.
- **Runner detection:** `cg init` now recognizes Cargo and V natively, tells Jest, Vitest and `node --test` apart, and adds Maven and Gradle with read-only dependency-cache notes. Unknown runners such as Mocha are no longer reported as Vitest.
- **Adapter fixes:** Vitest and Jest file IDs no longer contain the private attempt directory, which made repeated failures look flaky; hermetic IDs change from `/repo/x.test.js::…` to `x.test.js::…`. Jest matcher failures and `node:test` JUnit failures are classified as assertions.

## v0.4.1 (2026-12-29)

- **Replay cache & hermetic correctness fixes:** Include `suite_on_head` executed IDs in `cache_key()` for `candidate_on_head` and `suite_on_variant` to prevent cross-suite cache poisoning; propagate `sandbox.network_denied` across warm cached `hermetic` replays; fix `$if windows` cross-compilation in `cg/runner/phase.v` across all editions.
- **CLI, memory & installer hardening:** Reject `NaN`/`Inf`/out-of-range `--elapsed-seconds`, output aliasing (`--dispositions == --witness`), and symlink/existing temp targets (`O_CREAT|O_EXCL`) in `cg card`; fix `-gc none` leaks in public `cg/runner/git_ops.v` helpers, `mounts_digest()`, `LoadedConfig.destroy()`, `IntakePacket.destroy()`, Windows `copy_file_fallback()`, and Pro `sched.copy_patch()`; replace stripped `-prod` `assert`s with explicit panics; clean `~/.agents/skills/countergreen` in `install.sh --uninstall`.
- **CI, verification & docs hygiene:** Fix broken `#anchor` links in `references/`, add public Markdown `#anchor` + anti-overclaim audit in `ci.yml`, add single-build `--free-bin` Free export and Windows/macOS `cross-check`, expand `vlint.toml` to 89 active rules, and clean all Python `ruff` (`E9,F,B`) diagnostics.

## v0.4.0 (2026-12-19)

- **Native Rust (`cargo`, `cargo-nextest`) and V (`v_test`) adapters & Free ergonomics:** Added `cargo`, `cargo-nextest`, and `v_test` (auto-injecting `-nocolor -stats` + `VJOBS=1` with worktree-independent `<rel_path>::<fn>` IDs) native adapters, bounded 1-minimal `cg shrink` (with LSan-clean JSON encoding under `-gc none`), Free `cg handoff --owner-accepted` (DRIFT `0.3` draft + stub outside `.drift/`), and Vitest `disabled` status support.
- **Sibling-triage workflow, benchmark & hygiene:** Added bounded post-intake `references/sibling-triage.md`, V sibling-caller intake tests, P1-05 equal-budget blind review benchmark harness, zero `vlint` warnings (`mem-double-map-perf` cleanup), black-box CLI rule, and tightened `SKILL.md` readability and frontmatter budget.

## v0.3.0 (2026-12-13)

- **Unified `countergreen.witness/2` & `countergreen.replay@2` milestone:**
  Ships the full v2 architecture (`S1–S5-compat` + `U1–U3`): read-only CoW
  target isolation, unified `countergreen.witness/2` contract, total V↔MIT
  derivation, `cg init` / `cg card`, L0/L1/L2 Review Card presenter, isolated
  `skills/countergreen/` bundle for `skills.sh`, and zero-binary MIT
  `mode: verifier` in `action.yml`.

## v0.2.4 (2026-12-13)

- **100% read-only target & independent CoW attempts (S1):** Replaced
  `git worktree add/lock/prune` on the target `.git/` with external object
  materialization (`read-tree` + `checkout-index` using an external index),
  immutable lower trees + fresh CoW/reflink (`FICLONE` / `copy_file_range`)
  upper + scratch per individual repeat attempt, and dependency-directory
  skipping on `--from-working-tree`. Verified against truly read-only target
  checkouts + `.git/` with 0 LSan leaks under V `-gc none`.
- **Unified `countergreen.witness/2` contract (S2):** Replaced the
  `record/1 + receipt/2` replay dualism with a single closed, self-contained
  `schemas/countergreen-witness.schema.json` (`subject`, `policy.effective` +
  `policy_sha256`, `oracle` with `selected_span`/`source_relation`,
  `phases[].attempts[]` raw observations, derived `conclusion` with closed
  `reason_code`, and `--dir` CAS `attachments[]`). Removed duplicate typed
  receipt validators and `legacy_multibyte_divergence`, keeping `record/1`
  isolated for `stryker_triage` / `budget_plan` and legacy read-only checks.
- **Total `V ↔ MIT` derivation & epistemic fixes (S3):** Single total derivator
  (positives and non-positives) in `cg/classify/classify.v` and
  `verifier/cg_verify.py`, inverted automaton (`candidate_on_head` before
  `suite_on_variant`), decoupled BASE/HEAD attribution (`base_relation` preserves
  valid HEAD defects on local BASE errors or `different_check_or_signature`),
  positive controls (`--control-test-id`) gating `EXCEPTION_FAIL`, real
  multisets in adapters/combined runs, and identical JSON parsing limits
  (lone UTF-16 surrogates, depth 64).
- **3-level cache, batch intake & per-attempt arena (S4-tech):** Materials CAS
  (`materials/<tree_sha>`), observation caching extended to all phases including
  `--mount-ro` (with streaming SHA-256 mount digests and explicit
  `cached_observation: true`), `git cat-file --batch` + batched `git grep` in
  `cg/intake` (`< 0.5 s` on medium repos), per-attempt arena in `cg/runner/phase.v`,
  and parallel `V || MIT` verification in `scripts/review_replay.py`.
- **`evidence/1` projection `countergreen.replay@2` (S5-compat):** Defined
  `schemas/evidence/1/countergreen.replay@2.schema.json` (single native role
  `witness`, 7-key closed `result`, univocal canonical manifest `context.execution`,
  `@1` frozen for legacy) synced across `scripts/export_evidence.py`, `assertide`,
  and `drift` with zero `.drift/` runtime dependency.
- **Review Card `/2` (L0/L1/L2) & L0-first demo (U1):** Added MIT presenter
  `scripts/review_card.py` (15-second L0 punchline, positive control visible,
  BASE blob exception hunt, `<details>` L1/L2, light 2-column `owner_question`,
  1-line `no_offer` receipt, automatic refusal when `V != MIT`) and updated
  `scripts/cg_demo.py` to L0-first without silent `local_trusted` fallback.
- **Honest `cg init` & AI Agent Contract (U2):** Added read-only `cg init`
  (`--write`, named immutable `--profile starter` in `examples/profiles/starter.toml`),
  BASE-commit `.countergreen/` policy loading with fail-closed `policy_modified_by_head`
  abstention, closed structured JSON `next` + verbatim `card_l0` even on error,
  and updated `SKILL.md` (fixed `$PATH` shadowing bug, added R2-sibling wedge,
  verified with `validate_skill.py` and `tarebeam inspect`).
- **S4 pilot unblock & decoupled CI prover (U3):** Aligned version `0.2.4` and
  `COUNTERGREEN_VERSION`, switched complimentary Enterprise OSS Grant contact to
  GitHub Issues (`rad-ox/countergreen/issues/new`), upgraded
  `templates/workflows/countergreen-shadow.yml` to decoupled single-input JSON
  `workflow_dispatch` (unblocking macOS), added timed `cg card` (`cmd/cg/cmd_card.v`
  + `scripts/cg_card.py`), and amended `S4-PILOT-PROTOCOL.md`,
  `S4-RECRUITMENT-KIT.md`, `dispositions.template.json`, and `evals/s4_shadow_pilot.py`
  with separate `owner_question` denominator, 10-offer verdict floor, and
  30-commit historical `cg intake` cohort pre-qualification.

## v0.2.3 (2026-12-12)

- **Replay runner config & unborn-HEAD epistemic error:** [`scripts/review_replay.py`](../scripts/review_replay.py)
  accepts external `--config` / `--runner` profiles (reusing `examples/runners/v-hermetic.toml`,
  never loading candidate repo files as trusted policy), and
  [`scripts/worktree_snapshot.py`](../scripts/worktree_snapshot.py) clarifies why
  an existing local BASE commit is required instead of an empty tree.
- **Static Linux binaries:** `make dist` and `make install` default to static
  linking on Linux (`STATIC=0` opts out); release-build CI verifies the packaged ELF.
- **Advisory GitHub Action:** The SHA-pinned composite [`action.yml`](../action.yml)
  refuses `pull_request_target` and `untrusted_pr`. See the
  [setup guide](workflows/github-actions.md).
- **Opt-in Rust scope planner:** [`scripts/cg_rust_scope.py`](../scripts/cg_rust_scope.py)
  includes transitive reverse dependencies, widens conservatively, supports a
  read-only `CARGO_HOME`, and defaults to private per-phase targets.
- **Offline replay evidence:** [`scripts/export_evidence.py`](../scripts/export_evidence.py)
  exports `evidence/1` (`countergreen.replay@1`) with pinned MIT schemas and an
  RFC 8785-based external ID. `cg_verify.py` verifies snapshots of the same
  bytes used for export, avoiding input TOCTOU races. DRIFT `--evidence-in`
  parity is covered by integration tests.
- **Cargo Mutants triage:** `cg triage --format cargo-mutants` reads
  `outcomes.json`, preserves raw statuses, keeps timeouts non-actionable,
  and only reports PR-ready findings when test provenance is verified.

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
  `.github/CONTRIBUTING.md`, `.github/CODE_OF_CONDUCT.md`, `VERSION`, `make install`,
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
