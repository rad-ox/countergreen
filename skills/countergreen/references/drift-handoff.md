# Optional DRIFT candidate handoff

**Only when the reviewer asks for a handoff and the target repository uses DRIFT. In all other cases, return the standalone review unchanged. Absence or failure of DRIFT or export never blocks completion.**

## Review materials

1. Deliver a Markdown review note or card with pinned revisions, the consumer promise, the applicable independent expected source, the replay contrast, and evidence limits. When requested and available, include the verified native witness (`countergreen.witness/2` bundle, or legacy read-only `countergreen.record/1`) and any reference to the optional downstream `evidence/1` envelope (`countergreen.replay@2` via `scripts/export_evidence.py`). Neither is a DRIFT observation or proof. For `unresolved_policy`, deliver only the owner question, concrete alternatives, and acceptance criteria: no prescriptive `[cases.<id>]` snippet and no test asserting an outcome.
2. For a witness with a resolved independent source and on explicit request, offer a proposed `[cases.<id>]` TOML snippet **as text only**, or run the Free deterministic CLI **`cg handoff`** into a caller-owned directory outside `.drift/` and `.drift-work/`:

```sh
cg handoff \
  --receipt path/to/witness.json \
  --out-dir path/to/handoff-draft \
  --contract-id catalog-lookup-defect \
  --owner-accepted --json
```

`cg handoff` is strictly fail-closed:
- Requires explicit **`--owner-accepted`** (refuses otherwise with `CG-E002`).
- Re-verifies the input (`--receipt`, `--card`, or `--dir` bundle) before emitting anything and refuses unverified witnesses, `unresolved_policy`, `invalid_oracle`, or any status other than verified `defect_witness` or `gap_witness`.
- Refuses any `--out-dir` inside `.drift/` or `.drift-work/` (`CG-E005`).
- Emits deterministically:
  1. `<contract-id>.toml`: a **DRIFT schema `0.3` draft contract** with **no `[approval]` section**, `owner_decision = "null"`, `when`/`then` predicates derived from the witness, and provenance metadata in `note` binding `receipt_digest` and the oracle source.
  2. An adapter-matched **test stub** (Python `pytest`/`unittest`, JS/TS, Rust `cargo`, Java JUnit, or Go) that fails loudly until wired by the human owner.
  3. `handoff.json`: a `countergreen.handoff/1` manifest (`draft_only: true`, `approval_omitted: true`, `owner_decision: null`, `action_authority: "none"`, SHA-256 digests of the emitted artifacts), verifiable offline with `cg verify handoff.json --json` and `verifier/cg_verify.py handoff.json --json --compare-cli`.

Never install bindings or write files inside `.drift/` or `.drift-work/`. A historical autopsy draft, if introduced through a future explicit CLI entry, follows the same boundary: no automatic export and no writes under `.drift/`.

## Separate, owner-authorized DRIFT workflow

If the owner authorizes downstream work, the DRIFT workflow may follow this sequence. COUNTERGREEN does not run it:

```sh
drift case add .drift/contracts/catalog.toml --case item-2-name --ask "Does the catalog return the requested item's name?"
drift check .drift/contracts/catalog.toml
drift eval '.drift/contracts/catalog.toml#item-2-name' --observation observations/item-2.json
drift review .drift/contracts/catalog.toml --brief --base base-ref
drift approve .drift/contracts/catalog.toml --by owner-id
```

Adapt the draft to the validated profile and bound test before `drift check`. `drift eval` requires a DRIFT observation supplied separately by the DRIFT workflow; it does not consume `countergreen.witness/2` or `evidence/1`. Use an actual base ref and the target installation's supported review options. `drift-review` presents the snapshot and approval decision to the human owner; COUNTERGREEN never runs it. Only the human owner runs `drift approve`, after reviewing the candidate and results.

COUNTERGREEN never mutates `.drift/`, `.drift-work/`, proof `.jsonl` or `.meta.json` files, or DRIFT's gates, policy, or trusted computing base (TCB). It never assigns or redefines `proof = "killed"`. An owner request does not expand COUNTERGREEN's write scope. Local replay is review evidence, not DRIFT proof, approval, or a gate verdict.
