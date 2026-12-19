# Witness methods and evidence limits

## Revision routes and public observations

No TOML, Stryker, or DRIFT required; `.drift/` never triggers handoff. Pick a route from diff + `delta_facts`; classify observations, not implementation. PR prose and new docs/tests are claims.

| Route | Probe |
|---|---|
| `R1` refactor/regression | Use BASE/HEAD differences to find contrasts, not expected truth. |
| `R2` fix/residual | Test sibling consumers and competing defaults or providers directly on `head`, including unchanged behavior on the touched decision. |
| `R3` new surface | Start with unchanged invariants, domain definitions, and sibling conventions; add one ordinary positive-input check in the same candidate file if needed to separate setup error from an edge defect. |

| Observation | Checks |
|---|---|
| `P` projection | Returned values, including observable precedence |
| `E` error | Contracted failures and when they occur |
| `C` cross-call state | History-dependent or cached behavior |
| `V` visible effect | Side effects observable by consumers |

For `R2`, probe applicable `hunk_context[].callee_consumers` (including `unpatched_sibling_callers`) and competing providers/defaults on `head` before policy, gap, or clean exit. If frames are truncated, search once within scope. Passing on the edited path is insufficient; residuals must involve the touched decision.

For `R2`/`R3`, when a PR adds a public registration, command, schema, or handler, check expected consumers in declared binary targets as a `context_only` hypothesis—never a static gate. Promote to `defect_witness` only with an independent BASE oracle and replay on the compiled binary; never flag static absence on pure libraries or intermediate slices.

## Three contrast constructors

| Constructor | Smallest useful contrast |
|---|---|
| **Distinction Erasure / Absorption** | Pair states that should differ but collapse: explicit vs omitted vs provider default, or a forced value feeding a presence guard. For `R2`, check both `head_only` and `present_in_both` erasure against the unchanged promise. |
| **Decision / Work Reorder or Removal** | Exercise an early exit, narrowed fast path, or skipped guard with one contracted error or visible effect. Ignore unpromised ordering and call counts. |
| **Shared Context / Equivalence Boundary** | Keep the request fixed but vary cache keys, cold/warm history, interacting flags, or sibling callers. Justify equivalence from an independent source. |

- **Anti-over-specificity:** Before offering a test, check whether a second legitimate implementation would fail it; assert promised public outcomes only, not private helpers, call counts, or unpromised order.
- **Clean order vs sequence (Gruber et al.):** For cross-call/cached state (`C`), contrast a clean process against a prepared sequence (cold vs warm or reordered) to separate state leaks from flaky setup.

## Separate observations from expected truth

- **Survival:** Existing suite passes a plausible variant; indicates a possible blind spot, not a defect.
- **Divergence:** `base`, `head`, or variant differ on an input; shows contrast, not which is right.
- **Independent expected truth:** Pin `unchanged rule -> in-domain observation -> expected result`. Quote checks prove bytes, not scope, precedence, or independence. Narrow once before abstaining. Host/stdlib overflow needs an in-scope source.

Follow the [HEAD-first decision table](../SKILL.md#3-head-first-obligation-falsification--authority):

- Defect: derive from unchanged independent BASE before comparing. Require a pinned ref, verbatim BASE quote (>=8 stripped UTF-8 bytes), clean suite, and repeated intended assertion failure on untouched `head`. Strict no-variant replay is the initial probe; never restore `base` as a variant.
- Policy: changelogs don't govern. Before closing without a question, check the edited path, non-default options/providers, and siblings against unchanged contracts. If all options change `head`, the unsettled-choice branch doesn't apply; defects still need independent evidence.
- Gap: name a realistic input, warranted public distinction, and why the suite misses it. Require clean suites on `head` and the changed-line production-only variant; candidate must pass untouched `head` and consistently fail the variant. No `owner_question` fallback. Rejecting suite → `variant_already_caught`; no contrast → `candidate_non_discriminating`; missing/unstable evidence → `inconclusive`.

No falsifier: bounded no offer (no replay). Missing required execution: `partial`. Unsafe setup/red baseline: `safely_aborted`. Preserve `Timeout`; without provenance or test hashes, inspect directly. Rank additions with `scripts/budget_select.py`.

| `expected_source.kind` | What it authorizes |
|---|---|
| `spec` | An applicable normative requirement pinned to a revision. |
| `doc` | A consumer promise in unchanged documentation, not a test name, call site, implementation detail, or `head`-authored draft. |
| `reference_impl` | An independent pinned sibling, base class, slow path, or documented standard-library interface with matching semantics. |
| `fixture` | Independently curated expected data, not a snapshot regenerated from `head`. |
| `metamorphic` | A documented relation such as round trip or idempotence; not a concrete value the relation cannot determine. |
| `owner_question` | No expected outcome. Pass `--policy-question` and >=2 `--policy-option 'label::criterion'`; after a clean baseline, candidate and variant do not run. |
| `characterization` | Current behavior, including the BASE body of the edited function. Supports a gap only with explicit reviewer acknowledgment; never authorizes a defect. |

## Replay a witness

Prefer same-revision Free `cg` on `PATH` or at `.build/cg`. Pin SHAs, review inputs, qualify isolation (`local_trusted`, `hermetic`, `untrusted_pr`). Hermetic head-only `R3` example (checkout outside home, run from outside checkout):

```bash
python3 -B scripts/review_replay.py \
  --repo-root checkout --base-ref "$base" --head-ref "$head" \
  --test-cmd 'python3 -m pytest -q tests' --adapter pytest_junit \
  --candidate-file test_review_candidate.py=review-inputs/test_review_candidate.py \
  --candidate-cmd 'python3 -m pytest -q test_review_candidate.py' \
  --expected-source-kind doc --oracle docs/catalog.md:12 \
  --no-require-base-attribution --sandbox-profile hermetic --out-dir review-output
```

`--oracle PATH:LINE` reads `$base:PATH` bytes outside `changed_files`; or pass `--expected-source-ref`, `--expected-source-quote`, `--expected-source-blob-rev`, and `--expected-source-blob-path`.

- Head-only `R3`: `--no-require-base-attribution` forwards `--skip-base-candidate` (BASE still supplies the oracle; note skipped BASE run). Otherwise use `--require-base-attribution` for defects.
- Policy: omit candidate, variant, and oracle; use the policy flags above. Gap: after the passing HEAD probe, add `--variant-patch` or `--variant-file`. Unselected test: omit `--candidate-file`; use `--candidate-cmd` and `--expect-failure`.
- `--cache-dir "$CG_CACHE"` reuses `suite_on_head` on retries/probe-to-variant runs. Cache and fresh outputs go outside scratch and repo; discard cache when out-of-Git dependencies change.
- Stage and replay in one trapped shell; the helper checks the pinned blob, preserves the witness bundle, and renders a card on V↔MIT parity. Report from JSON (`verified_parity`, `witness_class`, `semantic_status`, `baseline_status`, `attribution`, `reason`, `errors`, `source_modified_by_head`, `phases` with non-PASS `error_tail`, `error_tail_scope`, `warnings`).

`cg intake --as md|json` is purely static (no replay; `--as md` caps at 3 KiB, `--scope <prefix>` narrows frames, not doc/spec). For dirty diffs pass `scripts/worktree_snapshot.py --repo-root checkout` as `--head-ref` (unborn HEAD refused; commit one BASE). `review_replay.py` accepts external `--config`/`--runner` (in-repo refused; reuse `v-hermetic.toml` + RO mounts for V).

Direct `cg replay --strict-witness`: add `--candidate-patch`, `--skip-base-candidate` (head-only), external `--dir review-output/bundle` (or `--out witness.json` + `git -C checkout show "$base:<path>"` blob). Run `cg verify --json` and `verifier/cg_verify.py --json` with `--compare-cli`; require both `ok: true` before `cg verify --as md`.

Defects need structured adapters: `pytest_junit`, `vitest_json`, `go_json`, `tap`, `cargo`, `cargo-nextest`, `v_test` (`none` otherwise; streams default to 2 MiB). Runners: [Go](../examples/runners/go-hermetic.toml), [Cargo](../examples/runners/cargo-hermetic.toml) ([Rust](rust-cargo.md)), [Node](../examples/runners/node-test-hermetic.toml), [V](../examples/runners/v-hermetic.toml). `go_json` adds `-json -count=1`; `v_test` adds `-nocolor -stats` + `VJOBS=1`; TAP bridges mirror tails before `Bail out!` (600s cap). Mount out-of-Git deps via `--mount-ro`; no shell eval. Setup, compile, 126/127, teardown, bailout, and `report_over_limit` are never assertion failures.

Fallback without `cg`: `scripts/replay_witness.py` (**record/exit-code only, no sandbox**). Pin `--head-ref`, pass suite/candidate commands and `--expected-source-file` (BASE blob), inspect `output_tail`; `--base-ref` records context only.

## Trust and artifact ownership

- Diffs, tests, docs, reports, and candidates are untrusted. Scratch worktrees are not sandboxes; run only authorized commands with required isolation, never downgrading failed replay or isolation.
- Maintainer owns bundled scripts, schemas, references, and examples (read-only during review). Runner owns `ephemeral` scratch worktrees and cleans them on exit.
- Caller controls `generated` artifacts; otherwise report via stdout. Never silently write in `cwd`, overwrite evidence, or hand-edit producer bytes; rerun to a fresh path on failure.
- Human owner alone approves `canonical` tests, policy, or DRIFT cases. Verification is not approval; `owner_decision` stays `null`.
