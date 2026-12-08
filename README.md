<p align="center">
  <img src="assets/banner.svg" alt="COUNTERGREEN — Counterfactual PR Review" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/rad-ox/countergreen/actions/workflows/ci.yml"><img src="https://github.com/rad-ox/countergreen/actions/workflows/ci.yml/badge.svg" alt="Public Open Surface CI" /></a>
  <a href="https://github.com/rad-ox/countergreen/releases/latest"><img src="https://img.shields.io/github/v/release/rad-ox/countergreen?label=release&color=58DCC3" alt="Latest Release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/open%20surface-MIT-34D399" alt="MIT Open Surface" /></a>
</p>

> **Your CI is green. Your PR might still be wrong.**
> COUNTERGREEN is an **evidence-backed PR review** skill and hermetic replay engine. When tests pass, it finds the smallest missing assertion, replays it in isolation against an unchanged repository source, and emits a dual-verified (`V ↔ MIT`) review card — without editing your code or approving your PR (`owner_decision: null`).
> **Skip it** for throwaway prototypes or style nits; it is not a formal correctness prover and never replaces human review.

<p align="center">
  <a href="#5-second-demo">5-Second Demo</a> ·
  <a href="#caught-in-the-act-green-ci-vs-countergreen">Caught in the Act</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#trust-without-taking-our-word-for-it">Trust &amp; Verifier</a> ·
  <a href="#cli-commands">CLI</a> ·
  <a href="EDITIONS.md">Editions</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

---

## 5-Second Demo

Install the precompiled Free `cg` binary (SHA-256 verified, no compiler or root required) and run the self-contained false-green demo:

```sh
./install.sh
python3 -B scripts/cg_demo.py
```

The demo builds an ephemeral Git repo where a PR refactors `apply_discount` (`rate = rate or 10`), **ordinary CI stays green (`2/2 PASS`)**, and `cg` + `verifier/cg_verify.py` expose the `rate=0` bug against the unchanged `docs/pricing.md` contract (`witness_class=defect_witness`, `verified_parity=true`, `owner_decision=null`) with zero edits left behind.

---

## Caught in the Act: Green CI vs. COUNTERGREEN

Green checkmarks only prove existing tests did not fail — not that they covered the changed consumer promise:

| Scenario | Ordinary Green CI (`pytest` / `go test` / `cargo test` / `vitest`) | `cg` + `verifier/cg_verify.py` |
|---|---|---|
| **Regression on an untouched path** | **PASS (False Green)** — refactor passes existing tests while breaking an unexercised path. | **Reproducible defect** — minimal test fails on `HEAD`, passes on `BASE`, pinned to an unchanged BASE source (`--oracle PATH:LINE`). |
| **Partial fix leaving a sibling broken** | **PASS (False Green)** — PR fixes one caller and tests it; a sibling caller of the same helper still fails. | **Reproducible defect** — `cg intake --as md` surfaces untouched sibling callers; the missing test fails on `HEAD`. |
| **New API breaking an existing contract** | **PASS (False Green)** — new tests mirror the new code rather than the repo's unchanged contract. | **Reproducible defect (`--no-require-base-attribution`)** — verifies the unchanged BASE source without requiring the new symbol on `BASE`. |
| **Silent policy change or ambiguous option** | **PASS (Unnoticed)** — PR code or docs quietly shift expected consumer behavior. | **Owner question** — surfaces two concrete options with observable acceptance criteria instead of guessing. |
| **Clean, well-tested PR** | **PASS** | **No offer (2 turns)** — finishes cleanly with bounded search limits; no manufactured gaps. |

---

## How It Works

<p align="center">
  <img src="assets/workflow.svg" alt="COUNTERGREEN 4-Stage Counterfactual Review Pipeline" width="100%" />
</p>

Standalone use requires **zero mandatory TOML configuration** — `.countergreen/*.toml` profiles are opt-in. Neither Stryker nor DRIFT is required, and `.drift/` never triggers a handoff. Start with [`SKILL.md`](SKILL.md) (turn-minimized 2–4 turn workflow, `< 2,500` tokens):

1. **Orient once (Turn 1):** Run `cg intake --repo-root "$REPO" --base-ref "$BASE" --head-ref "$HEAD" --as md` (`<= 3 KiB` brief with unchanged BASE quotes, changed-function context, sibling callers, and suite coverage signals), scoped `git diff`, and the baseline suite.
2. **Probe `HEAD` first (Stage 2):** Check for real defects first, then unsettled policy questions, and only then suite gaps — deriving expected behavior from the unchanged BASE source before comparing revisions.
3. **One-shot isolated replay (Turn 3):** Stage the candidate test in a trapped temp directory (`TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT`) and run [`scripts/review_replay.py`](scripts/review_replay.py) with `--oracle PATH:LINE` and a fresh external `--out-dir`.
4. **Dual-verified report (Turn 4):** Report directly from stdout JSON (`verified_parity`, `witness_class`, `attribution`, `reason`, `phases`) and the rendered review card (`owner_decision: null`).

---

## Quick Start

```sh
# 1. Install cg + MIT skill, verifier, scripts & schemas (verified via SHA256SUMS)
./install.sh
cg doctor --json

# 2. Orient on any green base..head diff (zero TOML required)
cg intake --repo-root "$REPO" --base-ref "$BASE" --head-ref "$HEAD" --as md

# 3. Replay one candidate against an unchanged BASE oracle line with V ↔ MIT parity
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
cat <<'EOF' > "$TMP/test_candidate.py"
# minimal distinguishing assertion
EOF
python3 -B scripts/review_replay.py --cg-bin cg \
  --repo-root "$REPO" --base-ref "$BASE" --head-ref "$HEAD" \
  --test-cmd 'python3 -m pytest -q tests' --adapter pytest_junit \
  --sandbox-profile hermetic \
  --candidate-file "tests/test_candidate.py=$TMP/test_candidate.py" \
  --candidate-cmd 'python3 -m pytest -q tests/test_candidate.py' \
  --expected-source-kind doc --oracle docs/contract.md:12 \
  --out-dir "$OUT_DIR"
```

| Helper Script | Purpose |
|---|---|
| [`scripts/cg_demo.py`](scripts/cg_demo.py) | Self-contained 5-second false-green demo exercising `cg intake --as md`, `review_replay.py --oracle`, and `V ↔ MIT` verification. |
| [`scripts/review_replay.py`](scripts/review_replay.py) | Preferred strict replay driver: `--oracle PATH:LINE`, `--candidate-file`/`--variant-file`, `--cache-dir`, 2 MiB stream default, per-phase `error_tail`, V↔MIT parity check, review card rendering, and decision-ready stdout JSON. |
| [`scripts/worktree_snapshot.py`](scripts/worktree_snapshot.py) | Deterministic pre-commit snapshot helper: creates an unreachable Git commit from a dirty working tree (zero index/ref mutations, `.gitignore`-honored, cache-stable SHA) to pass as `--head-ref`. |
| [`scripts/replay_witness.py`](scripts/replay_witness.py) | Fallback only when `cg` is unavailable: record-only, exit-code-only replay (no receipt or sandbox). |
| [`scripts/stryker_triage.py`](scripts/stryker_triage.py) | Optional BYO Stryker v1/v2 triage against changed lines and pinned hashes without altering raw `Timeout` statuses. |
| [`scripts/budget_select.py`](scripts/budget_select.py) | Optional additions-only budget ranking; never recommends deleting tests. |

See [methods and epistemics](references/methods-and-epistemics.md), the [record schema](schemas/countergreen-record.schema.json), and illustrative record-only examples ([gap witness](examples/gap-witness.example.json), [open policy question](examples/open-policy-question.example.json)).

---

## Trust Without Taking Our Word For It

- **Open independent verifier (`MIT`):** [`verifier/cg_verify.py`](verifier/cg_verify.py) (100% Python 3.11+ standard library) independently re-derives verdicts from `countergreen.record/1`, `countergreen.receipt/1`, and the pinned BASE oracle blob, comparing JSON results field-for-field against `cg verify --json` (`--compare-cli`).
- **Evidence-backed, not magical:** Dual verification proves replay integrity, sandbox isolation, and exact quote presence in the pinned BASE blob — it does not prove semantic applicability. That judgment belongs to the human reviewer.
- **Hermetic replay & fail-closed guards:** Linux `bwrap` isolation (`--unshare-net`, private ephemeral temp, proc, and scratch mounts, verified cleanup), automatic `-count=1` on direct `go test` commands, `suite_on_variant` inventory checks (`INVENTORY_MISMATCH`), and explicit `report_over_limit` diagnostics even under `SIGPIPE`.
- **Human-only authority:** `variant survival != defect`; `input divergence != expected truth`; `passing local replay != owner approval`. Every record, receipt, and Markdown review card enforces `owner_decision: null`. COUNTERGREEN never edits production code, never mutates `.drift/` or `.drift-work/`, and never approves or merges PRs.
- **Optional DRIFT handoff:** Offered only on explicit request for repositories using DRIFT ([`references/drift-handoff.md`](references/drift-handoff.md), [example](examples/drift-candidate-handoff.example.md)), strictly as text distinct from DRIFT proofs.

---

## CLI Commands

See **[EDITIONS.md](EDITIONS.md)** for the full Free / Pro / Enterprise capability matrix.

| Minimum edition | Command | Purpose |
|---|---|---|
| Free | `cg intake` | Compile deterministic pre-hypothesis brief (`--as md` `<= 3 KiB` or `--as json`) with unchanged BASE quotes (`--max-spans` default `6`). |
| Free | `cg replay` | Run isolated counterfactual replay (`pytest_junit`, `vitest_json`, `go_json`, `tap`) emitting `record/1` + `receipt/1`. |
| Free | `cg verify` | Offline verification (`--json` or `--as md` review card) and OpenSSH-signed policy verification. |
| Free | `cg triage` | Provenance-checked mutation report triage (`--format stryker\|pit\|mutmut`). |
| Free | `cg budget` | Additions-only test selection under a budget. |
| Free | `cg doctor` | Inspect edition, `bwrap` hermetic qualification, `oci_runtime`, and policy provenance. |
| Pro | `cg-pro batch` | Parallel witness batches with generalization checks (`--generalize`). |
| Pro | `cg-pro minimize` | Witness minimization, deep budget planning, and hunk-map probing (`--hunk-map`). |
| Pro | `cg-pro blind` | Dual-compartment isolated BASE oracle review and owner-question ranking. |
| Enterprise | `cg-enterprise attest` | OpenSSH evidence attestations and signed policy/runner bundles (`--sign-policy`). |

For hermetic replay, use repeatable `--env-pass KEY` and `--env-set KEY=VALUE`. Starter runner profiles include [`pytest-hermetic.toml`](examples/runners/pytest-hermetic.toml), [`vitest-hermetic.toml`](examples/runners/vitest-hermetic.toml), [`go-hermetic.toml`](examples/runners/go-hermetic.toml), [`cargo-hermetic.toml`](examples/runners/cargo-hermetic.toml), [`node-test-hermetic.toml`](examples/runners/node-test-hermetic.toml), and [`v-hermetic.toml`](examples/runners/v-hermetic.toml), and the [Cargo](scripts/reporters/cargo_tap.py) / [Node.js](scripts/reporters/node_test_tap.py) / [V](scripts/reporters/v_test_tap.py) bridges adapt runner output to TAP.

The [Shadow CI template](templates/workflows/countergreen-shadow.yml) runs non-blocking shadow reviews in GitHub Actions and publishes a Markdown job summary only when dual V↔MIT verification passes (see [`docs/pilot/S4-PILOT-PROTOCOL.md`](docs/pilot/S4-PILOT-PROTOCOL.md) and [`evals/s4_shadow_pilot.py`](evals/s4_shadow_pilot.py)).

---

## Validation & Offline Self-Tests

Validate the MIT Open Integration & Verification Surface offline without any external dependencies:

```sh
# 1. Independent MIT verifier self-tests
python3 -B verifier/cg_verify.py --self-test

# 2. Skill package & schema validator
python3 -B scripts/validate_skill.py --json

# 3. Verify the installed Free CLI binary against the example witness
cg verify examples/gap-witness.example.json --json
```

---

## Licensing

COUNTERGREEN follows a **dual-surface license model** (see [`LICENSE`](LICENSE) and [`LICENSE-BINARY`](LICENSE-BINARY)):

- **Open Integration & Verification Surface ([MIT License](LICENSE)):** `SKILL.md`, `references/`, `schemas/`, `verifier/cg_verify.py`, `scripts/` (`review_replay.py`, `replay_witness.py`, `stryker_triage.py`, `budget_select.py`, `validate_skill.py`, `reporters/`), `examples/`, `templates/`, `evals/s4_shadow_pilot.py`, `install.sh`, `assets/`, and documentation.
- **COUNTERGREEN Free CLI Engine (`cg`):** Precompiled binary distributed free of charge for personal, academic, commercial, and CI/CD use under Part II of [`LICENSE-BINARY`](LICENSE-BINARY).
- **COUNTERGREEN Pro & Enterprise (`cg-pro`, `cg-enterprise`):** Commercial editions (with complimentary Enterprise grants for public open-source maintainers) under Part III of [`LICENSE-BINARY`](LICENSE-BINARY).
