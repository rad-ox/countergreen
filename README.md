<p align="center">
  <img src="assets/banner.svg" alt="Countergreen — Counterfactual PR Review" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/rad-ox/countergreen/actions/workflows/ci.yml"><img src="https://github.com/rad-ox/countergreen/actions/workflows/ci.yml/badge.svg" alt="Public Open Surface CI" /></a>
  <a href="https://github.com/rad-ox/countergreen/releases/latest"><img src="https://img.shields.io/github/v/release/rad-ox/countergreen?label=release&color=58DCC3" alt="Latest Release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/open%20surface-MIT-34D399" alt="MIT Open Surface" /></a>
  <img src="https://img.shields.io/badge/authority-read--only-F59E0B" alt="Read-only" />
</p>

> **Your CI is green. Your PR might still be wrong.**  
> **Countergreen** reviews passing pull requests by finding the smallest missing test case, replaying it in an isolated sandbox against your unchanged codebase, and handing you a verified review card — without editing your code or approving the PR.  
> *Skip it for style nits or throwaway prototypes — it supports human review rather than replacing it.*

<p align="center">
  <a href="#5-second-demo">5-Second Demo</a> ·
  <a href="#caught-in-the-act">Caught in the Act</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#trust--verification">Trust</a> ·
  <a href="EDITIONS.md">Editions</a> ·
  <a href="#explore-the-rad-ox-assurance-suite">Suite</a>
</p>

---

## 5-Second Demo

Install the precompiled Free `cg` binary (SHA-256 verified, no compiler required), then run it with no arguments inside your repository:

```sh
./install.sh
cd your-repo && cg
```

`cg` runs the tests from your base branch against your current code, in private copies. If a test was edited to match a regression, the old version fails while your own suite stays green:

```text
pytest · detected from pyproject.toml:1 · local_trusted
  POSSIBLE FALSE GREEN: BASE tests fail on HEAD, yet HEAD's own suite passes.
  Failing: tests.test_price::test_zero
  Observed: assert 90.0 == 100
  BASE tests this diff edits or deletes: tests/test_price.py

Owner question: is this an intended contract change, or a regression hidden by the edited tests?
```

No repository at hand? `python3 -B scripts/cg_demo.py` runs an offline demo.

That demo refactors `apply_discount` so ordinary tests stay **green (`2/2 PASS`)**, while Countergreen exposes the missed `rate=0` bug against the unchanged pricing doc and leaves your checkout untouched.

---

## Caught in the Act

Green checkmarks only prove existing tests did not fail — not that they covered the changed behavior:

| Scenario | Ordinary Green CI | Countergreen |
|---|---|---|
| **Regression on an untouched path** | Passes existing tests while breaking an unexercised path. | Isolates a minimal failing test pinned to an unchanged BASE source. |
| **Partial fix leaving a sibling broken** | Tests only the fixed caller; a sibling caller still fails. | Surfaces untouched sibling callers during intake and reproduces the failure. |
| **New API breaking an existing contract** | New tests mirror the new code instead of the prior promise. | Checks the unchanged BASE contract without requiring the new symbol on BASE. |
| **Silent policy change** | Quietly alters expected behavior without discussion. | Raises an explicit owner question with two concrete options. |
| **Clean, well-tested PR** | Passes. | Exits cleanly in 2 turns without inventing noise. |

---

## How It Works

<p align="center">
  <img src="assets/workflow.svg" alt="Countergreen 4-Stage Counterfactual Review Pipeline" width="100%" />
</p>

No configuration files are required — start with [`SKILL.md`](skills/countergreen/SKILL.md) (2–4 turns):

1. **Orient once:** Compile a compact pre-hypothesis brief with unchanged BASE quotes, changed functions, and sibling callers.
2. **Check defects first:** Look for real regressions before policy questions or coverage gaps, grounded in unchanged BASE sources.
3. **Replay in isolation:** Run the candidate test inside an ephemeral sandbox (`bwrap`) with network disabled and verified cleanup.
4. **Verify independently:** Cross-check the native V verdict against the open MIT Python verifier and emit a read-only review card (`owner_decision: null`).

---

## Quick Start

```sh
# 1. Install cg + MIT skill, verifier & schemas (SHA256SUMS verified, all-in-one)
./install.sh
# Or install the pure Agent Skill via skills.sh, then ./install.sh --no-skill for cg
npx skills add rad-ox/countergreen
cg doctor --json

# 2. Does this repository's suite run green offline in the sandbox? (.venv, node_modules, Gradle, Maven found for you)
cg qualify

# 3. Did this diff hide a regression by editing tests? (pytest, Vitest, Jest, node:test, Go, Cargo, V, Maven, Gradle)
cg                                                     # same as: cg check
cg history --limit 50                                  # how often did it happen before?

# 4. Try one test of your own, justified by one line that already exists on BASE
cg try tests/test_new.py --because docs/pricing.md:12  # prints a verified review card

# 5. Orient on any green base..head diff (zero config required)
cg intake --repo-root "$REPO" \
  --base-ref "$BASE" --head-ref "$HEAD" --as md

# 6. Full control: replay one candidate against an unchanged BASE oracle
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

<details>
<summary>CLI commands, helper scripts, runners &amp; GitHub Actions</summary>

### CLI Commands ([EDITIONS.md](EDITIONS.md))

| Edition | Command | Purpose |
|---|---|---|
| Free | `cg` / `cg check` | Run BASE's tests on HEAD's code in private copies (`countergreen.check/1`). Exit `0` no regression, `1` BASE tests fail on HEAD, `2` inconclusive. |
| Free | `cg qualify` | Preflight one revision: run its own suite in the hermetic sandbox (`countergreen.qualify/1`). Exit `0` qualified, `1` not, `2` usage error. |
| Free | `cg try <test> --because <path:line>` | Replay one test file on HEAD and BASE; emits `countergreen.witness/2` and a review card. |
| Free | `cg history` | Backtest past first-parent commits for false-green candidates (`countergreen.history/1`). |
| Free | `cg intake` | Deterministic pre-hypothesis brief (`--as md` or `--as json`) with unchanged BASE quotes. |
| Free | `cg replay` | Isolated replay (`pytest_junit`, `vitest_json`, `go_json`, `tap`, `cargo`, `cargo-nextest`) emitting `countergreen.witness/2` + `--dir` bundle. |
| Free | `cg shrink` | Deterministic 1-witness shrinking (`--max-attempts`, default 32, no cap) with an explicit 1-minimal domain certificate or `budget_exhausted` (never claims a global minimum). |
| Free | `cg minimize` | Multi-pass minimization, deep additions budget, and `--hunk-map` probing. |
| Free | `cg handoff` | Transform an owner-accepted verified witness (`--owner-accepted`) into an unapproved DRIFT `0.3` draft `.toml`, language-matched test stub, and `countergreen.handoff/1` manifest outside `.drift/`. |
| Free | `cg verify` | Offline verification (`--json` or 3-line Markdown review card), `countergreen.shrink/1` certificates, `countergreen.handoff/1` manifests, and signed policy verification. |
| Free | `cg triage` | Provenance-checked mutation report triage (`stryker`, `pit`, `mutmut`, `cargo-mutants`). |
| Free | `cg budget` | Additions-only test selection under a budget (never recommends deleting tests). |
| Free | `cg doctor` | Inspect edition, `bwrap` isolation, and policy provenance. |
| Pro | `cg-pro batch / blind` | Parallel witness batches and dual-compartment blind BASE review. |
| Enterprise | `cg-enterprise attest` | OpenSSH evidence attestations and signed policy/runner bundles. |

### Helper Scripts &amp; Starter Profiles

- **Drivers:** [`cg_demo.py`](scripts/cg_demo.py) · [`review_replay.py`](scripts/review_replay.py) · [`worktree_snapshot.py`](scripts/worktree_snapshot.py) · [`cg_rust_scope.py`](scripts/cg_rust_scope.py) · [`export_evidence.py`](scripts/export_evidence.py) · [`replay_witness.py`](scripts/replay_witness.py) · [`stryker_triage.py`](scripts/stryker_triage.py) · [`budget_select.py`](scripts/budget_select.py)
- **Hermetic profiles:** [`pytest`](examples/runners/pytest-hermetic.toml) · [`vitest`](examples/runners/vitest-hermetic.toml) · [`go`](examples/runners/go-hermetic.toml) · [`cargo`](examples/runners/cargo-hermetic.toml) · [`node-test`](examples/runners/node-test-hermetic.toml) · [`v`](examples/runners/v-hermetic.toml) · TAP bridges ([Cargo](scripts/reporters/cargo_tap.py), [Node](scripts/reporters/node_test_tap.py), [V](scripts/reporters/v_test_tap.py))
- **CI &amp; reference:** [Composite Action](action.yml) · [GitHub Actions Guide](docs/workflows/github-actions.md) · [Shadow CI Template](templates/workflows/countergreen-shadow.yml) · [Pilot Protocol](docs/pilot/S4-PILOT-PROTOCOL.md) · [Methods &amp; Epistemics](references/methods-and-epistemics.md) · [Record Schema](schemas/countergreen-record.schema.json) · [Check Schema](schemas/countergreen-check.schema.json) · [History Schema](schemas/countergreen-history.schema.json) · Examples ([gap](examples/gap-witness.example.json), [policy](examples/open-policy-question.example.json)) · Optional [DRIFT handoff](references/drift-handoff.md) ([example](examples/drift-candidate-handoff.example.md))

</details>

---

## Add to GitHub Actions (1 Line)

Add one step to your existing test job, after its dependencies are installed (from `v0.5.0`):

```yaml
- uses: rad-ox/countergreen@v0.6.0 # pin the immutable release commit SHA in production
```

It runs BASE's tests on the pull request's code and reports a possible false green as a warning and a job summary. It never fails the job for a finding, comments, or needs write permission; check out with `fetch-depth: 2` or more. The published action pins its own release tarball by SHA-256. See the [guide](docs/workflows/github-actions.md) for outputs, isolation, and the `advisory` mode.

Or verify existing witness artifacts with zero binary downloads (MIT Python stdlib):

```yaml
- uses: rad-ox/countergreen@v0.6.0 # pin the immutable release commit SHA in production
  with:
    mode: verifier
    witness: path/to/witness.json
```

---

## Trust &amp; Verification

- **Independent MIT verifier:** [`verifier/cg_verify.py`](verifier/cg_verify.py) (Python 3.11+ stdlib) independently re-derives verdicts from the replay artifacts and compares results field-for-field against `cg verify --json`.
- **Evidence-backed, human-owned:** Dual verification proves replay integrity, sandbox isolation, and exact quote presence in BASE — semantic judgment and PR approval remain strictly with the human reviewer (`owner_decision: null`).

```sh
python3 -B verifier/cg_verify.py --self-test
python3 -B scripts/validate_skill.py --json
cg verify examples/gap-witness.example.json --json
```

---

## Licensing

Dual-surface model ([`LICENSE`](LICENSE) · [`LICENSE-BINARY`](LICENSE-BINARY)): the Open Integration &amp; Verification Surface (`SKILL.md`, `references/`, `schemas/`, `verifier/`, `scripts/`, `examples/`, `templates/`, `action.yml`, `assets/`, docs) is **MIT**; precompiled Free CLI binaries are free for personal, academic, commercial, and CI use under Part II of `LICENSE-BINARY` (Pro &amp; Enterprise under Part III, with complimentary Enterprise grants for public OSS maintainers).

---

## Explore the `rad-ox` Assurance Suite

Each tool works standalone with zero cross-dependencies:

### Which `rad-ox` tool fits your question?

| Your question | Tool |
|---|---|
| *Did this change preserve the approved behavior contract?* | [**DRIFT**](https://github.com/rad-ox/drift) |
| *CI is green, yet could a missing test hide a regression or partial fix?* | **Countergreen** *(you are here)* |
| *Is this completion, fix, or benchmark claim backed by verifiable receipts?* | [**Assertide**](https://github.com/rad-ox/assertide) |
| *Did a dependency bump silently shift consumer behavior or make a workaround obsolete?* | [**Keelpin**](https://github.com/rad-ox/keelpin) |
| *Do stochastic or LLM evaluation runs clear an anytime-valid statistical gate?* | [**Riskweir**](https://github.com/rad-ox/riskweir) |
| *Did an Agent Skill revision improve outcomes without routing drag or regressions?* | [**Tarebeam**](https://github.com/rad-ox/tarebeam) |
| *Does this ticket or spec hide a decision that changes what gets built?* | [**Intentweld**](https://github.com/rad-ox/intentweld) |

<table>
  <tr>
    <td align="center" valign="top" width="14.2%"><a href="https://github.com/rad-ox/drift"><img src="https://raw.githubusercontent.com/rad-ox/drift/main/assets/icon.svg" width="36" height="36" alt="DRIFT" /><br /><strong>DRIFT</strong></a><br /><sub>Contract gate</sub></td>
    <td align="center" valign="top" width="14.2%"><img src="assets/icon.svg" width="36" height="36" alt="Countergreen" /><br /><strong>Countergreen</strong><br /><sub><em>You are here</em></sub></td>
    <td align="center" valign="top" width="14.2%"><a href="https://github.com/rad-ox/assertide"><img src="https://raw.githubusercontent.com/rad-ox/assertide/main/assets/icon.svg" width="36" height="36" alt="Assertide" /><br /><strong>Assertide</strong></a><br /><sub>Claim checks</sub></td>
    <td align="center" valign="top" width="14.2%"><a href="https://github.com/rad-ox/keelpin"><img src="https://raw.githubusercontent.com/rad-ox/keelpin/main/assets/icon.svg" width="36" height="36" alt="Keelpin" /><br /><strong>Keelpin</strong></a><br /><sub>Upgrade locks</sub></td>
    <td align="center" valign="top" width="14.2%"><a href="https://github.com/rad-ox/riskweir"><img src="https://raw.githubusercontent.com/rad-ox/riskweir/main/assets/icon.svg" width="36" height="36" alt="Riskweir" /><br /><strong>Riskweir</strong></a><br /><sub>Stat eval gate</sub></td>
    <td align="center" valign="top" width="14.2%"><a href="https://github.com/rad-ox/tarebeam"><img src="https://raw.githubusercontent.com/rad-ox/tarebeam/main/assets/icon.svg" width="36" height="36" alt="Tarebeam" /><br /><strong>Tarebeam</strong></a><br /><sub>Skill evals</sub></td>
    <td align="center" valign="top" width="14.2%"><a href="https://github.com/rad-ox/intentweld"><img src="https://raw.githubusercontent.com/rad-ox/intentweld/main/assets/icon.svg" width="36" height="36" alt="Intentweld" /><br /><strong>Intentweld</strong></a><br /><sub>Disambiguation</sub></td>
  </tr>
</table>

[MIT License](LICENSE) · [Editions](EDITIONS.md) · [Contributing](.github/CONTRIBUTING.md) · [Security](.github/SECURITY.md)
