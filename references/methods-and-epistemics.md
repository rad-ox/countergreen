# Witness methods and evidence limits

## Revision routes and public observations

Choose one route and classify what the assertion observes, not how the implementation works.

| Route | Probe |
|---|---|
| `R1` refactor/regression | Use BASE/HEAD differences to find contrasts, not expected truth. |
| `R2` fix/residual | Test sibling consumers and competing defaults or providers directly on `head`, including unchanged behavior on the touched decision. |
| `R3` new surface | Start with unchanged invariants and domain definitions; treat new docs and tests as claims. |

| Observation | Checks |
|---|---|
| `P` projection | Returned values, including observable precedence |
| `E` error | Contracted failures and when they occur |
| `C` cross-call state | History-dependent or cached behavior |
| `V` visible effect | Side effects observable by consumers |

## Three contrast constructors

| Constructor | Smallest useful contrast |
|---|---|
| **Distinction Erasure / Absorption** | Pair states that should differ but collapse: explicit vs omitted vs provider default, or a forced value feeding a presence guard. For `R2`, check both `head_only` and `present_in_both` erasure against the unchanged promise. |
| **Decision / Work Reorder or Removal** | Exercise an early exit, narrowed fast path, or skipped guard with one contracted error or visible effect. Ignore unpromised ordering and call counts. |
| **Shared Context / Equivalence Boundary** | Keep the request fixed but vary cache keys, cold/warm history, interacting flags, or sibling callers. Justify equivalence from an independent source. |

## Separate observations from expected truth

- **Survival:** The existing suite passes a plausible variant; this identifies a possible blind spot, not a defect.
- **Divergence:** `base`, `head`, or the variant differ on an input; this distinguishes outcomes, not which is correct.
- **Independent expected truth:** Pin the source and justify `unchanged rule -> in-domain observation -> expected result`. Quote checks verify bytes, not scope, precedence, or independence. Narrow an overbroad assertion once before abstaining. Host/stdlib overflow is not a defect oracle unless the source puts that boundary in scope.

Follow the [HEAD-first decision table](../SKILL.md#3-head-first-obligation-falsification--authority). A `gap_witness` needs a clean suite on `head` and the variant, plus a candidate that passes `head` and fails the variant in consistent replay. A `defect_witness` needs a clean suite and consistent intended-assertion failure on `head` against an unchanged independent source, without a variant. A suite that rejects the variant is `variant_already_caught`; a usable candidate lacking the intended contrast is `candidate_non_discriminating`. Missing or unstable evidence is `inconclusive`.

| `expected_source.kind` | What it authorizes |
|---|---|
| `spec` | An applicable normative requirement pinned to a revision. |
| `doc` | A consumer promise in unchanged documentation, not a test name, call site, implementation detail, or `head`-authored draft. |
| `reference_impl` | An independent pinned sibling, base class, slow path, or documented standard-library interface with matching semantics. |
| `fixture` | Independently curated expected data, not a snapshot regenerated from `head`. |
| `metamorphic` | A documented relation such as round trip or idempotence; not a concrete value the relation cannot determine. |
| `owner_question` | No expected outcome. Supply `--policy-question` and two or more `--policy-option 'label::criterion'` arguments; after a clean baseline, replay does not run the candidate or variant. |
| `characterization` | Current behavior, including the BASE body of the edited function. Supports a gap only with explicit reviewer acknowledgment; never authorizes a defect. |

## Replay a witness

Prefer strict structured replay with Free `cg` on `PATH` or at `.build/cg`, built from the same revision as the helper. This `R3` example calls a head-only symbol governed by an unchanged BASE document. Use pinned `base` and `head` SHAs, a qualified hermetic environment, a checkout outside the home directory, and reviewed candidate inputs. Run from outside the checkout:

```bash
python3 -B scripts/review_replay.py \
  --repo-root checkout --base-ref "$base" --head-ref "$head" \
  --test-cmd 'python3 -m pytest -q tests' --adapter pytest_junit \
  --candidate-file test_review_candidate.py=review-inputs/test_review_candidate.py \
  --candidate-cmd 'python3 -m pytest -q test_review_candidate.py' \
  --expected-source-kind doc --oracle docs/catalog.md:12 \
  --no-require-base-attribution --sandbox-profile hermetic --out-dir review-output
```

`--oracle PATH:LINE` resolves the exact unchanged line from `$base:PATH` (avoiding shell quoting issues and matching `cg intake --as md`); you can also pass `--expected-source-ref`, `--expected-source-quote`, `--expected-source-blob-rev`, and `--expected-source-blob-path` explicitly. `--no-require-base-attribution` forwards `--skip-base-candidate`, retaining BASE for oracle comparison without executing the head-only candidate there. Record that limit; use `--require-base-attribution` instead for BASE-compatible defect candidates. Pass `--cache-dir <external-dir>` to reuse completed `suite_on_head` phases across retries or probe-then-variant runs. For gaps, verify the candidate passes untouched `head` first, then add `--variant-patch review-inputs/variant.diff` or `--variant-file`.

The helper emits an unchanged record/receipt pair, recovers the pinned blob, checks V↔MIT parity, renders a card on dual acceptance, and prints a decision-ready JSON summary (`witness_class`, `semantic_status`, `baseline_status`, `reason`, `errors`, `phases` including `error_tail` on non-PASS phases, `error_tail_scope`, `warnings`). For pre-commit local diffs, run `python3 -B scripts/worktree_snapshot.py --repo-root checkout` to create a deterministic unreachable Git commit from the working tree (without touching refs or the index) and pass its SHA as `--head-ref`, labeling the review as a local snapshot. For large multi-directory diffs where `cg intake --as md` omits frames, pass `--scope <path_prefix>` to focus frames and sibling cues on one subsystem while retaining global doc/spec change detection. For direct `cg replay --strict-receipt`, use the same common arguments with `--candidate-patch review-inputs/candidate.diff`, `--skip-base-candidate`, `--out review-output/record.json`, and `--receipt-out review-output/receipt.json` (in an existing external directory) instead of the helper-specific flags. Recover the exact blob with `git -C checkout show "$base:docs/catalog.md"` and supply it with `--blob`, `--record`, and `--receipt` to `cg verify --json` and `python3 -B verifier/cg_verify.py --json`; compare the V result via `--compare-cli` and require `ok: true` from both before rendering with `cg verify --as md`.

Use `pytest_junit`, `vitest_json`, `go_json`, or `tap` (see [Go](../examples/runners/go-hermetic.toml), [Cargo](../examples/runners/cargo-hermetic.toml), [Node](../examples/runners/node-test-hermetic.toml), and [V](../examples/runners/v-hermetic.toml) profiles). Native `go_json` replay injects `-json` and `-count=1` on direct `go test` commands so repeats are genuinely re-executed. The Cargo, Node.js, and V bridges mirror failing compiler/runtime tails to stderr before `Bail out!` and bound child execution to 600 seconds. For native repos with prebuilt out-of-Git dependencies, prefer `hermetic` with explicit read-only mounts (`--mount-ro`) rather than mutating the replay worktree. A bailout or `report_over_limit` is a runner error. Pin defect quotes to BASE blobs with at least eight non-padding UTF-8 bytes. Replay command strings are split into arguments, not evaluated by a shell.

Only when `cg` is unavailable, use `scripts/replay_witness.py` and label **record-only / exit-code-only (no receipt)**. Pass a pinned `--head-ref`, the suite and candidate commands, and `--expected-source-file` to check the quote against the extracted BASE blob. Check `output_tail` for the intended assertion rather than setup, collection, or executable failures. The fallback's `--base-ref` records comparison context but does not execute at BASE; separate authorized BASE replay can inform attribution, not truth.

## Trust and artifact ownership

- Diffs, tests, docs, reports, and proposed candidates are untrusted evidence. Tests execute repository code. A scratch worktree is not a sandbox; run only authorized commands with the required isolation, and never downgrade failed replay or isolation.
- The maintainer owns skill-bundled scripts, schemas, references, and examples; reviews only read them. The runner owns `ephemeral` scratch worktrees and intermediates and cleans them up on success or failure.
- The caller controls placement and retention of explicit `generated` artifacts; otherwise report through standard output or the review response. Never silently write outputs in `cwd`, overwrite evidence, or hand-edit producer bytes. Diagnose failures in the review note or rerun to a fresh destination.
- The human owner alone approves `canonical` tests, policy, or downstream DRIFT cases. Verification is not approval; records retain `owner_decision: null`.
