# Optional DRIFT candidate handoff

**Only when the reviewer asks for a handoff and the target repository uses DRIFT. In all other cases, return the standalone review unchanged. Absence or failure of DRIFT or export never blocks completion.**

## Review materials

1. Deliver a Markdown review note or card with pinned revisions, the consumer promise, the applicable independent expected source, the replay contrast, and evidence limits. When requested and available, include the verified native witness (`countergreen.witness/2` bundle, or legacy read-only `countergreen.record/1`) and any reference to the optional downstream `evidence/1` envelope (`countergreen.replay@2` via `scripts/export_evidence.py`). Neither is a DRIFT observation or proof. For `unresolved_policy`, deliver only the owner question, concrete alternatives, and acceptance criteria: no prescriptive `[cases.<id>]` snippet and no test asserting an outcome.
2. For a witness with a resolved independent source and on explicit request, offer a proposed `[cases.<id>]` TOML snippet **as text only**. Identify the target contract and profile, use that profile's predicates, and omit approval. Provide a textual bound test stub naming the test path, symbol, and local replay command. Never install bindings or write files. A historical autopsy draft, if introduced through a future explicit CLI entry, follows the same text-only boundary: no automatic export and no writes under `.drift/`.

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
