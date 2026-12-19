#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Review Card /2 presenter (L0/L1/L2 click-to-expand Markdown + terminal, stdlib only)."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shlex
import sys


EXCEPTION_RE = re.compile(
    r"\b(?:except|unless|exempt|override|special\s+case|contract\s+rate|not\s+applicable|"
    r"excluded|ignore|legacy|only\s+for|does\s+not\s+apply|however|but\s+not)\b",
    re.IGNORECASE,
)

SOURCE_RELATION_LABELS = {
    "unchanged_blob": "unchanged by PR",
    "unchanged_span": "cited span unchanged by PR",
    "changed_span": "modified by PR HEAD",
    "absent": "blob absent",
    "unverified": "unverified",
}

BASE_RELATION_EXPLANATIONS = {
    "pass_on_base": "passed on BASE, failed on PR HEAD.",
    "same_check_and_signature": (
        "same check and failure signature on BASE (pre-existing candidate; "
        "coincidence of signature does not prove identical root cause)."
    ),
    "different_check_or_signature": "BASE failed the same test on a different property; HEAD defect stands.",
    "inventory_diverged": "BASE executed a different test inventory; HEAD defect stands.",
    "symbol_absent_on_base": "symbol absent on BASE (new surface on HEAD); HEAD defect stands.",
    "base_runtime_error": "BASE run errored locally; HEAD defect stands.",
    "not_run": "BASE replay not run.",
}


def _esc_md(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _phase_outcome(phase: dict | None) -> str:
    if not isinstance(phase, dict):
        return "not_run"
    attempts = phase.get("attempts") or []
    if not attempts:
        return "ERROR"
    outcomes = [a.get("outcome") for a in attempts]
    for fixed in ("PASS", "ASSERT_FAIL", "EXCEPTION_FAIL"):
        if all(o == fixed for o in outcomes):
            return fixed
    if any(o == "TIMEOUT" for o in outcomes):
        return "TIMEOUT"
    if any(o == "ERROR" for o in outcomes):
        return "ERROR"
    if any(o == "PASS" for o in outcomes) and any(o in ("ASSERT_FAIL", "EXCEPTION_FAIL") for o in outcomes):
        return "FLAKY"
    return outcomes[0] or "ERROR"


def _first_attempt(phase: dict | None) -> dict:
    if isinstance(phase, dict) and phase.get("attempts"):
        return phase["attempts"][0]
    return {}


def _read_bundle_text(bundle_dir: Path | None, rel_path: str, limit: int = 8192) -> str | None:
    if bundle_dir is None:
        return None
    target = bundle_dir / rel_path
    if not target.is_file() or target.is_symlink():
        return None
    raw = target.read_bytes()[:limit]
    return raw.decode("utf-8", errors="replace")


def _find_quote_occurrence_lines(blob_text: str | None, oracle: dict) -> list[int]:
    quote = oracle.get("quote") or ""
    if not blob_text or not quote:
        return []
    ws = oracle.get("whitespace_policy") or "verbatim"
    blob = blob_text.encode("utf-8")
    occ: list[int] = []
    if ws == "verbatim":
        qbytes = quote.encode("utf-8")
        qlen = len(qbytes)
        pos = 0
        while qlen and pos <= len(blob) - qlen:
            idx = blob.find(qbytes, pos)
            if idx < 0:
                break
            occ.append(blob.count(b"\n", 0, idx) + 1)
            pos = idx + qlen
        return occ
    nq = re.sub(r"[ \t\r\n]+", " ", quote.strip(" \t\r\n")).encode("utf-8")
    if not nq:
        return []
    nb, lm = bytearray(), []
    line, pl, pend = 1, 1, False
    for b in blob:
        if b in (0x20, 0x09, 0x0d, 0x0a):
            if nb and not pend:
                pend, pl = True, line
            if b == 0x0a:
                line += 1
        else:
            if pend:
                nb.append(0x20)
                lm.append(pl)
                pend = False
            nb.append(b)
            lm.append(line)
    hay = bytes(nb)
    pos, qlen = 0, len(nq)
    while pos <= len(hay) - qlen:
        idx = hay.find(nq, pos)
        if idx < 0:
            break
        occ.append(lm[idx])
        pos = idx + qlen
    return occ


def _find_oracle_context_and_exceptions(
    blob_text: str | None, oracle: dict, occ_lines: list[int] | None = None,
) -> list[str]:
    if not blob_text:
        return []
    lines = blob_text.splitlines()
    span = oracle.get("selected_span") or {}
    line_start = span.get("line_start")
    line_end = span.get("line_end") or line_start
    if not isinstance(line_start, int) or line_start < 1 or line_start > len(lines):
        quote = (oracle.get("quote") or "").strip()
        line_start = next((i + 1 for i, ln in enumerate(lines) if quote and quote in ln), None)
        line_end = line_start
    occ = occ_lines if occ_lines is not None else _find_quote_occurrence_lines(blob_text, oracle)
    out = []
    shown_first = None
    if len(occ) > 1 and line_start is not None and 1 <= occ[0] <= len(lines) and occ[0] != line_start:
        shown_first = occ[0]
        out.append(
            f"  {shown_first:>3} │ {lines[shown_first - 1]}   "
            f"← first occurrence (1/{len(occ)} matches; selected line {line_start})"
        )
    if line_start is not None:
        occ_tag = f"   ← selected ({len(occ)} occurrences, first at line {occ[0]})" if len(occ) > 1 else ""
        for ln_no in range(line_start, min(len(lines), (line_end or line_start)) + 1):
            suffix = occ_tag if ln_no == line_start else ""
            out.append(f"▶ {ln_no:>3} │ {lines[ln_no - 1]}{suffix}")
    # Hunt for possible exception clauses in the same BASE document (owner judgment).
    found = 0
    for idx, line in enumerate(lines, 1):
        if line_start is not None and line_start <= idx <= (line_end or line_start):
            continue
        if shown_first is not None and idx == shown_first:
            continue
        if EXCEPTION_RE.search(line):
            out.append(f"  {idx:>3} │ {line}   ← possible exception? (owner judgment)")
            found += 1
            if found >= 3:
                break
    return out


def _inventory_diff_for_witness(witness: dict) -> tuple[list[str], list[str]] | None:
    conc = witness.get("conclusion") or {}
    phases = witness.get("phases") or {}
    rc = conc.get("reason_code")
    br = conc.get("base_relation")
    if rc == "suite_on_variant_inventory_mismatch":
        exp_p, act_p = phases.get("suite_on_head"), phases.get("suite_on_variant")
    elif rc == "candidate_on_variant_inventory_mismatch":
        exp_p, act_p = phases.get("candidate_on_head"), phases.get("candidate_on_variant")
    elif br == "inventory_diverged":
        exp_p, act_p = phases.get("candidate_on_head"), phases.get("candidate_on_base")
    else:
        return None
    exp_ids = _first_attempt(exp_p).get("executed_ids") or []
    act_ids = _first_attempt(act_p).get("executed_ids") or []
    exp_c, act_c = Counter(exp_ids), Counter(act_ids)
    return sorted((exp_c - act_c).elements()), sorted((act_c - exp_c).elements())


def _compact_patch_preview(patch_text: str | None, max_lines: int = 16) -> str | None:
    if not patch_text:
        return None
    lines = patch_text.splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[:max_lines]) + f"\n... ({len(lines) - max_lines} more lines)"


def _require_parity(witness: dict, *, v_result: dict | None, mit_result: dict | None, verified_parity: bool) -> None:
    if not isinstance(witness, dict) or witness.get("schema") != "countergreen.witness/2":
        raise ValueError("refusing to render review card: expected countergreen.witness/2")
    if "owner_decision" not in witness or witness["owner_decision"] is not None:
        raise ValueError("refusing to render review card: owner_decision must be null")
    if v_result is not None or mit_result is not None:
        if not (isinstance(v_result, dict) and isinstance(mit_result, dict)
                and v_result.get("ok") is True and mit_result.get("ok") is True
                and v_result == mit_result):
            raise ValueError("refusing to render review card: V != MIT verification parity failed")
    elif not verified_parity:
        raise ValueError("refusing to render review card: verified V == MIT parity is required")


def render_no_offer_line(
    *, obligations_replayed: int, uncovered: list[str] | None = None, omitted_files: int = 0,
) -> str:
    gaps = list(uncovered or [])
    if omitted_files > 0:
        gaps.append(f"{omitted_files} omitted file" + ("s" if omitted_files != 1 else ""))
    not_covered = ", ".join(gaps) if gaps else "none declared"
    noun = "obligation" if obligations_replayed == 1 else "obligations"
    return (
        f"Countergreen · no offer · {obligations_replayed} {noun} replayed on HEAD, all hold ✓ · "
        f"not covered: {not_covered} · bounded search ≠ proof of absence · owner_decision: null"
    )


def _render_proof_l2(witness: dict, bundle_hint: str) -> list[str]:
    conc = witness["conclusion"]
    pol = witness["policy"]
    eff = pol["effective"]
    sb = conc["sandbox"]
    oracle = witness["oracle"]
    subj = witness["subject"]
    summary = (
        f"Proof · V ↔ MIT verified · {eff['repeats']}× {sb['profile']} {sb['backend']} · SHA-256 digests"
    )
    lines = [f"<details><summary>{summary}</summary>", ""]
    lines.append("| Phase | Outcome | Exit codes | Cached |")
    lines.append("|---|---|---|---|")
    for name, ph in witness["phases"].items():
        if ph is None:
            continue
        attempts = ph.get("attempts") or []
        codes = ", ".join(str(a.get("exit_code")) for a in attempts)
        cached = "yes" if ph.get("cached_observation") else "no"
        lines.append(f"| `{name}` | `{_phase_outcome(ph)}` | `{codes}` | {cached} |")
    lines.append("")
    lines.append(f"- `semantic_fingerprint`: `{witness['semantic_fingerprint']}`")
    lines.append(f"- `policy_sha256`: `{pol['policy_sha256']}`")
    if eff.get("expect_failure"):
        lines.append(f"- **Property filter:** `{eff['expect_failure']}`")
    lines.append(f"- `base_relation`: `{conc['base_relation']}` · `positive_control`: `{conc['positive_control']}` · `reason_code`: `{conc['reason_code']}`")
    inv_diff = _inventory_diff_for_witness(witness)
    if inv_diff is not None:
        missing_ids, added_ids = inv_diff
        miss = ", ".join(f"`{_esc_md(i)}`" for i in missing_ids) if missing_ids else "none"
        added = ", ".join(f"`{_esc_md(i)}`" for i in added_ids) if added_ids else "none"
        lines.append(f"- **Inventory diff:** `missing_ids`: [{miss}] · `added_ids`: [{added}]")
    if oracle.get("blob_sha256"):
        lines.append(f"- `oracle.blob_sha256`: `{oracle['blob_sha256']}`")
    cand_sha = (subj.get("candidate") or {}).get("patch_sha256")
    if cand_sha:
        lines.append(f"- `candidate.patch_sha256`: `{cand_sha}`")
    var_sha = (subj.get("variant") or {}).get("patch_sha256")
    if var_sha:
        lines.append(f"- `variant.patch_sha256`: `{var_sha}`")
    lines.append(f"- Verify offline: `cg verify --dir {bundle_hint}` · `python3 verifier/cg_verify.py --dir {bundle_hint}`")
    lines.append("</details>")
    return lines


def _render_check_rows(phase: dict | None, control_ids: list[str]) -> list[str]:
    attempt = _first_attempt(phase)
    failed = attempt.get("failed_checks") or []
    executed = attempt.get("executed_ids") or []
    failed_ids = {fc.get("test_id") for fc in failed}
    rows = []
    for fc in failed[:4]:
        tid = _esc_md(str(fc.get("test_id") or "candidate"))
        sig = _esc_md(str(fc.get("signature") or "failed"))
        kind_tag = " *(exception)*" if fc.get("kind") == "exception" else ""
        rows.append(f"| ✗ `{tid}` | `{sig}`{kind_tag} |")
    if not rows:
        out = _phase_outcome(phase)
        detail = _esc_md(str(attempt.get("error_detail") or out))
        rows.append(f"| {'✓' if out == 'PASS' else '✗'} `candidate` | `{detail}` |")
    for cid in control_ids[:3]:
        if cid in executed and cid not in failed_ids:
            rows.append(f"| ✓ `{_esc_md(cid)}` | positive control passed |")
        else:
            rows.append(f"| ✗ `{_esc_md(cid)}` | positive control did not pass |")
    return rows


def _reproduce_cmd_line(witness: dict, bundle_hint: str) -> str:
    subj = witness.get("subject") or {}
    cand_cmd = (subj.get("candidate") or {}).get("cmd") or []
    verify_cmd = f"cg verify --dir {bundle_hint}"
    if isinstance(cand_cmd, list) and cand_cmd and all(isinstance(x, str) for x in cand_cmd):
        return f"`{_esc_md(shlex.join(cand_cmd))}` · `{verify_cmd}`"
    return f"`{verify_cmd}`"


def _promise_line(oracle: dict, rel_label: str, occ_note: str) -> str:
    ref = oracle.get("ref") or oracle.get("blob_path") or oracle.get("kind") or "declared source"
    quote = (oracle.get("quote") or "").strip()
    if quote:
        return f"- **Existing promise** (**Rule** · `{ref}` ({rel_label} ✓{occ_note})): “{_esc_md(quote)}”"
    return f"- **Existing promise** (**Rule** · `{ref}` ({rel_label} ✓{occ_note}))"


def _counterexample_line(phase: dict | None, repeats: int, net_label: str, *, variant: bool = False) -> str:
    first_fc = (_first_attempt(phase).get("failed_checks") or [{}])[0]
    tid = _esc_md(str(first_fc.get("test_id") or "candidate"))
    sig = _esc_md(str(first_fc.get("signature") or _phase_outcome(phase)))
    scope = "variant missed by existing suite" if variant else "PR HEAD"
    return f"- **Observed counterexample:** `{tid}` — `{sig}` ({scope}; {repeats}× isolated, {net_label} ✓)"


def render_review_card(
    witness: dict,
    *,
    bundle_dir: Path | None = None,
    oracle_blob: bytes | None = None,
    candidate_patch: bytes | None = None,
    variant_patch: bytes | None = None,
    v_result: dict | None = None,
    mit_result: dict | None = None,
    verified_parity: bool = False,
    bundle_hint: str = "./witness",
    no_offer_meta: dict | None = None,
) -> str:
    """Render Review Card /2 (L0/L1/L2 Markdown). Fails closed unless V == MIT parity holds."""
    _require_parity(witness, v_result=v_result, mit_result=mit_result, verified_parity=verified_parity)
    conc = witness["conclusion"]
    sem = conc["semantic_status"]
    subj = witness["subject"]
    cand = subj.get("candidate") or {}
    vari = subj.get("variant") or {}
    oracle = witness["oracle"]
    eff = witness["policy"]["effective"]
    sb = conc["sandbox"]
    ctrl_ids = list(cand.get("control_test_ids") or [])
    net_label = "network denied" if sb.get("network_denied") else "local_trusted"
    rel_label = SOURCE_RELATION_LABELS.get(oracle.get("source_relation", ""), oracle.get("source_relation", ""))

    # Scenario 4: Silence with receipt (no_offer)
    if no_offer_meta is not None or sem in ("variant_already_caught", "candidate_non_discriminating"):
        meta = no_offer_meta or {}
        return render_no_offer_line(
            obligations_replayed=int(meta.get("obligations_replayed", 1)),
            uncovered=meta.get("uncovered"),
            omitted_files=int(meta.get("omitted_files", 0)),
        ) + "\n"

    # Scenario 3: Light owner_question (2-column options table, zero gate tone)
    if sem == "unresolved_policy" and isinstance(oracle.get("policy_question"), dict):
        pq = oracle["policy_question"]
        opts = pq.get("options") or []
        lines = [
            "### Countergreen · owner question · advisory",
            "",
            f"**{_esc_md(pq['question'])}** ✎",
            "",
        ]
        if len(opts) >= 2:
            a, b = opts[0], opts[1]
            lines.append(f"| Option A (`{_esc_md(a['label'])}`) | Option B (`{_esc_md(b['label'])}`) |")
            lines.append("|---|---|")
            lines.append(f"| {_esc_md(a['acceptance_criterion'])} ✎ | {_esc_md(b['acceptance_criterion'])} ✎ |")
            for extra in opts[2:]:
                lines.append(f"- Additional option `{_esc_md(extra['label'])}`: {_esc_md(extra['acceptance_criterion'])} ✎")
            lines.append("")
        lines.append("**Your call** · Pick an option, or ignore — *nothing is blocked.*")
        lines.append("")
        lines.extend(_render_proof_l2(witness, bundle_hint))
        lines.append("")
        lines.append("Owner decision: null")
        return "\n".join(lines) + "\n"

    blob_text = (
        oracle_blob.decode("utf-8", errors="replace") if oracle_blob is not None
        else _read_bundle_text(bundle_dir, "blobs/oracle.bin")
    )
    cand_patch_text = (
        candidate_patch.decode("utf-8", errors="replace") if candidate_patch is not None
        else _read_bundle_text(bundle_dir, "patches/candidate.patch")
    )
    var_patch_text = (
        variant_patch.decode("utf-8", errors="replace") if variant_patch is not None
        else _read_bundle_text(bundle_dir, "patches/variant.patch")
    )
    occ_lines = _find_quote_occurrence_lines(blob_text, oracle)
    occ_note = f" · {len(occ_lines)} occurrences, first at line {occ_lines[0]}" if len(occ_lines) > 1 else ""
    ctx_lines = _find_oracle_context_and_exceptions(blob_text, oracle, occ_lines)

    # Scenario 1: Defect witness on PR HEAD
    if sem == "defect_witness":
        cand_head = witness["phases"].get("candidate_on_head")
        first_fc = (_first_attempt(cand_head).get("failed_checks") or [{}])[0]
        title = cand.get("summary") or first_fc.get("signature") or "Candidate assertion failed on PR HEAD."
        br = conc["base_relation"]
        br_desc = BASE_RELATION_EXPLANATIONS.get(br, br)
        lines = [
            "### Countergreen · defect observed on PR HEAD · advisory",
            "",
            f"**{_esc_md(title)}** ✎",
            "",
            _promise_line(oracle, rel_label, occ_note),
            _counterexample_line(cand_head, eff["repeats"], net_label),
            f"- **Reproduce command:** {_reproduce_cmd_line(witness, bundle_hint)}",
            "",
            f"| Replayed on HEAD ({eff['repeats']}× isolated, {net_label}) ✓ | |",
            "|---|---|",
            *_render_check_rows(cand_head, ctrl_ids),
            "",
        ]
        lines.append(f"**Origin** · `{conc['attribution']}` (`{br}`) — {br_desc}")
        lines.append("**Your call** · ① real bug · ② intended · ③ not useful — *nothing was changed or blocked.*")
        lines.append("")
        # L1 click-to-expand
        lines.append("<details><summary>Inspect choices · test · rule &amp; exceptions · reproduce locally</summary>")
        lines.append("")
        lines.append("| Pick | Meaning | Next step (yours) |")
        lines.append("|---|---|---|")
        lines.append("| ① Real bug | Rule applies here | Fix the code; keep test via `git apply patches/candidate.patch` |")
        lines.append("| ② Intended | Behavior is exempt | Ignore; optionally clarify the exception in the doc |")
        lines.append("| ③ Not useful | Noise / out of scope | Ignore (a 1-line reason helps calibrate) |")
        if ctx_lines:
            lines.extend(["", f"**Rule in context (`{oracle.get('blob_path') or oracle.get('ref')}` @ BASE):**",
                          "```text", *ctx_lines, "```"])
        preview = _compact_patch_preview(cand_patch_text)
        if preview:
            lines.extend(["", "**Candidate test patch:**", "```diff", preview, "```"])
        lines.extend(["", f"**Reproduce:** `cg verify --dir {bundle_hint}`", "</details>", ""])
        lines.extend(_render_proof_l2(witness, bundle_hint))
        lines.extend(["", "Owner decision: null"])
        return "\n".join(lines) + "\n"

    # Scenario 2: Gap witness (variant survives existing suite, caught by candidate)
    if sem == "gap_witness":
        cand_var = witness["phases"].get("candidate_on_variant")
        title = vari.get("summary") or cand.get("summary") or "Existing suite missed a plausible variant."
        lines = [
            "### Countergreen · test gap observed on PR HEAD · advisory",
            "",
            f"**{_esc_md(title)}** ✎",
            "*Existing suite passed on the variant; candidate caught it (does not prove a defect on HEAD).*",
            "",
            _promise_line(oracle, rel_label, occ_note),
            _counterexample_line(cand_var, eff["repeats"], net_label, variant=True),
            f"- **Reproduce command:** {_reproduce_cmd_line(witness, bundle_hint)}",
            "",
            f"| Replayed on variant ({eff['repeats']}× isolated, {net_label}) ✓ | |",
            "|---|---|",
            "| ✓ `existing_suite` | `PASS` on plausible variant (gap) |",
            *_render_check_rows(cand_var, ctrl_ids),
            "",
        ]
        lines.append("**Your call** · ① keep test · ② out of scope · ③ not useful — *nothing was changed or blocked.*")
        lines.append("")
        lines.append("<details><summary>Inspect choices · test &amp; variant · rule &amp; exceptions · reproduce locally</summary>")
        lines.append("")
        lines.append("| Pick | Meaning | Next step (yours) |")
        lines.append("|---|---|---|")
        lines.append("| ① Keep test | Worth guarding against regression | Apply via `git apply patches/candidate.patch` |")
        lines.append("| ② Out of scope | Variant not realistic here | Ignore |")
        lines.append("| ③ Not useful | Noise / redundant | Ignore |")
        if ctx_lines:
            lines.extend(["", f"**Rule in context (`{oracle.get('blob_path') or oracle.get('ref')}` @ BASE):**",
                          "```text", *ctx_lines, "```"])
        c_prev = _compact_patch_preview(cand_patch_text)
        if c_prev:
            lines.extend(["", "**Candidate test patch:**", "```diff", c_prev, "```"])
        v_prev = _compact_patch_preview(var_patch_text)
        if v_prev:
            lines.extend(["", "**Plausible variant patch:**", "```diff", v_prev, "```"])
        lines.extend(["", f"**Reproduce:** `cg verify --dir {bundle_hint}`", "</details>", ""])
        lines.extend(_render_proof_l2(witness, bundle_hint))
        lines.extend(["", "Owner decision: null"])
        return "\n".join(lines) + "\n"

    # Fallback for inconclusive / invalid_oracle / behavioral_divergence (always honest & concise)
    lines = [
        f"### Countergreen · {sem} · advisory",
        "",
        f"**Reason:** `{conc['reason_code']}` · **Replay:** `{conc['replay_status']}` · **Completion:** `{conc['completion_state']}`",
        "",
        *_render_proof_l2(witness, bundle_hint),
        "",
        "Owner decision: null",
    ]
    return "\n".join(lines) + "\n"


def extract_card_l0(card_md: str) -> str:
    """Return the L0 (always-visible) slice of a Review Card /2 plus literal owner_decision line."""
    idx = card_md.find("<details>")
    if idx == -1:
        return card_md.strip()
    l0 = card_md[:idx].rstrip()
    if "Owner decision: null" not in l0 and "owner_decision: null" not in l0:
        l0 += "\n\nOwner decision: null"
    return l0


def render_terminal_l0(card_md: str) -> str:
    """Render L0 cleanly for a terminal (no HTML <details> clutter)."""
    return extract_card_l0(card_md)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--dir", type=Path, dest="bundle_dir")
    src.add_argument("--witness", type=Path)
    parser.add_argument("--v-json", type=Path, required=True)
    parser.add_argument("--mit-json", type=Path, required=True)
    parser.add_argument("--mode", choices=("md", "l0"), default="md")
    args = parser.parse_args(argv)
    wpath = (args.bundle_dir / "witness.json") if args.bundle_dir else args.witness
    witness = json.loads(wpath.read_bytes())
    v_res = json.loads(args.v_json.read_bytes())
    mit_res = json.loads(args.mit_json.read_bytes())
    card = render_review_card(
        witness, bundle_dir=args.bundle_dir, v_result=v_res, mit_result=mit_res,
        bundle_hint=str(args.bundle_dir or wpath.parent),
    )
    print(render_terminal_l0(card) if args.mode == "l0" else card, end="" if args.mode == "md" else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
