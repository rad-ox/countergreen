# Contributing to COUNTERGREEN

Thank you for your interest in contributing to COUNTERGREEN.

## Dual-Surface Repository Model

COUNTERGREEN is distributed under a dual-surface license model (see [`LICENSE`](../LICENSE) and [`LICENSE-BINARY`](../LICENSE-BINARY)):

1. **Open Integration & Verification Surface (MIT License)** — The Agent Skill (`SKILL.md`, `references/`), JSON schemas (`schemas/`), the standalone Python 3.11+ stdlib verifier and helpers (`verifier/cg_verify.py`, `scripts/`), the S4 shadow pilot runner (`evals/s4_shadow_pilot.py`), runner profiles and examples (`examples/`), CI templates (`templates/`), installer (`install.sh`), visual assets (`assets/`), and documentation (`*.md`, `docs/pilot/`).
2. **COUNTERGREEN CLI Engine (`cg`)** — The precompiled CLI binary is proprietary software governed by [`LICENSE-BINARY`](../LICENSE-BINARY) and published via GitHub Releases with `SHA256SUMS` verification.

## Engineering Standards

When submitting a pull request to the Open Integration & Verification Surface:

1. **Zero External Runtime Dependencies in Python:** `verifier/cg_verify.py` and `scripts/*.py` must remain pure Python 3.11+ standard library.
2. **Frozen v1 Evidence Contracts:** Preserve `countergreen.record/1`, `countergreen.receipt/1`, `schemas/*.json`, and `owner_decision: null`. Never auto-approve, auto-merge, or mutate target checkouts.
3. **V ↔ MIT Parity:** Any change to `verifier/cg_verify.py` or `scripts/review_replay.py` must preserve exact JSON and exit-code parity with `cg verify --json` (`--compare-cli`).
4. **Skill Token & Packaging Discipline:** Keep `SKILL.md` at or below 5,600 characters (about 1,400 tokens at four characters per token), and run `python3 -B scripts/validate_skill.py --json` with zero errors and no absolute local paths.

## Running Local Validation

```bash
# 1. Independent MIT reference verifier self-tests
python3 -B verifier/cg_verify.py --self-test

# 2. Skill package, schema & link validator
python3 -B scripts/validate_skill.py --json

# 3. Verify installer syntax and dry-run
sh -n install.sh && sh install.sh --dry-run
```

## Reporting Issues & Security

- **Bugs & feature requests:** Include `cg doctor --json`, your OS/architecture, and a minimal reproducer.
- **Security vulnerabilities:** Follow [`SECURITY.md`](SECURITY.md) for private disclosure.

## License of Contributions

By submitting a pull request or patch to the Free repository, you agree that your contribution is licensed under the **MIT License** (`LICENSE`).
