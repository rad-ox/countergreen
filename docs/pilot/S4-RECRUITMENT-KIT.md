# S4 External Shadow Pilot — Low-Friction Recruitment & Onboarding Kit

Companion to [`S4-PILOT-PROTOCOL.md`](S4-PILOT-PROTOCOL.md) for recruiting **2–3 external OSI-licensed open-source repositories** into the pre-registered 14-day shadow pilot.

---

## 1. Proof-First Wedge: R2-Sibling Gaps on Green CI

Open-source maintainers do not need another style linter or noisy PR bot. The concrete problem Countergreen targets first is the **R2-sibling regression**: a PR fixes one code path with green CI, while an untouched sibling path or caller still violates the same unchanged contract.

### Reference public case: [`pydantic/pydantic-settings#1222`](https://github.com/pydantic/pydantic-settings/issues/1222)

- **Green baseline:** PR `#1204` (`d70bba160d`) fixed container-level `TypeAliasType` annotations (e.g. `Values[FruitsEnum]`) under `env_parse_enums=True`, and CI stayed green.
- **Sibling gap caught on `main`:** Countergreen intake surfaced untouched sibling enum resolution paths in `sources/utils.py`, exposing that enum-level `TypeAliasType` (`FruitAlias = TypeAliasType('FruitAlias', FruitsEnum)`) still failed across scalar env, `list[FruitAlias]`, `Values[FruitAlias]`, exploded nested env (`NESTED__FRUIT`), and CLI `--fruit` / `--help`.
- **Why this anchors recruitment:** One minimal, self-contained reproduction grounded in the repository's own unchanged behavior demonstrates value in under 60 seconds without modifying a single PR or branch.

---

## 2. Maintainer Safety & Attention Contract

Every recruited repository runs strictly under the boundaries in [`S4-PILOT-PROTOCOL.md`](S4-PILOT-PROTOCOL.md):

| Guarantee | Pilot contract |
|---|---|
| **Authority** | Read-only review cards with `owner_decision: null`. Zero commits, zero pushes, zero PR approvals/merges, zero edits to PR branches. |
| **Zero bot spam** | No automated PR comments, no required status checks, no `pull_request_target`, no `.drift/` installation. |
| **Isolation** | Hermetic Linux `bwrap` sandbox (`--unshare-net`, `runtime.hermetic_qualified: true`), disposable ephemeral scratch, SHA-256 verified Free binary (`./install.sh`), dual `V ↔ MIT` offline verification. |
| **Time budget** | ~5 minutes one-time setup on a trusted branch; target median **≤ 5 min/PR** added human review time across the 14-day window (measured explicitly — missing times are never imputed to `0`). |
| **Honest stop criteria** | Pre-registered gates: ≥ 2 external maintainers installing independently, ≥ 20 eligible PRs (target 30), ≥ 50% human test acceptance (reported with 95% Wilson CI; pending stays in the denominator), 0 unauthorized edits. Below 25% acceptance or 0 external repos after 60 days keeps S5 frozen. |

---

## 3. Complimentary Countergreen Enterprise OSS Grant

Participating maintainers of public OSI-licensed repositories are eligible for a complimentary **Countergreen Enterprise** license under Part III, Section 2 of [`LICENSE-BINARY`](../../LICENSE-BINARY) (see [`EDITIONS.md`](../../EDITIONS.md)):

- **Included capabilities:** `cg-pro` (`batch`, `minimize`, `blind` dual-compartment BASE review) and `cg-enterprise` (`untrusted_pr` rootless OCI isolation with explicit resource ceilings, plus `attest` OpenSSH-signed evidence attestations and signed policy/runner bundles verifiable offline by Free `cg verify`).
- **How to request:** Open a GitHub Issue at [`rad-ox/countergreen/issues/new`](https://github.com/rad-ox/countergreen/issues/new) titled `[OSS Grant] <owner/repo>` with the public repository URL and OSI license identifier.
- **Grant boundaries:** Issued per named public OSI-licensed repository (not private repos or internal commercial workloads); binaries must not be committed, publicly mirrored, or uploaded as downloadable CI artifacts; provided "AS IS" without commercial SLA obligations.

---

## 4. Cohort Selection & 10-Minute Pre-Qualification (2–3 OSS Repos)

Before sending any outreach, verify all four gates locally on a clean disposable clone (never touching the upstream repository):

1. **PR velocity:** ≥ 7–10 merged/open green PRs per 14 days so 2–3 repositories comfortably yield 20–30 eligible PRs.
2. **Offline hermetic suite:** Unit tests run cleanly offline inside `bwrap --unshare-net` in `< 2 min` with no cloud credentials or Docker-in-Docker.
3. **High R2-sibling surface:** Repositories with parallel entry points or adapters where partial fixes recur (e.g. env vs CLI vs nested config, scalar vs container types, sync vs async clients, JSON/TOML/YAML parsers, routers, validators).
4. **OSI license & responsive maintainer channel:** Clear Discussions/Issues or maintainer contact, plus an OSI-approved license for Enterprise OSS grant eligibility.

### Target 3-slot cohort mix

| Slot | Ecosystem & Adapter | Starter Profile | Ideal R2-Sibling Archetypes |
|---|---|---|---|
| **Slot 1** | Python (`pytest_junit`) | [`pytest-hermetic.toml`](../../examples/runners/pytest-hermetic.toml) | Settings/validation/CLI/HTTP libraries (warm anchor: `pydantic/pydantic-settings` or comparable Python libraries) |
| **Slot 2** | Go (`go_json`, `-count=1`, explicit `max_output_bytes`) | [`go-hermetic.toml`](../../examples/runners/go-hermetic.toml) | CLI/config/parser/routing/serialization libraries |
| **Slot 3** | TypeScript (`vitest_json`) or Rust (`tap` + [`cargo_tap.py`](../../scripts/reporters/cargo_tap.py)) | [`vitest-hermetic.toml`](../../examples/runners/vitest-hermetic.toml) / [`cargo-hermetic.toml`](../../examples/runners/cargo-hermetic.toml) | Schema validators, AST/CLI/config parsers, protocol codecs |

### 10-minute local pre-qualification (strictly offline on a dedicated clone)

```sh
# 1. Verify hermetic sandbox qualification (or use decoupled CI prover from macOS)
cg doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["runtime"]["hermetic_qualified"] is True'

# 2. Historical cohort pre-qualification: scan the last 30 commits for real callee_consumers & unchanged BASE oracles
git -C "$CLONE" rev-list --no-merges -n 30 HEAD | while read -r h; do
  cg intake --repo-root "$CLONE" --base-ref "${h}~" --head-ref "$h" --json \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(sys.argv[1][:8], "consumers=", sum(len(f.get("callee_consumers",[])) for f in d.get("hunk_context",[])), "unchanged_oracles=", sum(not s.get("modified_by_head") for s in d.get("source_spans",[])))' "$h"
done

# 3. Inspect read-only onboarding proposal (zero files written)
cg init --repo-root "$CLONE"

# 4. Run one hermetic replay + parallel V<->MIT verification against an unchanged BASE oracle
python3 -B scripts/review_replay.py --cg-bin cg \
  --repo-root "$CLONE" --base-ref "$BASE" --head-ref "$HEAD" \
  --test-cmd "$SUITE_CMD" --adapter "$ADAPTER" \
  --sandbox-profile hermetic \
  --candidate-file "$DEST=$TMP_CANDIDATE" --candidate-cmd "$CAND_CMD" \
  --expected-source-kind doc --oracle "$BASE_DOC:$LINE" \
  --out-dir "$FRESH_OUT"
```

Do not recruit a repository if its last 30 commits show near-zero `callee_consumers`/unchanged oracles, or if its baseline suite cannot pass cleanly inside the offline hermetic sandbox (local Linux `bwrap` or the decoupled GitHub Actions prover in `templates/workflows/countergreen-shadow.yml`).

---

## 5. Low-Friction Outreach Templates

Keep outreach short, factual, and strictly opt-in. Never post unsolicited comments on open PRs.

### Template A — Warm outreach (post-real finding, e.g. after `#1222`)

> **Subject:** Follow-up on #1222 — optional 14-day read-only shadow pilot (+ OSS Enterprise grant)
>
> Hi `<maintainer>`,
>
> I recently filed `#1222` (`<issue-url>`) showing that after `#1204` fixed container-level `TypeAliasType` (`Values[FruitsEnum]`) on green CI, enum-level `TypeAliasType` still failed across sibling env, nested env, and CLI paths.
>
> That repro came from **Countergreen** (`https://github.com/rad-ox/countergreen`), a read-only counterfactual review tool for green PRs focused on missed sibling paths and missing minimal test cases.
>
> We are running a pre-registered **14-day external shadow pilot** on 2–3 OSS repos and would love to include `<owner/repo>`:
> - **Zero bot noise / zero repo writes:** no PR comments, no required check, no `pull_request_target`, no `.drift/`, `owner_decision: null`.
> - **5-minute setup:** SHA-256 verified Free binary (`./install.sh`) or manual read-only `workflow_dispatch` workflow.
> - **Low maintainer effort:** for each offered review card (target ≤ 5 min/PR), just reply with one label (`accepted_test`, `confirmed_defect`, `intended_behavior`, or `rejected`) and approximate review minutes.
> - **Complimentary Enterprise OSS Grant:** participating public OSI-licensed repos receive a free Countergreen Enterprise license (rootless OCI `untrusted_pr` isolation, parallel batch/minimize/blind BASE review, and OpenSSH-signed attestations — see `LICENSE-BINARY` Part III §2).
>
> Happy to send the 5-minute quickstart if you'd like to try it; zero pressure either way.

### Template B — Cold outreach (with 1 offline-verified R2-sibling Review Card)

> **Subject:** Minimal missed sibling test case on `<owner/repo>` + optional 14-day shadow pilot
>
> Hi `<maintainer>`,
>
> While testing **Countergreen** (`https://github.com/rad-ox/countergreen`) offline against recent green PRs, it flagged an untouched sibling path on `<PR/commit>` against your unchanged `<oracle-path>` (attached below as a read-only, dual-verified Markdown Review Card — nothing was posted to your PRs or branches).
>
> For context, the same R2-sibling check recently surfaced `pydantic/pydantic-settings#1222` on green `main`.
>
> If that card looks useful, we're recruiting 2–3 public OSI-licensed repos for a **14-day read-only shadow pilot**:
> - No bot comments, no required checks, no write permissions, no config lock-in.
> - ~5-minute setup with a SHA-256 verified binary or manual `workflow_dispatch` workflow.
> - Single-choice feedback per offered card (`accepted_test` / `confirmed_defect` / `intended_behavior` / `rejected` + minutes).
> - Includes a complimentary **Countergreen Enterprise OSS grant** (`LICENSE-BINARY` Part III §2) for `<owner/repo>`.
>
> If you'd prefer not to participate, no reply needed — hope the minimal repro is useful on its own.

### Template C — 5-Minute Maintainer Quickstart & 1-Line Disposition Format

Send this once a maintainer opts in:

1. **Install independently** (satisfies the S4 independent-adoption gate):
   - Local Free binary: run `./install.sh` from a pinned [`rad-ox/countergreen`](https://github.com/rad-ox/countergreen/releases) release (SHA-256 verified) and check `cg doctor --json` reports `runtime.hermetic_qualified: true`.
   - Or GitHub Actions decoupled prover (works from **macOS** and any workstation without committing patches): copy [`templates/workflows/countergreen-shadow.yml`](../../templates/workflows/countergreen-shadow.yml) onto a trusted branch (`workflow_dispatch` with single JSON `witness_request` input, `permissions: { contents: read }`, `continue-on-error: true`), set `COUNTERGREEN_REPOSITORY` and `COUNTERGREEN_VERSION`, and optionally commit `.countergreen/` from `cg init --write` on BASE (or pass `"profile": "starter"`).
2. **Verify baseline once:** confirm your existing test suite passes inside the qualified hermetic sandbox before starting day 1 of the 14-day log.
3. **Log each eligible PR with `cg card` (timed single-key TUI/CLI) or 1-line format** (including `no_offer` PRs):
   ```sh
   cg card --dir "$WITNESS_DIR" --pr-id repo-pr-42 --dispositions pilot/dispositions.json
   ```
   Or manually:
   ```text
   <pr-id> | <test_candidate|owner_question|no_offer> | <accepted_test|confirmed_defect|intended_behavior|rejected|pending|no_offer> | <human_minutes or null> | <optional defect_key / attribution>
   ```
   - `accepted_test`: you would merge/keep the suggested candidate test.
   - `confirmed_defect`: the card exposed a real bug you want fixed (record a shared `defect_key` if two cards hit the same underlying bug so defect counts stay deduplicated).
   - `intended_behavior`: the code is right and the oracle/assumption did not apply.
   - `rejected`: unhelpful, noisy, or too costly to review.
   - `no_offer`: eligible green PR reviewed with no candidate offered (do not invent a gap).

---

## 6. Disposition Log & Automated Wilson 95% CI Scorecard

Copy [`dispositions.template.json`](dispositions.template.json) outside the target repository checkout and record one object per eligible PR (plus explicit `eligible: false` rows for exclusions):

- **Never impute missing times to `0`:** leave `"human_minutes": null` whenever timing was not captured.
- **Separate `owner_question` denominator & minimum offer floor:** tag policy questions with `"offer_kind": "owner_question"` so settling them as `intended_behavior` never penalizes `test_offered_prs`. Below 10 `test_offered_prs`, `s4_shadow_pilot.py` reports `"gate_decision": "extend_pilot_insufficient_offers"`.
- **Keep pending responses in the denominator:** `"disposition": "pending"` on `"offer_kind": "test_candidate"` counts toward `test_offered_prs`.
- **Separate confirmed defects from test adoption:** set `"confirmed_defect": true`, `"defect_key"`, and `"attribution"` (`introduced_candidate`, `preexisting_candidate`, `contract_change`, or `unknown`).

Run the pinned S4 shadow pilot runner with `--dispositions` to generate the complete report including **95% Wilson confidence intervals**, split human review medians (`human_minutes_median_all` vs `human_minutes_median_offered`), deduplicated confirmed defects per 100 eligible PRs, and the `rad-ox`-side `silent_sample_target`:

```sh
python3 -B evals/s4_shadow_pilot.py \
  --cg-bin .build/cg --verifier-bin verifier/cg_verify.py \
  --manifest pilot/prs.json \
  --dispositions pilot/dispositions.json \
  --out pilot/report.json \
  --cards-dir pilot/cards
```

Only artifacts explicitly approved by the participating maintainer may be published.
