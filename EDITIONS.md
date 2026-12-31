# COUNTERGREEN Editions: Free, Pro & Enterprise

<p align="center">
  <img src="assets/logo.svg" alt="COUNTERGREEN Logo" width="120" />
</p>

COUNTERGREEN is structured into three progressive editions — **Free**, **Pro**, and **Enterprise** — all sharing the same frozen evidence contract (`countergreen.witness/2`, plus legacy `countergreen.record/1` for BYO triage/budget), `owner_decision: null` authority boundary, and independent MIT verifier (`verifier/cg_verify.py`).

---

## 1. Philosophy of the Three Tiers

| Edition | Target Audience | Core Value |
|---|---|---|
| **COUNTERGREEN Free** (`cg`, Free binary under [`LICENSE-BINARY`](LICENSE-BINARY) + **MIT Open Surface**) | Individual developers, open-source maintainers, and AI-assisted PR reviewers | • **Zero-TOML Standalone Skill:** Drop-in `SKILL.md` workflow requiring no config files, no Stryker, and no DRIFT; 1-command install via `./install.sh` (`SHA256SUMS` verified).<br>• **Zero-Argument Check (`cg`, `cg check`, `cg try`, `cg history`):** BASE tests on HEAD code, one-line test replays, and a historical false-green backtest, with test runners detected from repository manifests.<br>• **Deterministic Intake (`cg intake --as md\|json`):** Pre-hypothesis obligation frames, `callee_consumers` / `unpatched_sibling_callers`, scope-local option novelty, and unchanged BASE oracle spans.<br>• **Hermetic Replay, Bounded Witness Shrinking & Dual Verification (`cg replay`, `cg shrink`, `cg verify`, `verifier/cg_verify.py`):** Linux bubblewrap (`--unshare-net`, private ephemeral temp/proc/scratch mounts), `pytest_junit`/`vitest_json`/`go_json`/`tap`/`cargo`/`cargo-nextest` adapters, deterministic 1-witness shrinking (`--max-attempts` without a cap, explicit 1-minimal domain certificate or `budget_exhausted`), exact `V ↔ MIT` parity, and 3-line scannable Markdown review cards.<br>• **BYO Triage & Additions Budget (`cg triage`, `cg budget`):** Provenance-checked Stryker, PIT, mutmut, and Cargo Mutants triage and lexicographic additions-only budget ranking.<br>• **Multi-Pass Minimization & Hunk Mapping (`cg minimize`):** Delta debugging, deep branch-and-bound budget planning (`--budget`), and committed-change probing (`--hunk-map`). |
| **COUNTERGREEN Pro** (`cg-pro`, proprietary) | Engineering teams running multi-PR / multi-witness review queues | • **Parallel Witness Batches (`batch`):** Bounded concurrent replay with generalization checks (`--generalize`).<br>• **Blind Oracle & Parallax (`blind`):** Dual-compartment BASE packet isolation (`firewall`) and owner-question ranking (`parallax`). |
| **COUNTERGREEN Enterprise** (`cg-enterprise`, proprietary) | Regulated and security-sensitive organizations reviewing untrusted PRs *(plus public open-source maintainers via complimentary grant)* | • **Rootless OCI Isolation (`untrusted_pr`):** Explicit image, memory, CPU, and PID ceilings with zero implicit pulls and fail-closed verification.<br>• **Cryptographic Attestation & Policy Signing (`attest`):** OpenSSH-signed evidence attestations (`countergreen.attestation/1`) and signed policy/runner bundles verifiable offline by Free `cg verify`. |

> **COUNTERGREEN for Open Source (Complimentary Enterprise Grant):** Owners and maintainers of public OSI-licensed open-source repositories can request a free **COUNTERGREEN Enterprise** license by opening an issue at [`rad-ox/countergreen/issues/new`](https://github.com/rad-ox/countergreen/issues/new) titled `[OSS Grant] <owner/repo>` with the repository URL and OSI license identifier (see Part III, Section 2 of [`LICENSE-BINARY`](LICENSE-BINARY)).

---

## 2. Command Matrix

| Command | Free | Pro | Enterprise | Description |
|---|:---:|:---:|:---:|---|
| `cg` / `cg check` | ✅ | ✅ | ✅ | Run BASE's tests on HEAD's code in private copies and emit `countergreen.check/1`; failures count only when the same tests pass on BASE. |
| `cg qualify` | ✅ | ✅ | ✅ | Run the existing suite (`--repeats`, default 2) in the hermetic sandbox and emit `countergreen.qualify/1`. A preflight, not evidence: no BASE, oracle, or candidate. |
| `cg try` | ✅ | ✅ | ✅ | Replay one test file against HEAD and BASE, justified by one BASE line (`--because path:line`), emitting `countergreen.witness/2` and a review card. |
| `cg history` | ✅ | ✅ | ✅ | Read-only `cg check` backtest over past first-parent commits (`--limit`, default 20; `--since`), emitting `countergreen.history/1`. |
| `cg intake` | ✅ | ✅ | ✅ | Compile deterministic pre-hypothesis intake packet (`--as md` brief `<= 3 KiB` or `--as json`) with unchanged BASE `source_spans`, `[CONTEXT_ONLY]` frames, `callee_consumers`, and HEAD `suite_sensitivity`. |
| `cg replay` | ✅ | ✅ | ✅ | Isolated repeated replay (`local_trusted` / `hermetic` in Free; `untrusted_pr` OCI in Enterprise) emitting `countergreen.witness/2` + `--dir` CAS bundle. |
| `cg shrink` | ✅ | ✅ | ✅ | Deterministic 1-witness shrinking (`--max-attempts`, default 32, no cap) emitting `countergreen.shrink/1` with an explicit 1-minimal domain certificate or `budget_exhausted` (never claiming a global minimum). |
| `cg handoff` | ✅ | ✅ | ✅ | Transform an owner-accepted (`--owner-accepted`) verified `defect_witness` or `gap_witness` into an unapproved DRIFT `0.3` draft `.toml` (no `[approval]`), adapter-matched test stub, and `countergreen.handoff/1` manifest outside `.drift/`. |
| `cg verify` | ✅ | ✅ | ✅ | Offline verification of `countergreen.witness/2` / `--dir` bundle (`--json` or 3-line `--as md` review card), `countergreen.check/1`, `countergreen.history/1`, `countergreen.shrink/1` certificates, `countergreen.handoff/1` manifests, and OpenSSH-signed policy bundles. |
| `cg init` | ✅ | ✅ | ✅ | Read-only repository inspection proposing explicit `.countergreen/` policy (`--write` to create, `--profile starter` for named starter profile). |
| `cg card` | ✅ | ✅ | ✅ | Timed interactive/CLI Review Card `/2` disposition recorder writing a row to `dispositions.json` while keeping `owner_decision: null`. |
| `cg triage` | ✅ | ✅ | ✅ | Provenance-checked BYO mutation triage (`--format stryker\|pit\|mutmut\|cargo-mutants`) preserving raw statuses and treating timeouts as non-actionable. |
| `cg budget` | ✅ | ✅ | ✅ | Lexicographic (`P1 > P2 > P3`) additions-only test selection (`exact` or `greedy_heuristic`). |
| `cg doctor` | ✅ | ✅ | ✅ | Inspect runtime edition, `bwrap` hermetic qualification, OCI runtime availability, and policy provenance. |
| `cg-pro batch` | — | ✅ | ✅ | Bounded parallel witness replay and generalization evaluation (`--generalize`). |
| `cg minimize` | ✅ | ✅ | ✅ | Multi-pass delta debugging (`ddmin`), deep budget solving (`--budget`), and committed-change hunk-map probing (`--hunk-map`). |
| `cg-pro blind` | — | ✅ | ✅ | Dual-compartment Blind Oracle packet compilation, firewall isolation, and parallax ranking. |
| `cg-enterprise attest` | — | — | ✅ | OpenSSH-signed evidence attestations and policy/runner bundle signing (`--sign-policy`). |

Free builds enforce the edition boundary mechanically: invoking any commercial command on Free `cg` exits with code `2` (`CG-E004`), and `scripts/export_public.py --check` verifies zero commercial symbols in the compiled Free binary.

The MIT Open Surface includes the [read-only GitHub Action](action.yml), the opt-in [Rust scope planner](scripts/cg_rust_scope.py), the [offline evidence exporter](scripts/export_evidence.py), and its [pinned schemas](schemas/evidence/1/).
