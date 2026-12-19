# Bounded R2 Sibling-Caller Triage (Post-Intake Early Exit)

Load when reviewing high-volume repositories already covered by executable
contract/mutation gates (e.g., DRIFT `proof = "killed"`) and adversarial review
rounds, where the goal is to check **untouched sibling callers/consumers outside
the diff** without paying the full replay/variant cost upfront.

## Why this stays orthogonal to contract mutants

Contract mutation tests discriminate assertions inside one contract's scope;
they do not catch an untouched sibling caller or competing provider elsewhere in
the repository that bypassed the fix on the touched decision (`R2`).

## Procedure

1. Run static intake only (zero test execution, zero variant synthesis):

   ```sh
   cg intake --repo-root "$REPO" --base-ref "$BASE" --head-ref "$HEAD" --as md
   ```

2. Inspect `delta_facts` (`unpatched_sibling_callers`) and each frame's
   `hunk_context[].callee_consumers` (`callee_consumer_state`: `found` vs
   `none` / `truncated`).

3. **Early exit when no outside-diff consumers appear:**
   - Do **not** run the test suite or construct a production-only variant.
   - Close as `completion_state: "partial"` with explicit bounded-search limits
     (static textual scan with radius/frame caps, not a complete call graph;
     `bounded search != no gaps`). Emit **zero** `defect_witness` or
     `gap_witness`.

4. **When outside-diff `callee_consumers` are surfaced:**
   - Feed those exact `callee_consumers` pointers directly into the active
     review pass (avoiding a redundant blind diff read).
   - If inspection rules out a defect on the touched decision, close as
     `partial` with limits.
   - **Escalation rule:** if a concrete R2 defect hypothesis survives, stop the
     triage shortcut and execute the full **HEAD-first strict replay**
     (`scripts/review_replay.py` with an independent unchanged BASE oracle and
     V/MIT verifier parity) before claiming `defect_witness`.

## Non-negotiable epistemic barriers

- `hunk_context` and `callee_consumers` are strictly `context_only`, never an
  oracle.
- Static post-intake triage **never** emits `defect_witness`, `gap_witness`, or
  `completed`, and keeps `owner_decision: null`.
- Truncated or ambiguous name matches must be disclosed verbatim in limits.
