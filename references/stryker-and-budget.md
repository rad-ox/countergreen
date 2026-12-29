# Mutation triage and additions-only budget

## Triage a BYO mutation report

Run against the authorized checkout at `head`. Supply the existing Stryker v1/v2 JSON report and a unified diff from `base..head`, or use explicit head-side ranges:

```sh
python3 scripts/stryker_triage.py \
  --repo-root checkout \
  --report review-inputs/mutation.json \
  --diff review-inputs/changes.diff \
  --test-manifest review-inputs/report-test-hashes.json
```

The Free CLI accepts the same triage inputs. Select `cg triage --format pit` for
PIT `mutations.xml`, or `cg triage --format mutmut` for mutmut JSON. Omit
`--format` to read Stryker. Preserve native status spellings (for example
`TIMED_OUT` and `timeout`); neither timeout is a kill or survival. For native
reports, include a matching `--report-rev` and test hashes to establish freshness
when the report does not supply source evidence.

In place of `--diff`, use repeatable `--lines` arguments, for example `--lines src/catalog.js:12-16,25-28`. Include `--report-rev` with the full report-time commit SHA when available. The test manifest maps repository-relative paths to report-time SHA-256 values; alternatively, use repeatable `--expected-test-sha256 path=digest` arguments. Do not compute a new manifest from the current checkout and present it as report-time evidence.

- Scope is head-side file and line overlap. A hunk with no new-side lines anchors deletions in a retained file to the neighboring head lines (the new-side start and following line, clamped to at least 1). Fully deleted files have no head-side range.
- `provenance` records `sources_checked` (in-scope report files selected for byte comparison), `test_files_checked` (readable files compared with report-time hashes), `revision_checked` (whether a supplied report revision was compared with Git `HEAD`, not whether it matched), and `scope_files_missing_from_report` (sorted scoped paths absent from the report).
- `usable_for_pr: true` requires a non-stale report, at least one source checked, and verified test-suite provenance (at least one test hash checked, with no mismatches or missing inputs). Include the relevant test files, fixtures, and test configuration in the report-time manifest; unlisted inputs are not checked. Without test hashes, matching source is diagnostic only and no mutants are actionable.
- A source or test hash mismatch, missing checked file, or mismatched or unverifiable supplied report revision makes the report stale and unsuitable for PR evidence. `--allow-stale` retains diagnostics but does not restore `usable_for_pr` or actionability.
- Raw statuses and `by_status` labels stay verbatim. `Survived` and `NoCoverage` can seed a scoped hypothesis when actionable. `Timeout` means the run did not establish a test verdict: it is never promoted to `Killed` or `Survived`.
- Read the `stryker_triage` record on standard output by default. Use `--out` only at an explicitly chosen path for a `generated` artifact. Replay a selected hypothesis with the real suite; report triage does not establish a `gap_witness`.

## Rank test additions under a budget

Provide candidate additions with unique `id`, `baseline_status`, numeric `cost`, `cost_basis`, and `covers`. Each coverage entry is a `{ "risk_id": "...", "priority": "P1" }` object. An optional top-level `risks` array of the same objects declares risks that may lack a candidate. Use one cost unit consistently, e.g. median incremental milliseconds on the same runner. Use `measured` only for an observed incremental cost and `estimated` for a projection.

```sh
python3 scripts/budget_select.py --input - --budget 80 --exact-limit 20 <<'JSON'
{
  "candidates": [
    {
      "id": "item-2-name",
      "baseline_status": "clean",
      "cost": 45,
      "cost_basis": "measured",
      "covers": [{"risk_id": "wrong-item-projection", "priority": "P1"}]
    },
    {
      "id": "missing-item-status",
      "baseline_status": "clean",
      "cost": 55,
      "cost_basis": "estimated",
      "covers": [{"risk_id": "wrong-missing-item-status", "priority": "P2"}]
    }
  ]
}
JSON
```

- Only clean baselines are eligible: exclude `flaky`, `already_red`, and `inconclusive`. Candidates that individually exceed the budget or cover no risk do not count toward the cutoff.
- Maximize the distinct risks covered lexicographically: first `P1`, then `P2`, then `P3`. No number of `P2` or `P3` risks offsets losing one `P1` risk. `exact` searches eligible subsets up to `--exact-limit` (a positive integer). Above it, `greedy_heuristic` picks by lexicographic marginal gain with deterministic tie-breaking; it does not certify optimality.
- Use `selected`, `excluded`, and `uncovered_risks` for review. Keep `measured_cost` and `estimated_cost` separate even though both count toward `total_cost`. Standard output is the default; `--out` requests a `generated` record and refuses to overwrite the `--input` file, including through an alias.
- `mode` is always `additions_only`. A cost, uncovered risk, or unselected candidate never justifies deleting or pruning an existing test.

## Replay and review in Shadow CI

On a hermetic `bwrap` runner, repeat `--env-pass KEY` for non-secret host inputs
or `--env-set KEY=VALUE` for explicit overrides, such as `TERM=dumb` and
`COLUMNS=80`. Secret-like keys are rejected. Use `--adapter go_json` for
`go test -json` or `--adapter tap` for TAP 13/14 on standard output. Build
failures, bailouts, and zero tests are not assertion failures.

For a human-readable receipt, run `cg verify receipt.json --as md` or
`python3 verifier/cg_verify.py receipt.json --as md`. See the
[Shadow CI template](../templates/workflows/countergreen-shadow.yml) for a
non-blocking example and the [edition command matrix](../EDITIONS.md#2-command-matrix)
for Free, Pro, and Enterprise capabilities.
