# S4 external shadow pilot

For maintainer outreach, cohort pre-qualification, complimentary Enterprise OSS
grant details, and the starter disposition log, see
[`S4-RECRUITMENT-KIT.md`](S4-RECRUITMENT-KIT.md) and
[`dispositions.template.json`](dispositions.template.json).

## Cohort and authority

Recruit maintainers of **2–3 real external repositories** with active PRs and
green CI. No `.drift/` installation or changes are required. Run for **14 days**
in shadow mode: an eligible PR has a green baseline, reviewable pinned base and
head, and a suite that can run in a qualified sandbox. Log every eligible PR
before deciding whether to suggest a test; record exclusions and reasons.

The pilot does not block checks or merges. Do not write to PR branches, push,
merge, approve, or apply candidate tests on a maintainer's behalf. The
maintainer decides whether a test is useful; tool evidence and cards keep
`owner_decision: null`. Historical CI replays and fixture ablations are
mechanical evidence only, not external maintainer participation.

## Setup and execution

1. Pin a Countergreen release version and use its Free `cg` plus the separate
   `verifier/cg_verify.py`. Copy
   [`templates/workflows/countergreen-shadow.yml`](../../templates/workflows/countergreen-shadow.yml)
   to `.github/workflows/` on a trusted branch. Configure
   `COUNTERGREEN_REPOSITORY` and `COUNTERGREEN_VERSION` as described in the
   template. Keep `workflow_dispatch`, read-only permissions, and
   `continue-on-error`; never use `pull_request_target` or make it required.
   The workflow decouples proposer (which can run on macOS or any workstation)
   from the Linux hermetic `bwrap` prover via a single `witness_request` JSON
   input — no patches need to be committed to a trusted branch. Cite an
   unchanged oracle at the actual PR base (`base_ref`).
2. Run `cg init --repo-root <repo>` (read-only by default) to inspect runners
   and runtime qualification, then commit reviewed `.countergreen/policy.toml`
   and `.countergreen/runners/*.toml` on the trusted base branch (or pass the
   named immutable `--profile starter`). On PR reviews, policy is loaded
   strictly from the BASE commit: if PR HEAD touches `.countergreen/`,
   Countergreen abstains fail-closed (symmetric with `source_modified_by_head`).
   `cg doctor --json` checks Linux namespace isolation; require
   `runtime.hermetic_qualified: true`. Before day 1, pre-qualify each candidate
   repository by running `cg intake --json` across its last 30 commits to verify
   real `callee_consumers` and unchanged BASE oracle density, and confirm the
   chosen runner passes the real suite inside the qualified sandbox. Stop if
   either check fails. Use disposable, least-privilege environments and do not
   expose credentials or broad host mounts.
3. Use a clean, dedicated clone of each repository with no linked worktrees and
   no concurrent writers. Keep the reviewed manifest, patches and outputs
   outside those clones. Each manifest job represents an eligible PR with a
   replay to run; record eligible PRs with no offer in the pilot log. For
   example, `pilot/prs.json` could contain:

   ```json
   {
     "jobs": [{
       "id": "example-42",
       "repo": "repos/example",
       "base": "BASE_COMMIT_SHA",
       "head": "HEAD_COMMIT_SHA",
       "config": "repos/example/.countergreen/config.toml",
       "sandbox_profile": "hermetic",
       "adapter": "pytest_junit",
       "repeats": 2,
       "test_cmd": "python3 -m pytest -q tests",
       "variant_patch": "inputs/42-variant.diff",
       "candidate_patch": "inputs/42-candidate.diff",
       "candidate_cmd": "python3 -m pytest -q test_review_candidate.py",
       "expected_source_kind": "spec",
       "expected_source_ref": "docs/contract.md",
       "expected_source_blob_path": "docs/contract.md",
       "expected_source_blob_rev": "BASE_COMMIT_SHA",
       "expected_source_quote": "Replace this with the exact unchanged contract text.",
       "env_set": ["TERM=dumb"]
     }]
   }
   ```

   Replace the placeholders with reviewed content. Repository, config, patch
   and expected-source file paths are relative to the manifest; `mount_ro`
   entries, if necessary, are explicit `HOST:GUEST` mounts (for example, an
   offline `GOMODCACHE`, `CARGO_HOME`, or Countergreen `scripts/reporters`
   directory). Set `timeout` in seconds if not supplied by the runner/config.
   For `go_json` and `tap` suites whose output exceeds the 16 KiB native
   default, set `max_output_bytes` explicitly (integer in `1..16777216`, e.g.
   `2097152`); `go test` requires `-count=1` for genuine repeats (native
   `go_json` replay injects it on direct `go test` commands). If a huge
   parameterized suite produces a report over the 16 MiB capture cap
   (`failure_signature: "report_over_limit"`), do not raise the cap; run an
   explicit scoped test selector covering the changed module and disclose the
   narrower suite scope in evidence limits. Omit `variant_patch` for a defect
   witness. For unresolved policy use `expected_source_kind: "owner_question"`,
   a `policy_question`, and at least two `policy_option` strings in
   `label::acceptance criterion` syntax. Do not treat a governing document
   edited by HEAD as independent evidence.
4. From the pinned Countergreen checkout, run:

   ```sh
   python3 -B evals/s4_shadow_pilot.py \
     --cg-bin .build/cg --verifier-bin verifier/cg_verify.py \
     --manifest pilot/prs.json --out pilot/report.json --cards-dir pilot/cards
   ```

   Use new output filenames. The runner pins refs, emits `countergreen.witness/2`
   CAS bundles (`--dir`), verifies every bundle in parallel across native V and
   the independent MIT verifier (`V || MIT`), and renders frozen `review_card/2`
   cards only when `V == MIT` parity holds. Maintainers can record timed
   dispositions with `cg card --dir <bundle> --pr-id <id> --dispositions <file>`.
   Without `--cards-dir` it still renders cards but does not retain them. Exit
   `1` means a job or post-run cleanliness check failed; keep that report and
   investigate, rather than counting it as a successful job. Exit `2` means
   invocation, preflight or report writing failed. Report and card files are not
   permission to publish repository data. Preserve only approved artifacts.

## Pre-registered S4 → S5 decision

Record one row per eligible PR (frozen card version: `review_card/2`): proof
status and semantic status, `offer_kind` (`test_candidate`, `owner_question`, or
`no_offer`), the maintainer's single-choice disposition (`accepted_test`,
`confirmed_defect`, `intended_behavior`, `rejected`, or `pending`), elapsed
**human** review minutes added by Countergreen (measured via `cg card` or logged
explicitly; report missing times explicitly — never impute them to `0`), and any
unauthorized edit or merge. Keep **`owner_question` in a separate denominator**
(`owner_question_prs`, `owner_question_resolved`) so settling an ambiguous policy
question as `intended_behavior` never penalizes candidate test acceptance
(`test_offered_prs`). Keep **confirmed defects** separate from **test adoption**:
deduplicate multiple witnesses of the same underlying defect, report confirmed
defects per 100 eligible PRs, and break them down by attribution
(`introduced_candidate`, `preexisting_candidate`, `unknown`).

Count evidence completeness separately across distinct denominators: expected
pairs, received pairs, coherent pairs, `V ↔ MIT` parity, and dual acceptance
(because two rejects can agree). Log eligible no-offer PRs without inventing a
witness. A missing or incomplete pair for an offered witness is an evidence
failure, not a no-offer review. Report **95% Wilson confidence intervals**
alongside every point estimate and pre-registered threshold so sample
uncertainty stays visible (for example, `10/20 = 50%` carries a Wilson 95% CI
of `29.9%–70.1%`).

Runner median and nearest-rank p95 are machine wall time per job (replay,
verification and rendering), not a proxy for human review time. For human
attention cost, report the median **across all eligible PRs** AND separately
**across PRs with an offer or finding** (so numerous zero-minute no-offer PRs
cannot mask laborious offer reviews). Snapshot checks compare Git status, HEAD,
and worktrees; they do not prove absence of transient changes, ignored-file
writes, or remote effects. Check access and PR audit logs separately for
unauthorized activity.

**Internal non-gating omission audit (`rad-ox` side, zero maintainer burden):**
independently review a pre-registered random sample of `min(N, max(5, ceil(0.2 * N)))`
eligible no-offer PRs (stratified by repository/route) and run a 30–60 day
retrospective check for follow-up bug fixes or reverts touching the same files.
Do not impose silent-sample auditing on external OSS maintainers, and do not
interpret `0/5` omissions as proof of high recall (Wilson 95% upper bound is
`43.4%`).

Promote only if **all** gates hold:

| Gate | Threshold |
|---|---|
| Independent adoption | At least **2 external maintainers** install without assistance |
| Eligible reviews | At least **20 PRs**, targeting **30** during the 14-day pilot |
| Human test acceptance | At least **50%** of distinct offered candidate tests (`test_offered_prs`, excluding `owner_question_prs` which are tracked separately) are accepted by maintainers (report with Wilson 95% CI and confirmed defects separately); pending test offers remain in the denominator; **minimum offer floor: ≥ 10 `test_offered_prs`** (below 10, `gate_decision: "extend_pilot_insufficient_offers"` — extend rather than declare pass/fail) |
| Added human review time | Median **≤ 5 min/PR** across eligible PRs (report separately for offered PRs and disclose missing times); collect times via `cg card` before making a promotion claim |
| Authority | **0** unauthorized edits or merges |
| Evidence | **100%** `countergreen.witness/2` bundle integrity, V↔MIT parity, and dual acceptance on every emitted witness; frozen `review_card/2`; eligible no-offer PRs logged without manufacturing gaps |

No offers (or fewer than **10** `test_offered_prs`) means extend the pilot (`extend_pilot_insufficient_offers`), not pass or fail. Any missing gate freezes S5.
If acceptance (at `test_offered_prs >= 10`) is **below 25%** or there are **zero external repositories after
60 days**, keep Countergreen a niche skill and keep S5 frozen.
