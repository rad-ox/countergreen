#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Verify Countergreen JSON evidence offline, without executing the recorded tests."""

import argparse
from collections import Counter
from decimal import Decimal, DecimalException, MAX_EMAX, MIN_EMIN, localcontext
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import sys


RECORD = "countergreen.record/1"
WITNESS_V2 = "countergreen.witness/2"
SHRINK_V1 = "countergreen.shrink/1"
HANDOFF_V1 = "countergreen.handoff/1"
CHECK_V1 = "countergreen.check/1"
HISTORY_V1 = "countergreen.history/1"
CHECK_OUTCOMES = ("PASS", "ASSERT_FAIL", "EXCEPTION_FAIL", "ERROR", "TIMEOUT", "SKIP", "ZERO_TESTS",
                  "INVENTORY_MISMATCH", "FLAKY")
# Least to most urgent: a combined verdict reports the most urgent run.
CHECK_VERDICTS = ("base_tests_pass", "preexisting_failure", "inconclusive", "base_tests_incompatible",
                  "base_tests_fail")
STUB_LANGUAGES = frozenset(("python_pytest", "python_unittest", "js_ts", "rust_cargo", "java_junit", "go_test"))
CONTRACT_ID_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9_-]*@[0-9]+")
COMPLETIONS = "completed partial failed safely_aborted"
SOURCES = "spec doc reference_impl fixture metamorphic owner_question characterization"
INDEPENDENT_SOURCES = frozenset(("spec", "doc", "reference_impl", "fixture", "metamorphic"))
MIN_QUOTE_LEN = 8
WITNESSES = ("gap_witness defect_witness unresolved_policy variant_already_caught "
             "candidate_non_discriminating invalid_oracle inconclusive")
SEMANTIC_STATUSES = WITNESSES + " behavioral_divergence"
REPLAY_STATUSES = "baseline_stable variant_survives candidate_passes candidate_assert_fails inconclusive"
HEAD_RESULTS = "pass defect_observed inconclusive not_run"
VARIANT_RESULTS = "discriminated already_caught non_discriminating not_applicable inconclusive"
BASE_RELATIONS = ("pass_on_base same_check_and_signature different_check_or_signature "
                  "inventory_diverged symbol_absent_on_base base_runtime_error not_run")
ATTRIBUTIONS = "introduced_candidate preexisting_candidate contract_change not_applicable unknown"
POSITIVE_CONTROLS = "passed failed not_provided"
SOURCE_RELATIONS = "unchanged_blob unchanged_span changed_span absent unverified"
PHASES = ("suite_on_head", "candidate_on_head", "suite_on_variant", "candidate_on_variant",
          "combined_on_head", "combined_on_variant", "candidate_on_base")
V1_PHASES = ("suite_on_head", "suite_on_variant", "candidate_on_head", "candidate_on_variant")
ADAPTERS = ("none", "pytest_junit", "vitest_json", "go_json", "tap", "cargo", "cargo-nextest", "v_test")
STRUCTURED_ADAPTERS = frozenset(ADAPTERS) - {"none"}
ATTEMPT_OUTCOMES = "PASS ASSERT_FAIL EXCEPTION_FAIL ERROR SKIP ZERO_TESTS TIMEOUT INVENTORY_MISMATCH"
PREFLIGHT_ORACLE_REASONS = frozenset("""
quote_not_verified expected_source_quote_too_short expected_source_file_unreadable
invalid_policy_question invalid_policy_option insufficient_policy_options
patch_path_traversal_forbidden candidate_patch_overlaps_variant_paths
candidate_patch_modifies_non_test_file variant_patch_modifies_test_suite
""".split())
PREFLIGHT_ABORT_REASONS = frozenset("""
repo_root_missing repo_root_not_toplevel invalid_revision git_repository_unavailable
variant_patch_unreadable candidate_patch_unreadable unsafe_scratch_directory
""".split())
REASON_CODES = (
    "candidate_rejected_head candidate_rejected_variant variant_already_caught "
    "obligation_holds_on_head candidate_passed_variant owner_question source_modified_by_head "
    "quote_not_verified expected_source_quote_too_short expected_source_file_unreadable "
    "invalid_policy_question invalid_policy_option insufficient_policy_options "
    "defect_witness_forbidden_for_source_kind defect_witness_requires_source_ref_and_quote "
    "defect_witness_requires_verified_blob_quote gap_witness_requires_verified_blob_quote "
    "patch_path_traversal_forbidden candidate_patch_overlaps_variant_paths "
    "candidate_patch_modifies_non_test_file variant_patch_modifies_test_suite "
    "baseline_already_red candidate_missing defect_witness_requires_structured_adapter "
    "exception_requires_positive_control positive_control_failed module_escaped_expected_tree "
    "sandbox_cleanup_failed suite_on_head_missing suite_on_head_inconclusive "
    "candidate_on_head_missing candidate_on_head_inconclusive suite_on_variant_missing "
    "suite_on_variant_inconclusive candidate_on_variant_missing candidate_on_variant_inconclusive "
    "combined_on_head_missing combined_on_variant_missing combined_suite_interference "
    "combined_variant_mismatch suite_on_variant_inventory_mismatch "
    "candidate_on_variant_inventory_mismatch invalid_phase_evidence repo_root_missing "
    "repo_root_not_toplevel invalid_revision git_repository_unavailable "
    "variant_patch_unreadable candidate_patch_unreadable unsafe_scratch_directory replay_failed"
)
SYMBOL_ERR_MARKERS = (
    "ImportError", "ModuleNotFoundError", "AttributeError", "NameError",
    "Cannot find module", "Cannot find package", "cannot import name",
    "has no attribute", "undefined:", "symbol_absent",
)
HEX = re.compile(r"[0-9a-f]{64}")
GIT_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
JSON_MAX_DEPTH = 64


class DecodeError(ValueError):
    """Malformed evidence, as distinct from a semantic verification error."""


def _check_json_limits(root):
    stack = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        t = type(cur)
        if t is dict:
            if depth >= JSON_MAX_DEPTH:
                raise DecodeError("CG-E003: JSON nesting exceeds 64")
            for key, val in cur.items():
                if any(0xD800 <= ord(ch) <= 0xDFFF for ch in key):
                    raise DecodeError("CG-E003: lone UTF-16 surrogate")
                stack.append((val, depth + 1))
        elif t is list:
            if depth >= JSON_MAX_DEPTH:
                raise DecodeError("CG-E003: JSON nesting exceeds 64")
            for item in cur:
                stack.append((item, depth + 1))
        elif t is str:
            if any(0xD800 <= ord(ch) <= 0xDFFF for ch in cur):
                raise DecodeError("CG-E003: lone UTF-16 surrogate")


def decode(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    def reject(token):
        raise ValueError(f"non-JSON constant {token}")

    try:
        parsed = json.loads(data.decode("utf-8", errors="strict"), object_pairs_hook=unique,
                            parse_float=Decimal, parse_constant=reject)
    except (ValueError, DecimalException, RecursionError) as error:
        raise DecodeError(f"CG-E003: {error}") from error
    _check_json_limits(parsed)
    return parsed


def number(value):
    return type(value) is int or (type(value) is Decimal and value.is_finite())


def integer(value):
    return number(value) and (type(value) is int or value == value.to_integral_value())


def canonical_json(value):
    t = type(value)
    if value is None:
        return "null"
    if t is bool:
        return "true" if value else "false"
    if t is int:
        return str(value)
    if t is Decimal:
        if value == 0:
            return "0"
        return str(value)
    if t is str:
        return json.dumps(value, ensure_ascii=False)
    if t is list:
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if t is dict:
        keys = sorted(value.keys(), key=lambda s: [ord(ch) for ch in s.encode("utf-16-be").decode("latin-1")])
        return "{" + ",".join(f"{canonical_json(k)}:{canonical_json(value[k])}" for k in keys) + "}"
    raise ValueError(f"unsupported JSON value: {t}")


# Frozen schema shapes embedded so this file can also be used on its own.
NULL = type(None)
TEXT = (str, NULL)
NONEMPTY_STR = lambda v: type(v) is str and len(v) > 0
STRINGS = [str]
NAT = lambda v: integer(v) and v >= 0
POS = lambda v: integer(v) and v >= 1
NONNEG = lambda v: number(v) and v >= 0
DIGEST = lambda v: type(v) is str and HEX.fullmatch(v) is not None
GIT_DIGEST = lambda v: type(v) is str and GIT_SHA.fullmatch(v) is not None
COMMAND = lambda v: type(v) is list and bool(v) and all(type(x) is str for x in v)

COMMON = dict(schema=RECORD, completion_state=COMPLETIONS, owner_decision=NULL,
              disposition="ephemeral generated", errors=STRINGS)
COUNTS = dict(total=NAT, passed=NAT, failed=NAT, timed_out=NAT, consistent=bool, exit_codes=[integer])
RUN = dict(COUNTS, duration_ms=[number], output_tail=str)
SOURCE = dict(kind=SOURCES, ref=TEXT, quote=TEXT, quote_verified=(bool, NULL))
QUESTION = dict(question=str, options=[dict(label=str, acceptance_criterion=str)])
V1_WITNESS = dict(
    COMMON, record_kind="witness_replay", revs=dict(base=TEXT, head=TEXT), repeats=POS,
    variant=dict(present=bool, patch_sha256=TEXT, summary=TEXT, touched_paths=STRINGS),
    test_cmd=COMMAND, candidate=dict(cmd=(STRINGS, NULL), patch_sha256=TEXT, summary=TEXT,
                                     touched_paths=STRINGS),
    expected_source=SOURCE, runs={p: RUN if i == 0 else (RUN, NULL) for i, p in enumerate(V1_PHASES)},
    witness_class=WITNESSES, reason=str, policy_question=(QUESTION, NULL),
)


def counts_by_status(value):
    return type(value) is dict and all(NAT(count) for count in value.values())


TRIAGE = dict(
    COMMON, record_kind="stryker_triage", report_path=str, report_sha256=str,
    schema_version_detected=str, repo_rev=TEXT, report_rev=TEXT, usable_for_pr=bool, stale=bool,
    staleness_reasons=STRINGS, provenance=dict(sources_checked=NAT, test_files_checked=NAT,
                                              revision_checked=bool, scope_files_missing_from_report=STRINGS),
    raw_counts=dict(total=integer, by_status=counts_by_status),
    filtered_counts=dict(total=integer, by_status=counts_by_status, actionable=integer),
    mutants=[dict(id=str, file=str, mutator=str, status=str, start_line=integer, end_line=integer,
                  replacement=TEXT, snippet=str, stale=bool, actionable=bool)],
)
PRIORITIES = ("P1", "P2", "P3")
RISK = dict(risk_id=str, priority=" ".join(PRIORITIES))
BUDGET = dict(
    COMMON, record_kind="budget_plan", mode="additions_only", budget=NONNEG,
    selection_method="exact greedy_heuristic", exact_limit=POS,
    selected=[dict(id=str, cost=number, cost_basis="measured estimated", covers=[RISK])],
    excluded=[dict(id=str, reason=str, baseline_status=str)], uncovered_risks=[RISK],
    totals=dict(selected_count=integer, total_cost=number, measured_cost=number, estimated_cost=number,
                **{f"{prefix}_{p.lower()}": integer for prefix in ("covered", "total") for p in PRIORITIES}),
)

SANDBOX_SHAPE = dict(profile="local_trusted hermetic untrusted_pr", backend="worktree bwrap oci",
                     network_denied=bool, cleanup_verified=bool)
ATTEMPT_SHAPE = dict(
    exit_code=integer, timed_out=bool, signaled=bool, duration_ms=NONNEG, outcome=ATTEMPT_OUTCOMES,
    executed_ids=STRINGS, skipped_ids=STRINGS,
    failed_checks=[dict(test_id=str, kind="assertion exception", signature=str)],
    error_detail=str,
)
PHASE_V2_SHAPE = dict(
    adapter=" ".join(ADAPTERS), cached_observation=bool, sandbox=SANDBOX_SHAPE,
    module_provenance=[dict(module=str, kind="resolution_probe runtime_load",
                            resolved_path=str, sha256=DIGEST, in_expected_tree=bool)],
    attempts=[ATTEMPT_SHAPE],
)
WITNESS_V2_SHAPE = dict(
    schema=WITNESS_V2, rules_version="2", owner_decision=NULL,
    semantic_fingerprint=DIGEST, disposition="ephemeral generated",
    subject=dict(
        base_rev=(GIT_DIGEST, NULL), head_rev=(GIT_DIGEST, NULL),
        base_tree_sha=(GIT_DIGEST, NULL), head_tree_sha=(GIT_DIGEST, NULL),
        from_working_tree=bool, test_cmd=COMMAND,
        candidate=dict(cmd=(STRINGS, NULL), patch_sha256=(DIGEST, NULL), summary=TEXT,
                       touched_paths=STRINGS, control_test_ids=STRINGS),
        variant=dict(present=bool, patch_sha256=(DIGEST, NULL), summary=TEXT, touched_paths=STRINGS),
        combined_cmd=(STRINGS, NULL),
    ),
    policy=dict(
        profile_name=TEXT, source_sha256=(DIGEST, NULL), policy_sha256=DIGEST,
        effective=dict(
            repeats=POS, timeout_ms=POS, whitespace_policy="verbatim normalized_ws",
            adapter=" ".join(ADAPTERS), sandbox_profile="local_trusted hermetic untrusted_pr",
            sandbox_backend="worktree bwrap oci", network_denied=bool,
            require_combined=bool, require_base_attribution=bool, skip_base_candidate=bool,
            strict_witness=bool, allow_candidate_paths=STRINGS, max_output_bytes=POS,
            expect_failure=TEXT,
        ),
    ),
    oracle=dict(
        SOURCE, blob_rev=(GIT_DIGEST, NULL), blob_path=TEXT, blob_sha256=(DIGEST, NULL),
        whitespace_policy="verbatim normalized_ws",
        selected_span=(dict(byte_start=NAT, byte_end=NAT, line_start=POS, line_end=POS), NULL),
        source_relation=SOURCE_RELATIONS, policy_question=(QUESTION, NULL),
    ),
    phases=dict.fromkeys(PHASES, (PHASE_V2_SHAPE, NULL)),
    conclusion=dict(
        replay_status=REPLAY_STATUSES, semantic_status=SEMANTIC_STATUSES,
        head_result=HEAD_RESULTS, variant_result=VARIANT_RESULTS,
        base_relation=BASE_RELATIONS, attribution=ATTRIBUTIONS,
        positive_control=POSITIVE_CONTROLS, completion_state=COMPLETIONS,
        reason_code=REASON_CODES, sandbox=SANDBOX_SHAPE, errors=STRINGS,
    ),
    attachments=[dict(role="oracle_blob candidate_patch variant_patch output_tail",
                      rel_path=NONEMPTY_STR, sha256=DIGEST, bytes=NAT, required_for_strict=bool)],
)


def shape_errors(value, rule, path="$"):
    if isinstance(rule, dict) and type(value) is dict:
        missing = [f"{path}.{key}: required property missing" for key in sorted(rule.keys() - value.keys())]
        extra = [f"{path}.{key}: unexpected property" for key in sorted(value.keys() - rule.keys())]
        return missing + extra + [error for key in sorted(rule.keys() & value.keys())
                                  for error in shape_errors(value[key], rule[key], f"{path}.{key}")]
    if isinstance(rule, list) and type(value) is list:
        return [error for i, item in enumerate(value)
                for error in shape_errors(item, rule[0], f"{path}[{i}]")]
    if isinstance(rule, tuple):
        branches = [shape_errors(value, branch, path) for branch in rule]
        if not all(branches):
            return []
        if type(value) in (dict, list):
            return next((errors for branch, errors in zip(rule, branches, strict=True) if type(branch) is type(value)),
                        [f"{path}: does not match allowed alternatives"])
        return [f"{path}: does not match allowed alternatives"]
    if isinstance(rule, str):
        return [] if type(value) is str and value in rule.split() else [f"{path}: expected one of {rule}"]
    if isinstance(rule, type):
        return [] if type(value) is rule else [f"{path}: expected {rule.__name__}"]
    if callable(rule):
        return [] if rule(value) else [f"{path}: invalid value"]
    return [f"{path}: expected {'object' if isinstance(rule, dict) else 'array'}"]


def check(condition, errors, message):
    if not condition:
        errors.append(message)


def compare_claim(value, field, expected, errors):
    check(value[field] == expected, errors,
          f"{field} mismatch: claimed {value[field]!r}, re-derived {expected!r}")


# --- Legacy countergreen.record/1 verification (triage, budget, read-only legacy witness_replay) ---

def record_run(run, repeats, path, errors):
    if run is None:
        return None
    codes = run["exit_codes"]
    passed = codes.count(0)
    timed_out = run["timed_out"] == 1
    total = len(codes) + timed_out
    consistent = not timed_out and len(set(codes)) == 1
    if not (run["timed_out"] in (0, 1) and run["total"] == len(run["duration_ms"]) == total <= repeats
            and run["passed"] == passed and run["failed"] == len(codes) - passed
            and run["consistent"] == consistent):
        errors.append(f"{path}: contradictory run summary")
        return "unusable"
    if not total:
        return None
    if not consistent or total != repeats or codes[0] < 0:
        return "unusable"
    return "green" if passed else "red"


V1_ORACLE_ABORTS = PREFLIGHT_ORACLE_REASONS | {"defect_witness_requires_source_ref_and_quote"}
V1_FAILED_REASONS = frozenset("""
replay_failed output_write_failed worktree_add_failed worktree_remove_failed scratch_git_init_failed
variant_patch_apply_failed candidate_patch_apply_failed
""".split()) | {f"{p}_launch_failed" for p in V1_PHASES}


def derive_v1_witness(record, runs, errors):
    source, candidate = record["expected_source"], record["candidate"]
    policy, variant = record["policy_question"], record["variant"]["present"]
    head, variant_suite, candidate_head, candidate_variant = (runs[p] for p in V1_PHASES)
    cmd = bool(candidate["cmd"])
    if not variant and (variant_suite or candidate_variant):
        errors.append("variant runs require variant.present")
    if not cmd and (candidate_head or candidate_variant):
        errors.append("candidate runs require a non-empty candidate.cmd")
    if record["errors"]:
        reason = record["reason"]
        if reason in V1_ORACLE_ABORTS:
            return "invalid_oracle", "safely_aborted"
        if reason in PREFLIGHT_ABORT_REASONS:
            return "inconclusive", "safely_aborted"
        check(reason in V1_FAILED_REASONS, errors, "unrecognized operational failure reason")
        return "inconclusive", "failed"
    visited = set()
    def read(phase):
        visited.add(phase)
        return runs[phase]
    def classify():
        if read("suite_on_head") in (None, "unusable"):
            return "inconclusive", "partial"
        if head == "red":
            return "inconclusive", "safely_aborted"
        if source["kind"] == "owner_question":
            if policy is not None and len(policy["options"]) >= 2:
                return "unresolved_policy", "completed"
            return "invalid_oracle", "safely_aborted"
        if variant:
            if read("suite_on_variant") in (None, "unusable"):
                return "inconclusive", "partial"
            if variant_suite == "red":
                return "variant_already_caught", "completed"
        if not cmd:
            return "inconclusive", "safely_aborted"
        if read("candidate_on_head") in (None, "unusable"):
            return "inconclusive", "partial"
        if candidate_head == "red":
            if (source["kind"] == "characterization" or not (source["ref"] or "").strip()
                    or len((source["quote"] or "").strip()) < 8 or source["quote_verified"] is False):
                return "invalid_oracle", "safely_aborted"
            return "defect_witness", "completed"
        if variant:
            if read("candidate_on_variant") in (None, "unusable"):
                return "inconclusive", "partial"
            if candidate_variant == "red":
                if source["quote_verified"] is False:
                    return "invalid_oracle", "safely_aborted"
                return "gap_witness", "completed"
        return "candidate_non_discriminating", "completed"
    res = classify()
    for phase in V1_PHASES:
        check(phase in visited or record["runs"][phase] is None, errors,
              f"{phase}: observation after replay would have stopped")
    return res


def verify_v1_witness(record, errors):
    runs = {p: record_run(run, record["repeats"], p, errors) for p, run in record["runs"].items()}
    witness, state = derive_v1_witness(record, runs, errors)
    compare_claim(record, "witness_class", witness, errors)
    compare_claim(record, "completion_state", state, errors)
    return dict(witness_class=witness, completion_state=state)


def exact_sum(values):
    amounts = [Decimal(v) for v in values if v != 0]
    if not amounts:
        return Decimal(0)
    width = max(v.adjusted() for v in amounts) - min(v.as_tuple().exponent for v in amounts) + 1
    if width > 10_000:
        raise ValueError("decimal scale exceeds verifier limit")
    with localcontext(prec=width + len(str(len(amounts))), Emax=MAX_EMAX, Emin=MIN_EMIN):
        return sum(amounts, Decimal(0))


def verify_triage(record, errors):
    raw, filtered = record["raw_counts"], record["filtered_counts"]
    mutants, usable = record["mutants"], record["usable_for_pr"]
    actual_status = Counter(m["status"] for m in mutants)
    actionable = sum(m["actionable"] for m in mutants)
    check(raw["total"] == exact_sum(raw["by_status"].values()), errors, "raw_counts.total mismatch")
    check(filtered["total"] == exact_sum(filtered["by_status"].values()) == len(mutants), errors,
          "filtered_counts.total mismatch")
    check(all(filtered["by_status"].get(s, 0) == actual_status[s]
              for s in filtered["by_status"].keys() | actual_status.keys()), errors,
          "filtered_counts.by_status mismatch with mutants")
    check(all(total <= raw["by_status"].get(s, 0) for s, total in actual_status.items()), errors,
          "filtered_counts.by_status exceeds raw_counts.by_status")
    check(filtered["actionable"] == actionable, errors, "filtered_counts.actionable mismatch")
    if usable:
        check(not record["stale"], errors, "usable_for_pr requires a non-stale report")
        for field in ("sources_checked", "test_files_checked"):
            check(record["provenance"][field] >= 1, errors, f"usable_for_pr requires provenance.{field}")
    for i, m in enumerate(mutants):
        if m["actionable"]:
            check(m["status"] != "Timeout" and usable and not m["stale"], errors,
                  f"mutants[{i}]: {m['status']} cannot be actionable without usable, non-stale non-Timeout evidence")
    return {}


def verify_budget(record, errors):
    selected, totals = record["selected"], record["totals"]
    ids = [row["id"] for row in selected]
    check(ids == sorted(set(ids)), errors, "selected IDs must be sorted and unique")
    check(totals["selected_count"] == len(selected), errors, "totals.selected_count mismatch")
    check(all(row["cost"] >= 0 for row in selected), errors, "selected costs must be nonnegative")
    for basis in ("measured", "estimated"):
        expected = exact_sum(row["cost"] for row in selected if row["cost_basis"] == basis)
        check(totals[f"{basis}_cost"] == expected, errors, f"totals.{basis}_cost mismatch")
    check(totals["total_cost"] == exact_sum((totals["measured_cost"], totals["estimated_cost"]))
          <= record["budget"], errors, "totals.total_cost must equal the cost sum and fit budget")
    covered = {(r["risk_id"], r["priority"]) for row in selected for r in row["covers"]}
    uncovered = {(r["risk_id"], r["priority"]) for r in record["uncovered_risks"]}
    check(len({rid for rid, _ in covered | uncovered}) == len(covered) + len(uncovered), errors,
          "covered and uncovered risk IDs must be disjoint with one priority per risk")
    check(len(uncovered) == len(record["uncovered_risks"]), errors, "duplicate uncovered risk")
    for priority in PRIORITIES:
        key = priority.lower()
        observed = sum(p == priority for _, p in covered)
        check(totals[f"covered_{key}"] == observed, errors, f"totals.covered_{key} mismatch")
        check(totals[f"total_{key}"] == observed + sum(p == priority for _, p in uncovered),
              errors, f"totals.total_{key} mismatch")
    return {}


# --- countergreen.witness/2 total verifier ---

def stripped_quote_len(text):
    return len((text or "").strip(" \t\r\n\v\f").encode("utf-8"))


def normalized_ws(text):
    return re.sub(r"[ \t\r\n]+", " ", text.strip(" \t\r\n"))


def normalized_blob_path(path):
    return (bool(path) and not any(c in path for c in "\\:\0")
            and all(part not in ("", ".", "..", ".git") for part in path.split("/")))


def parse_requested_line(ref):
    if not isinstance(ref, str):
        return 0
    trimmed = ref.strip(" \t\r\n")
    if not trimmed:
        return 0
    m = re.search(r"#L([1-9][0-9]*)$", trimmed)
    if m and int(m.group(1)) <= 100_000_000:
        return int(m.group(1))
    prefix, sep, tail = trimmed.rpartition(":")
    if sep and prefix and not prefix.endswith("://") and ("/" in prefix or "." in prefix):
        if tail.isdigit() and 0 < int(tail) <= 100_000_000:
            return int(tail)
    return 0


def locate_span(blob, quote_str, ws_policy, req_line=0):
    if not quote_str or not blob:
        return None
    if ws_policy == "verbatim":
        quote = quote_str.encode("utf-8")
        qlen, qnl = len(quote), quote.count(b"\n")
        pos, first = 0, None
        while pos <= len(blob) - qlen:
            idx = blob.find(quote, pos)
            if idx < 0:
                break
            l1 = blob.count(b"\n", 0, idx) + 1
            span = dict(byte_start=idx, byte_end=idx + qlen, line_start=l1, line_end=l1 + qnl)
            if first is None:
                first = span
            if req_line > 0 and l1 <= req_line <= span["line_end"]:
                return span
            pos = idx + qlen
        return first
    try:
        blob.decode("utf-8")
        nq = normalized_ws(quote_str).encode("utf-8")
    except UnicodeError:
        return None
    if not nq:
        return None
    nb, bm, lm = bytearray(), [], []
    line, pb, pl, pend = 1, 0, 1, False
    for i, b in enumerate(blob):
        if b in (0x20, 0x09, 0x0d, 0x0a):
            if nb and not pend:
                pend, pb, pl = True, i, line
            if b == 0x0a:
                line += 1
        else:
            if pend:
                nb.append(0x20)
                bm.append(pb)
                lm.append(pl)
                pend = False
            nb.append(b)
            bm.append(i)
            lm.append(line)
    hay = bytes(nb)
    pos, first, qlen = 0, None, len(nq)
    while pos <= len(hay) - qlen:
        idx = hay.find(nq, pos)
        if idx < 0:
            break
        last = idx + qlen - 1
        span = dict(byte_start=bm[idx], byte_end=bm[last] + 1, line_start=lm[idx], line_end=lm[last])
        if first is None:
            first = span
        if req_line > 0 and span["line_start"] <= req_line <= span["line_end"]:
            return span
        pos = idx + qlen
    return first


def verify_blob(oracle, blob, errors):
    check(oracle["blob_sha256"] == sha256(blob).hexdigest(), errors, "oracle.blob_sha256 mismatch")
    quote = oracle["quote"]
    if stripped_quote_len(quote) == 0:
        errors.append("oracle.quote is empty or missing")
        return
    if stripped_quote_len(quote) < MIN_QUOTE_LEN:
        errors.append("CG-E006: expected_source_quote_too_short")
        return
    ws = oracle["whitespace_policy"]
    if ws == "normalized_ws":
        try:
            blob.decode("utf-8")
            quote.encode("utf-8")
        except UnicodeError:
            errors.append("CG-E006: oracle blob or quote is not valid UTF-8")
            return
    req_line = parse_requested_line(oracle.get("ref"))
    span = locate_span(blob, quote, ws, req_line)
    check(span is not None, errors, "oracle.quote not found under oracle.whitespace_policy")
    claimed = oracle.get("selected_span")
    if span is not None and claimed is not None:
        bs, be = int(claimed["byte_start"]), int(claimed["byte_end"])
        ls, le = int(claimed["line_start"]), int(claimed["line_end"])
        if not (0 <= bs <= be <= len(blob)):
            errors.append("oracle.selected_span out of blob bounds")
        else:
            sliced = blob[bs:be]
            if ws == "verbatim":
                ok = sliced == quote.encode("utf-8")
            else:
                try:
                    ok = normalized_ws(sliced.decode("utf-8")) == normalized_ws(quote)
                except UnicodeError:
                    ok = False
            if not ok:
                errors.append("oracle.selected_span does not match oracle.quote in blob")
            elif (req_line > 0 and span["line_start"] <= req_line <= span["line_end"]
                  and (bs, be, ls, le) != (span["byte_start"], span["byte_end"], span["line_start"], span["line_end"])):
                errors.append("oracle.selected_span does not match requested ref line")


def witness_semantic_fingerprint(witness):
    phases = witness["phases"]
    sem_phases = {}
    for name in sorted(PHASES):
        p = phases[name]
        if p is None:
            sem_phases[name] = None
        else:
            sem_phases[name] = dict(
                adapter=p["adapter"],
                attempts=[
                    {k: a[k] for k in ("error_detail", "executed_ids", "exit_code", "failed_checks",
                                       "outcome", "signaled", "skipped_ids", "timed_out")}
                    for a in p["attempts"]
                ],
                module_provenance=p["module_provenance"],
                sandbox=p["sandbox"],
            )
    proj = dict(
        errors=witness["conclusion"]["errors"],
        oracle=witness["oracle"],
        phases=sem_phases,
        policy=witness["policy"],
        rules_version=witness["rules_version"],
        sandbox=witness["conclusion"]["sandbox"],
        schema=witness["schema"],
        subject=witness["subject"],
    )
    return sha256(canonical_json(proj).encode("utf-8")).hexdigest()


def retains_multiset(required, actual):
    if not required:
        return True
    have = Counter(actual)
    for item, count in Counter(required).items():
        if have[item] < count:
            return False
    return True


def fc_bag(checks):
    return Counter((c["test_id"], c["kind"], c["signature"]) for c in checks)


def is_symbol_err(text):
    return bool(text) and any(m in text for m in SYMBOL_ERR_MARKERS)


def attempt_valid(a, structured):
    out = a["outcome"]
    if a["timed_out"] != (out == "TIMEOUT"):
        return False
    if a["signaled"] and not a["timed_out"] and out != "ERROR":
        return False
    if out == "PASS" and (a["exit_code"] != 0 or a["failed_checks"]):
        return False
    if out in ("ASSERT_FAIL", "EXCEPTION_FAIL") and a["exit_code"] == 0:
        return False
    if not structured or out not in ("PASS", "ASSERT_FAIL", "EXCEPTION_FAIL"):
        return True
    exec_ids = a["executed_ids"]
    if not exec_ids or any(stripped_quote_len(i) == 0 for i in exec_ids):
        return False
    if out == "PASS":
        return True
    fcs = a["failed_checks"]
    if not fcs or not retains_multiset([c["test_id"] for c in fcs], exec_ids):
        return False
    if out == "ASSERT_FAIL":
        return all(c["kind"] == "assertion" for c in fcs)
    return all(c["kind"] in ("assertion", "exception") for c in fcs) and any(c["kind"] == "exception" for c in fcs)


def eval_phase(p, repeats):
    if p is None:
        return dict(present=False, valid=False, consistent=False, outcome="", adapter="",
                    executed_ids=[], failed_checks=[], has_symbol_error=False)
    atts = p["attempts"]
    if not atts:
        return dict(present=True, valid=False, consistent=False, outcome="ERROR", adapter=p["adapter"],
                    executed_ids=[], failed_checks=[], has_symbol_error=False)
    st = p["adapter"] in STRUCTURED_ADAPTERS
    saw_to, sym, valid = False, False, True
    for i, a in enumerate(atts):
        valid = valid and attempt_valid(a, st) and (not a["timed_out"] or (i == len(atts) - 1 and len(atts) <= repeats))
        saw_to = saw_to or a["timed_out"]
        sym = sym or is_symbol_err(a["error_detail"]) or any(is_symbol_err(c["signature"]) for c in a["failed_checks"])
    f = atts[0]
    if saw_to:
        return dict(present=True, valid=valid, consistent=False, outcome="TIMEOUT", adapter=p["adapter"],
                    executed_ids=f["executed_ids"], failed_checks=f["failed_checks"], has_symbol_error=sym)
    valid = valid and len(atts) == repeats
    ok = valid
    for a in atts[1:]:
        if not ok:
            break
        ok = (a["outcome"] == f["outcome"]
              and (not st or f["outcome"] not in ("PASS", "ASSERT_FAIL", "EXCEPTION_FAIL")
                   or (Counter(f["executed_ids"]) == Counter(a["executed_ids"])
                       and (f["outcome"] == "PASS" or fc_bag(f["failed_checks"]) == fc_bag(a["failed_checks"]))))
              and (st or f["outcome"] not in ("PASS", "ASSERT_FAIL") or a["exit_code"] == f["exit_code"]))
    outcome = "FLAKY" if (not ok and len(atts) > 1 and valid) else f["outcome"]
    return dict(present=True, valid=valid, consistent=ok, outcome=outcome, adapter=p["adapter"],
                executed_ids=f["executed_ids"], failed_checks=f["failed_checks"], has_symbol_error=sym)


def eval_positive_control(p, ctrl):
    if not ctrl:
        return "not_provided"
    if p is None:
        return "not_provided"
    if not p["attempts"] or p["adapter"] not in STRUCTURED_ADAPTERS:
        return "failed"
    ctrl_set = set(ctrl)
    for a in p["attempts"]:
        if not retains_multiset(ctrl, a["executed_ids"]):
            return "failed"
        if any(c["test_id"] in ctrl_set for c in a["failed_checks"]):
            return "failed"
    return "passed"


def ok_pass(ev):
    return ev["valid"] and ev["consistent"] and ev["outcome"] == "PASS"


def ok_fail(ev, pc):
    return ev["valid"] and ev["consistent"] and (
        ev["outcome"] == "ASSERT_FAIL" or (ev["outcome"] == "EXCEPTION_FAIL" and pc == "passed")
    )


def valid_pq(pq):
    if pq is None or stripped_quote_len(pq["question"]) == 0 or len(pq["options"]) < 2:
        return False
    seen = set()
    for opt in pq["options"]:
        if stripped_quote_len(opt["label"]) == 0 or stripped_quote_len(opt["acceptance_criterion"]) == 0:
            return False
        if opt["label"] in seen:
            return False
        seen.add(opt["label"])
    return True


def combined_fail_ok(comb_pw, suite, cand, repeats, ctrl):
    comb = eval_phase(comb_pw, repeats)
    if not ok_fail(comb, eval_positive_control(comb_pw, ctrl)) or not retains_multiset(suite["executed_ids"], comb["executed_ids"]):
        return False
    if comb["adapter"] not in STRUCTURED_ADAPTERS:
        return True
    if not retains_multiset(cand["executed_ids"], comb["executed_ids"]):
        return False
    suite_set, cand_set = set(suite["executed_ids"]), set(cand["executed_ids"])
    cand_new = any(i not in suite_set for i in cand["executed_ids"])
    return all(c["test_id"] in cand_set and (not cand_new or c["test_id"] not in suite_set)
               for c in comb["failed_checks"])


def eval_base(head, base_pw, ef, ctrl, repeats):
    if base_pw is None:
        return "not_run", "unknown"
    base = eval_phase(base_pw, repeats)
    both = head["adapter"] in STRUCTURED_ADAPTERS and base["adapter"] in STRUCTURED_ADAPTERS
    if ok_pass(base):
        if both and Counter(base["executed_ids"]) != Counter(head["executed_ids"]):
            return "inventory_diverged", "unknown"
        return "pass_on_base", "introduced_candidate"
    if ok_fail(base, eval_positive_control(base_pw, ctrl)):
        if not both:
            return "different_check_or_signature", "unknown"
        if Counter(base["executed_ids"]) != Counter(head["executed_ids"]):
            return "inventory_diverged", "unknown"
        same_ids = Counter(c["test_id"] for c in base["failed_checks"]) == Counter(c["test_id"] for c in head["failed_checks"])
        same_prop = (
            bool(base["failed_checks"])
            and fc_bag(base["failed_checks"]) == fc_bag(head["failed_checks"])
            and (not ef or any(ef in c["signature"] for c in base["failed_checks"]))
        )
        return ("same_check_and_signature", "preexisting_candidate") if (same_ids and same_prop) else ("different_check_or_signature", "unknown")
    return ("symbol_absent_on_base" if base["has_symbol_error"] else "base_runtime_error"), "unknown"


def derive_witness_v2(w, errors):
    subj, eff, claim, phases, conc = w["subject"], w["policy"]["effective"], w["oracle"], w["phases"], w["conclusion"]
    repeats = int(eff["repeats"])
    strict = eff["strict_witness"]
    ef = eff["expect_failure"] or ""
    ctrl = subj["candidate"]["control_test_ids"]
    has_variant = subj["variant"]["present"]
    has_candidate = bool(subj["candidate"]["cmd"])
    req_comb = eff["require_combined"] or bool(subj["combined_cmd"])

    if not has_variant and any(phases[p] is not None for p in ("suite_on_variant", "candidate_on_variant", "combined_on_variant")):
        errors.append("variant phases require subject.variant.present")
    if not has_candidate and any(phases[p] is not None for p in ("candidate_on_head", "candidate_on_variant", "combined_on_head", "combined_on_variant", "candidate_on_base")):
        errors.append("candidate phases require non-empty subject.candidate.cmd")

    def out(rep, sem, hr, vr, br, attr, pc, st, rc):
        return dict(replay_status=rep, semantic_status=sem, head_result=hr, variant_result=vr,
                    base_relation=br, attribution=attr, positive_control=pc, completion_state=st, reason_code=rc)

    def inc(hr, vr, pc, st, rc):
        return out("inconclusive", "inconclusive", hr, vr, "not_run", "unknown", pc, st, rc)

    def inv(hr, vr, pc, rc):
        return out("inconclusive", "invalid_oracle", hr, vr, "not_run", "not_applicable", pc, "safely_aborted", rc)

    if conc["errors"]:
        rc = conc["reason_code"]
        if rc in PREFLIGHT_ORACLE_REASONS:
            if any(phases[p] is not None for p in PHASES):
                errors.append("preflight oracle abort cannot include phase observations")
            return inv("not_run", "not_applicable", "not_provided", rc)
        if rc in PREFLIGHT_ABORT_REASONS:
            return inc("not_run", "not_applicable", "not_provided", "safely_aborted", rc)
        if rc != "replay_failed":
            errors.append("unrecognized operational failure reason_code")
        return inc("not_run", "not_applicable", "not_provided", "failed", "replay_failed")

    if any(not e["in_expected_tree"] for p in PHASES if phases[p] is not None for e in phases[p]["module_provenance"]):
        return inc("inconclusive", "not_applicable", "not_provided", "safely_aborted", "module_escaped_expected_tree")
    if not conc["sandbox"]["cleanup_verified"]:
        return inc("inconclusive", "not_applicable", "not_provided", "failed", "sandbox_cleanup_failed")
    if claim["quote_verified"] is False:
        return inv("not_run", "not_applicable", "not_provided", "quote_not_verified")
    if claim["quote"] is not None and stripped_quote_len(claim["quote"]) < MIN_QUOTE_LEN:
        return inv("not_run", "not_applicable", "not_provided", "expected_source_quote_too_short")

    has_pq = valid_pq(claim["policy_question"])
    if claim["source_relation"] in ("changed_span", "absent"):
        if has_pq:
            return out("inconclusive", "unresolved_policy", "not_run", "not_applicable", "not_run", "not_applicable", "not_provided", "completed", "source_modified_by_head")
        if claim["kind"] == "owner_question":
            return inv("not_run", "not_applicable", "not_provided", "insufficient_policy_options")
        cp = eval_phase(phases["candidate_on_head"], repeats)
        if strict and cp["present"] and cp["outcome"] in ("ASSERT_FAIL", "EXCEPTION_FAIL"):
            return inv("inconclusive", "not_applicable", "not_provided", "source_modified_by_head")
        return out("inconclusive", "behavioral_divergence", "not_run", "not_applicable", "not_run", "contract_change", "not_provided", "completed", "source_modified_by_head")

    suite = eval_phase(phases["suite_on_head"], repeats)
    if not suite["present"]:
        return inc("not_run", "not_applicable", "not_provided", "partial", "suite_on_head_missing")
    if not suite["valid"]:
        return inc("inconclusive", "not_applicable", "not_provided", "partial", "invalid_phase_evidence")
    if suite["consistent"] and suite["outcome"] == "ASSERT_FAIL":
        return inc("inconclusive", "not_applicable", "not_provided", "safely_aborted", "baseline_already_red")
    if not ok_pass(suite):
        return inc("inconclusive", "not_applicable", "not_provided", "partial", "suite_on_head_inconclusive")

    if claim["kind"] == "owner_question":
        if has_pq:
            return out("baseline_stable", "unresolved_policy", "pass", "not_applicable", "not_run", "not_applicable", "not_provided", "completed", "owner_question")
        return inv("pass", "not_applicable", "not_provided", "insufficient_policy_options")

    if not has_candidate:
        if has_variant:
            sv = eval_phase(phases["suite_on_variant"], repeats)
            if not sv["present"]:
                return inc("pass", "inconclusive", "not_provided", "partial", "suite_on_variant_missing")
            if not sv["valid"]:
                return inc("pass", "inconclusive", "not_provided", "partial", "invalid_phase_evidence")
            if sv["consistent"] and sv["outcome"] in ("ASSERT_FAIL", "EXCEPTION_FAIL"):
                return out("baseline_stable", "variant_already_caught", "pass", "already_caught", "not_run", "not_applicable", "not_provided", "completed", "variant_already_caught")
            if not ok_pass(sv):
                return inc("pass", "inconclusive", "not_provided", "partial", "suite_on_variant_inconclusive")
        return inc("pass", "not_applicable", "not_provided", "safely_aborted", "candidate_missing")

    # Inverted order: candidate_on_head before suite_on_variant
    cand = eval_phase(phases["candidate_on_head"], repeats)
    if not cand["present"]:
        return inc("not_run", "not_applicable", "not_provided", "partial", "candidate_on_head_missing")
    pc = eval_positive_control(phases["candidate_on_head"], ctrl)
    if not cand["valid"]:
        return inc("inconclusive", "not_applicable", pc, "partial", "invalid_phase_evidence")
    if pc == "failed":
        return inc("inconclusive", "not_applicable", pc, "partial", "positive_control_failed")
    if cand["consistent"] and cand["outcome"] == "EXCEPTION_FAIL" and pc != "passed":
        return inc("inconclusive", "not_applicable", pc, "partial", "exception_requires_positive_control")

    if ok_fail(cand, pc):
        if ef and cand["adapter"] in STRUCTURED_ADAPTERS and not any(ef in c["signature"] for c in cand["failed_checks"]):
            return inc("inconclusive", "not_applicable", pc, "partial", "candidate_on_head_inconclusive")
        if strict and cand["adapter"] not in STRUCTURED_ADAPTERS:
            return inc("inconclusive", "not_applicable", pc, "safely_aborted", "defect_witness_requires_structured_adapter")
        if claim["kind"] not in INDEPENDENT_SOURCES:
            return inv("defect_observed", "not_applicable", pc, "defect_witness_forbidden_for_source_kind")
        if stripped_quote_len(claim["ref"]) == 0 or stripped_quote_len(claim["quote"]) < MIN_QUOTE_LEN:
            return inv("defect_observed", "not_applicable", pc, "defect_witness_requires_source_ref_and_quote")
        if strict and (claim["quote_verified"] is not True or not DIGEST(claim["blob_sha256"])
                       or not GIT_DIGEST(claim["blob_rev"]) or not normalized_blob_path(claim["blob_path"])
                       or claim["source_relation"] not in ("unchanged_blob", "unchanged_span")):
            return inv("defect_observed", "not_applicable", pc, "defect_witness_requires_verified_blob_quote")
        if phases["combined_on_head"] is not None and not combined_fail_ok(phases["combined_on_head"], suite, cand, repeats, ctrl):
            return inc("inconclusive", "not_applicable", pc, "partial", "combined_suite_interference")
        br, attr = eval_base(cand, phases["candidate_on_base"], ef, ctrl, repeats)
        return out("candidate_assert_fails", "defect_witness", "defect_observed", "not_applicable", br, attr, pc, "completed", "candidate_rejected_head")

    if not ok_pass(cand):
        return inc("inconclusive", "not_applicable", pc, "partial", "candidate_on_head_inconclusive")

    # Passes HEAD -> check combined_on_head -> suite_on_variant -> candidate_on_variant
    if phases["combined_on_head"] is not None:
        comb = eval_phase(phases["combined_on_head"], repeats)
        if (not ok_pass(comb) or not retains_multiset(suite["executed_ids"], comb["executed_ids"])
                or (comb["adapter"] in STRUCTURED_ADAPTERS and not retains_multiset(cand["executed_ids"], comb["executed_ids"]))):
            return inc("inconclusive", "not_applicable", pc, "partial", "combined_suite_interference")
    elif req_comb:
        return inc("pass", "not_applicable", pc, "partial", "combined_on_head_missing")

    if not has_variant:
        return out("candidate_passes", "candidate_non_discriminating", "pass", "not_applicable", "not_run", "not_applicable", pc, "completed", "obligation_holds_on_head")

    sv = eval_phase(phases["suite_on_variant"], repeats)
    if not sv["present"]:
        return inc("pass", "inconclusive", pc, "partial", "suite_on_variant_missing")
    if not sv["valid"]:
        return inc("pass", "inconclusive", pc, "partial", "invalid_phase_evidence")
    if sv["consistent"] and sv["outcome"] in ("ASSERT_FAIL", "EXCEPTION_FAIL"):
        return out("baseline_stable", "variant_already_caught", "pass", "already_caught", "not_run", "not_applicable", pc, "completed", "variant_already_caught")
    if not ok_pass(sv):
        return inc("pass", "inconclusive", pc, "partial", "suite_on_variant_inconclusive")
    if strict and (suite["adapter"] in STRUCTURED_ADAPTERS or sv["adapter"] in STRUCTURED_ADAPTERS) and (
            suite["adapter"] != sv["adapter"] or Counter(suite["executed_ids"]) != Counter(sv["executed_ids"])):
        return inc("pass", "inconclusive", pc, "partial", "suite_on_variant_inventory_mismatch")

    cv = eval_phase(phases["candidate_on_variant"], repeats)
    if not cv["present"]:
        return out("variant_survives", "inconclusive", "pass", "inconclusive", "not_run", "unknown", pc, "partial", "candidate_on_variant_missing")
    cpc = eval_positive_control(phases["candidate_on_variant"], ctrl)
    if not cv["valid"]:
        return inc("pass", "inconclusive", cpc, "partial", "invalid_phase_evidence")
    if cpc == "failed":
        return inc("pass", "inconclusive", cpc, "partial", "positive_control_failed")
    if ok_pass(cv):
        return out("candidate_passes", "candidate_non_discriminating", "pass", "non_discriminating", "not_run", "not_applicable", cpc, "completed", "candidate_passed_variant")
    if cv["consistent"] and cv["outcome"] == "EXCEPTION_FAIL" and cpc != "passed":
        return inc("pass", "inconclusive", cpc, "partial", "exception_requires_positive_control")
    if not ok_fail(cv, cpc) or (ef and cv["adapter"] in STRUCTURED_ADAPTERS and not any(ef in c["signature"] for c in cv["failed_checks"])):
        return inc("pass", "inconclusive", cpc, "partial", "candidate_on_variant_inconclusive")

    if phases["combined_on_variant"] is not None:
        if not combined_fail_ok(phases["combined_on_variant"], suite, cand, repeats, ctrl):
            return inc("pass", "inconclusive", cpc, "partial", "combined_variant_mismatch")
    elif req_comb:
        return inc("pass", "inconclusive", cpc, "partial", "combined_on_variant_missing")

    if strict:
        if claim["quote"] is not None and claim["quote_verified"] is not True:
            return inv("pass", "inconclusive", cpc, "gap_witness_requires_verified_blob_quote")
        if (cand["adapter"] in STRUCTURED_ADAPTERS or cv["adapter"] in STRUCTURED_ADAPTERS) and (
                cand["adapter"] != cv["adapter"] or Counter(cand["executed_ids"]) != Counter(cv["executed_ids"])):
            return inc("pass", "inconclusive", cpc, "partial", "candidate_on_variant_inventory_mismatch")
    return out("candidate_assert_fails", "gap_witness", "pass", "discriminated", "not_run", "not_applicable", cpc, "completed", "candidate_rejected_variant")


def verify_attachments_in_dir(witness, bundle_dir, errors, review=None):
    root = bundle_dir.resolve()
    oracle = witness["oracle"]
    subj = witness["subject"]
    for i, att in enumerate(witness["attachments"]):
        rel = att["rel_path"]
        if not normalized_blob_path(rel):
            continue
        target = root / rel
        if target.is_symlink() or any((root / p).is_symlink() for p in Path(rel).parents if str(p) != "."):
            errors.append(f"attachments[{i}]: symlink traversal forbidden")
            continue
        try:
            resolved = target.resolve()
            resolved.relative_to(root)
            st = target.lstat()
        except (OSError, ValueError):
            errors.append(f"attachments[{i}]: missing attachment {rel}")
            continue
        if not stat.S_ISREG(st.st_mode):
            errors.append(f"attachments[{i}]: attachment {rel} is not a regular file")
            continue
        data = target.read_bytes()
        if len(data) != int(att["bytes"]):
            errors.append(f"attachments[{i}]: byte length mismatch for {rel}")
        actual_sha = sha256(data).hexdigest()
        if actual_sha != att["sha256"]:
            errors.append(f"attachments[{i}]: sha256 mismatch for {rel}")
            continue
        role = att["role"]
        if role == "oracle_blob":
            verify_blob(oracle, data, errors)
            if review is not None:
                review["oracle_blob"] = data
        elif role == "candidate_patch":
            check(subj["candidate"]["patch_sha256"] == actual_sha, errors, "attachments: candidate_patch sha256 mismatch with subject")
            if review is not None:
                review["candidate_patch"] = data
        elif role == "variant_patch":
            check(subj["variant"]["patch_sha256"] == actual_sha, errors, "attachments: variant_patch sha256 mismatch with subject")
            if review is not None:
                review["variant_patch"] = data


def inventory_diff(expected, actual):
    exp_c, act_c = Counter(expected), Counter(actual)
    return sorted((exp_c - act_c).elements()), sorted((act_c - exp_c).elements())


def witness_inventory_diff(witness, derived):
    phases = witness["phases"]
    repeats = int(witness["policy"]["effective"]["repeats"])
    rc = derived["reason_code"]
    br = derived["base_relation"]
    if rc == "suite_on_variant_inventory_mismatch":
        exp, act = eval_phase(phases["suite_on_head"], repeats), eval_phase(phases["suite_on_variant"], repeats)
        return inventory_diff(exp["executed_ids"], act["executed_ids"])
    if rc == "candidate_on_variant_inventory_mismatch":
        exp, act = eval_phase(phases["candidate_on_head"], repeats), eval_phase(phases["candidate_on_variant"], repeats)
        return inventory_diff(exp["executed_ids"], act["executed_ids"])
    if br == "inventory_diverged":
        exp, act = eval_phase(phases["candidate_on_head"], repeats), eval_phase(phases["candidate_on_base"], repeats)
        return inventory_diff(exp["executed_ids"], act["executed_ids"])
    return None


def verify_witness_v2(witness, errors, *, blob=None, bundle_dir=None, review=None):
    pol = witness["policy"]
    eff_sha = sha256(canonical_json(pol["effective"]).encode("utf-8")).hexdigest()
    check(pol["policy_sha256"] == eff_sha, errors, "policy.policy_sha256 mismatch with canonical policy.effective")
    check(witness["semantic_fingerprint"] == witness_semantic_fingerprint(witness), errors, "semantic_fingerprint mismatch")
    span = witness["oracle"]["selected_span"]
    if span is not None and (span["byte_start"] > span["byte_end"] or span["line_start"] > span["line_end"]):
        errors.append("oracle.selected_span has inverted bounds")
    seen = set()
    for i, att in enumerate(witness["attachments"]):
        rel = att["rel_path"]
        if not normalized_blob_path(rel):
            errors.append(f"attachments[{i}].rel_path: must be a normalized relative path")
        elif rel in seen:
            errors.append(f"attachments[{i}].rel_path: duplicate attachment path")
        else:
            seen.add(rel)
    if blob is not None:
        verify_blob(witness["oracle"], blob, errors)
        if review is not None:
            review["oracle_blob"] = blob
    if bundle_dir is not None:
        verify_attachments_in_dir(witness, bundle_dir, errors, review=review)
    derived = derive_witness_v2(witness, errors)
    conc = witness["conclusion"]
    for field, expected in derived.items():
        compare_claim(conc, field, expected, errors)
    inv = witness_inventory_diff(witness, derived)
    if inv is not None:
        derived = {**derived, "missing_ids": inv[0], "added_ids": inv[1]}
    return derived


RECORD_KINDS = {
    "witness_replay": (V1_WITNESS, verify_v1_witness),
    "stryker_triage": (TRIAGE, verify_triage),
    "budget_plan": (BUDGET, verify_budget),
}


def result(errors, derived=None):
    return dict(ok=not errors, errors=sorted(errors), re_derived=derived or {})


def _is_subsequence(sub, orig):
    i = 0
    for item in orig:
        if i < len(sub) and item == sub[i]:
            i += 1
    return i == len(sub)


def verify_shrink_v1(value, errors):
    root_keys = ("action_authority", "attempts", "budget_exhausted", "certificate", "domain",
                 "input_satisfies_predicate", "max_attempts", "minimized_lines", "original_lines",
                 "owner_decision", "schema")
    cert_keys = ("domain_size", "global_minimum_claimed", "one_minimal_verified", "status",
                 "verified_domain", "verified_removals_rejected")
    shape_ok = True
    for req in root_keys:
        if req not in value:
            errors.append(f"$.{req}: required property missing")
            shape_ok = False
    for key in value:
        if key not in root_keys:
            errors.append(f"$.{key}: unexpected property")
            shape_ok = False
    if not shape_ok:
        return {}
    if value["owner_decision"] is not None:
        errors.append("$.owner_decision: expected NoneType")
        shape_ok = False
    if value["action_authority"] != "none":
        errors.append('$.action_authority: expected "none"')
        shape_ok = False
    domain = value["domain"]
    if domain != "lines":
        errors.append('$.domain: expected "lines"')
        shape_ok = False
    max_att = value["max_attempts"]
    if not integer(max_att) or int(max_att) < 1:
        errors.append("$.max_attempts: expected positive integer")
        shape_ok = False
    attempts = value["attempts"]
    if not integer(attempts) or int(attempts) < 1:
        errors.append("$.attempts: expected positive integer")
        shape_ok = False
    if type(value["budget_exhausted"]) is not bool:
        errors.append("$.budget_exhausted: expected bool")
        shape_ok = False
    if type(value["input_satisfies_predicate"]) is not bool:
        errors.append("$.input_satisfies_predicate: expected bool")
        shape_ok = False
    orig = value["original_lines"]
    if type(orig) is not list or not all(type(x) is str for x in orig):
        errors.append("$.original_lines: expected array of strings")
        shape_ok = False
    mini = value["minimized_lines"]
    if type(mini) is not list or not all(type(x) is str for x in mini):
        errors.append("$.minimized_lines: expected array of strings")
        shape_ok = False
    cert = value["certificate"]
    if type(cert) is not dict:
        errors.append("$.certificate: expected object")
        return {}
    cert_ok = True
    for req in cert_keys:
        if req not in cert:
            errors.append(f"$.certificate.{req}: required property missing")
            cert_ok = False
    for key in cert:
        if key not in cert_keys:
            errors.append(f"$.certificate.{key}: unexpected property")
            cert_ok = False
    if not cert_ok:
        return {}
    if cert["global_minimum_claimed"] is not False:
        errors.append("certificate.global_minimum_claimed must be false")
    if type(cert["one_minimal_verified"]) is not bool:
        errors.append("$.certificate.one_minimal_verified: expected bool")
        shape_ok = False
    dom_size = cert["domain_size"]
    if not integer(dom_size) or int(dom_size) < 0:
        errors.append("$.certificate.domain_size: expected nonnegative integer")
        shape_ok = False
    rej = cert["verified_removals_rejected"]
    if not integer(rej) or int(rej) < 0:
        errors.append("$.certificate.verified_removals_rejected: expected nonnegative integer")
        shape_ok = False
    cert_status = cert["status"]
    if cert_status not in ("one_minimal_verified", "budget_exhausted", "input_did_not_satisfy_predicate"):
        errors.append("$.certificate.status: invalid status")
        shape_ok = False
    if not shape_ok:
        return {}
    max_att, attempts, dom_size, rej = int(max_att), int(attempts), int(dom_size), int(rej)
    if cert["verified_domain"] != domain:
        errors.append("certificate.verified_domain mismatch")
    if attempts > max_att:
        errors.append("attempts exceeds max_attempts")
    if not _is_subsequence(mini, orig):
        errors.append("minimized_lines is not an order-preserving subsequence of original_lines")
    if dom_size != len(mini):
        errors.append("certificate.domain_size mismatch")
    if rej > len(mini):
        errors.append("certificate.verified_removals_rejected exceeds domain_size")
    budget_exhausted = value["budget_exhausted"]
    satisfied = value["input_satisfies_predicate"]
    exp_status, exp_one_min = "one_minimal_verified", True
    if not satisfied:
        exp_status, exp_one_min = "input_did_not_satisfy_predicate", False
        if budget_exhausted:
            errors.append("budget_exhausted must be false when input_satisfies_predicate is false")
        if attempts != 1:
            errors.append("attempts must be 1 when input_satisfies_predicate is false")
        if mini != orig:
            errors.append("minimized_lines must equal original_lines when input_satisfies_predicate is false")
        if rej != 0:
            errors.append("certificate.verified_removals_rejected must be 0 when input_satisfies_predicate is false")
    elif budget_exhausted:
        exp_status, exp_one_min = "budget_exhausted", False
        if attempts != max_att:
            errors.append("attempts must equal max_attempts when budget_exhausted is true")
    else:
        if rej != len(mini):
            errors.append("certificate.verified_removals_rejected must equal domain_size for one_minimal_verified")
    if cert_status != exp_status:
        errors.append(f"certificate.status mismatch: expected {exp_status}, got {cert_status}")
    if cert["one_minimal_verified"] != exp_one_min:
        errors.append("certificate.one_minimal_verified mismatch")
    return {
        "certificate_status": exp_status,
        "global_minimum_claimed": "false",
        "one_minimal_verified": "true" if exp_one_min else "false",
    }


def _check_closed_keys(obj, path, allowed, errors):
    ok = True
    for req in allowed:
        if req not in obj:
            errors.append(f"{path}.{req}: required property missing")
            ok = False
    for key in obj:
        if key not in allowed:
            errors.append(f"{path}.{key}: unexpected property")
            ok = False
    return ok


def _is_safe_stub_filename(name):
    if type(name) is not str or not name or name in (".", "..") or ".." in name:
        return False
    return not any(c in ("/", "\\", "\x00") or ord(c) < 0x20 for c in name)


def verify_handoff_v1(value, errors):
    if type(value) is not dict:
        errors.append("$: expected object")
        return {}
    root_keys = (
        "action_authority", "adapter", "approval_omitted", "artifacts", "contract_id",
        "draft_only", "drift_schema", "oracle", "owner_accepted_flag", "owner_decision",
        "profile", "receipt_digest", "schema", "source_schema", "source_semantic_status",
    )
    if not _check_closed_keys(value, "$", root_keys, errors):
        return {}
    shape_ok = True
    if value["owner_decision"] is not None:
        errors.append("$.owner_decision: expected NoneType")
        shape_ok = False
    if value["action_authority"] != "none":
        errors.append('$.action_authority: expected "none"')
        shape_ok = False
    if value["draft_only"] is not True:
        errors.append("draft_only must be true")
        shape_ok = False
    if value["approval_omitted"] is not True:
        errors.append("approval_omitted must be true")
        shape_ok = False
    if value["owner_accepted_flag"] is not True:
        errors.append("owner_accepted_flag must be true")
        shape_ok = False
    if value["drift_schema"] != "0.3":
        errors.append('$.drift_schema: expected "0.3"')
        shape_ok = False
    contract_id = value["contract_id"]
    if type(contract_id) is not str or not CONTRACT_ID_RE.fullmatch(contract_id):
        errors.append("$.contract_id: invalid contract_id")
        shape_ok = False
    profile = value["profile"]
    if type(profile) is not str or not PROFILE_RE.fullmatch(profile):
        errors.append("$.profile: invalid profile")
        shape_ok = False
    rd = value["receipt_digest"]
    if type(rd) is not str or not HEX.fullmatch(rd):
        errors.append("$.receipt_digest: expected 64-char hex sha256")
        shape_ok = False
    src_schema = value["source_schema"]
    if src_schema not in (WITNESS_V2, RECORD):
        errors.append("$.source_schema: invalid source_schema")
        shape_ok = False
    sem = value["source_semantic_status"]
    if sem not in ("defect_witness", "gap_witness"):
        errors.append("$.source_semantic_status: must be defect_witness or gap_witness")
        shape_ok = False
    if value["adapter"] not in ADAPTERS:
        errors.append("$.adapter: invalid adapter")
        shape_ok = False
    oracle = value["oracle"]
    if type(oracle) is not dict:
        errors.append("$.oracle: expected object")
        return {}
    if not _check_closed_keys(oracle, "$.oracle", ("kind", "ref"), errors):
        return {}
    okind = oracle["kind"]
    if type(okind) is not str or okind not in SOURCES.split() or okind == "owner_question":
        errors.append("$.oracle.kind: invalid or disallowed oracle kind")
        shape_ok = False
    if type(oracle["ref"]) is not str or not oracle["ref"]:
        errors.append("$.oracle.ref: expected non-empty string")
        shape_ok = False
    arts = value["artifacts"]
    if type(arts) is not dict:
        errors.append("$.artifacts: expected object")
        return {}
    if not _check_closed_keys(arts, "$.artifacts", ("contract", "test_stub"), errors):
        return {}
    contract = arts["contract"]
    if type(contract) is not dict:
        errors.append("$.artifacts.contract: expected object")
        return {}
    if not _check_closed_keys(contract, "$.artifacts.contract", ("bytes", "rel_path", "sha256"), errors):
        return {}
    c_bytes = contract["bytes"]
    if not integer(c_bytes) or int(c_bytes) < 1:
        errors.append("$.artifacts.contract.bytes: expected positive integer")
        shape_ok = False
    c_rel = contract["rel_path"]
    c_sha = contract["sha256"]
    if type(c_sha) is not str or not HEX.fullmatch(c_sha):
        errors.append("$.artifacts.contract.sha256: expected 64-char hex sha256")
        shape_ok = False
    stub = arts["test_stub"]
    if type(stub) is not dict:
        errors.append("$.artifacts.test_stub: expected object")
        return {}
    if not _check_closed_keys(stub, "$.artifacts.test_stub", ("bytes", "language", "rel_path", "sha256"), errors):
        return {}
    s_bytes = stub["bytes"]
    if not integer(s_bytes) or int(s_bytes) < 1:
        errors.append("$.artifacts.test_stub.bytes: expected positive integer")
        shape_ok = False
    s_lang = stub["language"]
    if type(s_lang) is not str or s_lang not in STUB_LANGUAGES:
        errors.append("$.artifacts.test_stub.language: invalid stub language")
        shape_ok = False
    if not _is_safe_stub_filename(stub["rel_path"]):
        errors.append("$.artifacts.test_stub.rel_path: invalid relative filename")
        shape_ok = False
    s_sha = stub["sha256"]
    if type(s_sha) is not str or not HEX.fullmatch(s_sha):
        errors.append("$.artifacts.test_stub.sha256: expected 64-char hex sha256")
        shape_ok = False
    if not shape_ok:
        return {}
    if c_rel != f"{contract_id}.toml":
        errors.append("artifacts.contract.rel_path mismatch")
    return {
        "approval_omitted": "true",
        "contract_id": contract_id,
        "draft_only": "true",
        "drift_schema": "0.3",
        "source_semantic_status": sem,
        "stub_language": s_lang,
    }


def _closed_object(parent, key, path, allowed, errors):
    value = parent.get(key)
    if type(value) is not dict:
        errors.append(f"{path}.{key}: expected object")
        return {}
    return value if _check_closed_keys(value, f"{path}.{key}", allowed, errors) else {}


def _string_list(parent, key, path, errors):
    value = parent.get(key)
    if type(value) is list and all(type(item) is str for item in value):
        return value
    errors.append(f"{path}.{key}: expected array of strings")
    return []


def _authority(value, path, errors):
    if value.get("owner_decision") is not None:
        errors.append(f"{path}.owner_decision: expected NoneType")
    if value.get("action_authority") != "none":
        errors.append(f'{path}.action_authority: expected "none"')


def _items(value):
    return value if type(value) is list else []


def _check_phase(phases, key, path, errors):
    if phases.get(key) is None:
        return None
    phase = _closed_object(phases, key, path, ("outcome", "attempts", "executed", "detail", "failed"), errors)
    if not phase:
        return None
    outcome = phase["outcome"]
    if type(outcome) is not str or outcome not in CHECK_OUTCOMES:
        errors.append(f"{path}.{key}.outcome: invalid outcome")
    failed = []
    for i, item in enumerate(_items(phase["failed"])):
        row = item if type(item) is dict else {}
        _check_closed_keys(row, f"{path}.{key}.failed[{i}]", ("test_id", "kind", "signature"), errors)
        test_id = row.get("test_id") if type(row.get("test_id")) is str else ""
        if test_id not in failed:
            failed.append(test_id)
    return outcome, failed


def derive_check(tests_changed, on_head, head_suite, on_base):
    """Return (verdict, failing IDs, false-green candidate) from observed BASE-test phases."""
    fails = ("ASSERT_FAIL", "EXCEPTION_FAIL")
    if on_head is None:
        return "inconclusive", [], False
    if on_head[0] == "PASS":
        return "base_tests_pass", [], False
    if on_base is None:
        return "inconclusive", [], False
    if on_head[0] == "ERROR" and on_base[0] == "PASS":
        return "base_tests_incompatible", [], False
    if on_head[0] not in fails or on_base[0] not in ("PASS", *fails):
        return "inconclusive", [], False
    failing = [test_id for test_id in on_head[1] if test_id not in on_base[1]]
    if on_base[0] != "PASS" and not failing:
        return "preexisting_failure", [], False
    green = head_suite is not None and head_suite[0] == "PASS"
    return "base_tests_fail", failing, tests_changed and green


def _verify_check_run(run, path, errors):
    rejected = ("inconclusive", [], False)
    if type(run) is not dict:
        errors.append(f"{path}: expected object")
        return rejected
    if not _check_closed_keys(run, path, (
            "runner", "adapter", "argv", "source", "sandbox", "base_tests", "phases", "verdict",
            "failing_test_ids", "false_green_candidate", "errors"), errors):
        return rejected
    base_tests = _closed_object(run, "base_tests", path, ("restored", "dropped"), errors)
    phases = _closed_object(run, "phases", path,
                            ("base_tests_on_head", "head_tests_on_head", "base_tests_on_base"), errors)
    isolation = _closed_object(run, "sandbox", path, (
        "profile", "backend", "network_denied", "cleanup_verified", "reason"), errors)
    if not (base_tests and phases and isolation):
        return rejected
    changed = bool(_string_list(base_tests, "restored", f"{path}.base_tests", errors)
                   + _string_list(base_tests, "dropped", f"{path}.base_tests", errors))
    recorded = _string_list(run, "errors", path, errors)
    observed = [_check_phase(phases, key, f"{path}.phases", errors)
                for key in ("base_tests_on_head", "head_tests_on_head", "base_tests_on_base")]
    expected = rejected if recorded or isolation["cleanup_verified"] is not True else derive_check(changed, *observed)
    if run["verdict"] != expected[0]:
        errors.append(f"{path}.verdict mismatch: expected {expected[0]}")
    if _string_list(run, "failing_test_ids", path, errors) != expected[1]:
        errors.append(f"{path}.failing_test_ids mismatch")
    if run["false_green_candidate"] is not expected[2]:
        errors.append(f"{path}.false_green_candidate mismatch")
    return expected


def _verify_check(value, path, errors):
    rejected = ("inconclusive", False)
    if type(value) is not dict:
        errors.append(f"{path}: expected object")
        return rejected
    if not _check_closed_keys(value, path, ("schema", "owner_decision", "action_authority", "subject", "runs",
                                            "verdict", "false_green_candidate"), errors):
        return rejected
    if value["schema"] != CHECK_V1:
        errors.append(f"{path}.schema: expected {CHECK_V1}")
    _authority(value, path, errors)
    subject = _closed_object(value, "subject", path,
                             ("base_rev", "base_source", "head_rev", "from_working_tree"), errors)
    base = subject.get("base_rev")
    if subject and not (type(base) is str and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base)):
        errors.append(f"{path}.subject.base_rev: expected a full commit ID")
    if not _items(value["runs"]):
        errors.append(f"{path}.runs: expected at least one run")
    derived = [_verify_check_run(run, f"{path}.runs[{i}]", errors) for i, run in enumerate(_items(value["runs"]))]
    verdict = max((row[0] for row in derived), key=CHECK_VERDICTS.index, default=CHECK_VERDICTS[0])
    green = any(row[2] for row in derived)
    if value["verdict"] != verdict:
        errors.append(f"{path}.verdict mismatch: expected {verdict}")
    if value["false_green_candidate"] is not green:
        errors.append(f"{path}.false_green_candidate mismatch")
    return verdict, green


def verify_check_v1(value, errors):
    verdict, green = _verify_check(value, "$", errors)
    return {} if errors else {"verdict": verdict, "false_green_candidate": str(green).lower()}


def verify_history_v1(value, errors):
    if not _check_closed_keys(value, "$", ("schema", "owner_decision", "action_authority", "subject", "commits",
                                           "summary"), errors):
        return {}
    _authority(value, "$", errors)
    keys = ("commits", "replayed", "skipped", "false_green_candidates", "inconclusive")
    summary = _closed_object(value, "summary", "$", keys, errors)
    counts = dict.fromkeys(keys, 0)
    for i, item in enumerate(_items(value["commits"])):
        path = f"$.commits[{i}]"
        row = item if type(item) is dict else {}
        if not _check_closed_keys(row, path, ("commit", "parent", "subject", "skipped", "check"), errors):
            continue
        counts["commits"] += 1
        if row["check"] is None:
            counts["skipped"] += 1
            if row["skipped"] not in ("no_base_tests_changed", "tests_only"):
                errors.append(f"{path}.skipped: invalid reason")
            continue
        if row["skipped"] is not None:
            errors.append(f"{path}.skipped: expected NoneType")
        counts["replayed"] += 1
        nested = row["check"].get("subject") if type(row["check"]) is dict else None
        nested = nested if type(nested) is dict else {}
        if nested.get("base_rev") != row["parent"] or nested.get("head_rev") != row["commit"]:
            errors.append(f"{path}.check.subject does not match the commit")
        verdict, green = _verify_check(row["check"], f"{path}.check", errors)
        if green:
            counts["false_green_candidates"] += 1
        elif verdict in ("inconclusive", "base_tests_incompatible"):
            counts["inconclusive"] += 1
    for key in keys:
        if type(summary.get(key)) is bool or summary.get(key) != counts[key]:
            errors.append(f"$.summary.{key} mismatch")
    return {} if errors else {"false_green_candidates": str(counts["false_green_candidates"]),
                              "replayed": str(counts["replayed"])}


def verify(value, *, blob=None, bundle_dir=None, review=None):
    schema = value.get("schema") if isinstance(value, dict) else None
    errors = []
    try:
        if schema == RECORD:
            kind = value.get("record_kind")
            if not isinstance(kind, str) or kind not in RECORD_KINDS:
                return result(["$.record_kind: unrecognized record kind"])
            shape, rules = RECORD_KINDS[kind]
            errors = shape_errors(value, shape)
            derived = rules(value, errors) if not errors else {}
        elif schema == SHRINK_V1:
            derived = verify_shrink_v1(value, errors)
        elif schema == HANDOFF_V1:
            derived = verify_handoff_v1(value, errors)
        elif schema == CHECK_V1:
            derived = verify_check_v1(value, errors)
        elif schema == HISTORY_V1:
            derived = verify_history_v1(value, errors)
        elif schema == WITNESS_V2:
            errors = shape_errors(value, WITNESS_V2_SHAPE)
            derived = verify_witness_v2(value, errors, blob=blob, bundle_dir=bundle_dir, review=review) if not errors else {}
        else:
            return result(["$.schema: expected countergreen.record/1 or countergreen.witness/2"])
    except (DecimalException, ValueError, RecursionError) as error:
        errors.append(f"cannot verify evidence: {error}")
        derived = {}
    return result(errors, derived)


def read_bytes(path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"{path}: expected a regular file")
    return path.read_bytes()


def verify_files(primary, bundle_dir, blob_path, *, review=None):
    if bundle_dir is not None:
        if primary is not None:
            raise ValueError("CG-E002: pass either a witness file or --dir, not both")
        if not bundle_dir.is_dir():
            raise ValueError(f"CG-E005: bundle directory does not exist: {bundle_dir}")
        primary = bundle_dir / "witness.json"
    if primary is None:
        raise ValueError("CG-E002: provide a witness file or --dir")
    value = decode(read_bytes(primary))
    schema = value.get("schema") if type(value) is dict else None
    if blob_path is not None and schema != WITNESS_V2:
        return result(["--blob requires a countergreen.witness/2 document"])
    if bundle_dir is not None and schema != WITNESS_V2:
        return result(["--dir requires a countergreen.witness/2 document"])
    if review is not None and schema == WITNESS_V2:
        review["witness"] = value
    blob = read_bytes(blob_path) if blob_path is not None else None
    return verify(value, blob=blob, bundle_dir=bundle_dir, review=review)


def normalize(payload):
    if not (type(payload) is dict and type(payload.get("ok")) is bool
            and type(payload.get("errors")) is list and all(type(e) is str for e in payload["errors"])
            and type(payload.get("re_derived")) is dict):
        raise ValueError("expected CLI output with ok, errors and re_derived")
    def typed(value):
        if type(value) is dict:
            return {key: typed(item) for key, item in value.items()}
        if type(value) is list:
            return [typed(item) for item in value]
        return ("number" if number(value) else type(value).__name__, value)
    return payload["ok"], sorted(payload["errors"]), typed(payload["re_derived"])


def compare_payloads(cli, checked, malformed):
    actual, expected = normalize(cli), normalize(checked)
    if malformed and actual[0] is False and len(actual[1]) == 1 and actual[2] == {}:
        (error,) = actual[1]
        if (error.startswith("CG-E003: ")
                and error.startswith("CG-E003: duplicate JSON key")
                == expected[1][0].startswith("CG-E003: duplicate JSON key")):
            return True
    return actual == expected


# --- Self-test fixtures & tests ---

def _record(kind):
    return dict(schema=RECORD, record_kind=kind, completion_state="completed", owner_decision=None,
                disposition="ephemeral", errors=[])


def _run(passed=True):
    return dict(total=1, passed=int(passed), failed=int(not passed), timed_out=0, consistent=True,
                exit_codes=[0 if passed else 1], duration_ms=[1], output_tail="")


def _v1_witness():
    return dict(_record("witness_replay"), revs=dict(base=None, head=None),
                variant=dict(present=True, patch_sha256=None, summary=None, touched_paths=[]),
                test_cmd=["suite"], candidate=dict(cmd=["candidate"], patch_sha256=None,
                                                   summary=None, touched_paths=[]),
                expected_source=dict(kind="spec", ref="catalog.md", quote="The quote.", quote_verified=True),
                repeats=1, runs=dict(zip(V1_PHASES, (_run(), _run(), _run(), _run(False)), strict=True)),
                witness_class="gap_witness", reason="", policy_question=None)


def _triage():
    counts = dict(total=1, by_status={"Timeout": 1})
    return dict(_record("stryker_triage"), report_path="report.json", report_sha256="", schema_version_detected="1.x",
                repo_rev=None, report_rev=None, usable_for_pr=True, stale=False, staleness_reasons=[],
                provenance=dict(sources_checked=1, test_files_checked=1, revision_checked=False,
                                scope_files_missing_from_report=[]),
                raw_counts=counts, filtered_counts=dict(counts, actionable=0),
                mutants=[dict(id="1", file="x", mutator="test", status="Timeout", start_line=1, end_line=1,
                              replacement=None, snippet="", stale=False, actionable=False)])


def _budget():
    return dict(_record("budget_plan"), mode="additions_only", budget=Decimal("0.3"),
                selection_method="exact", exact_limit=20, excluded=[], uncovered_risks=[],
                selected=[dict(id="a", cost=Decimal("0.1"), cost_basis="measured", covers=[]),
                          dict(id="b", cost=Decimal("0.2"), cost_basis="estimated", covers=[])],
                totals=dict(selected_count=2, total_cost=Decimal("0.3"), measured_cost=Decimal("0.1"),
                            estimated_cost=Decimal("0.2"), covered_p1=0, covered_p2=0, covered_p3=0,
                            total_p1=0, total_p2=0, total_p3=0))


def _sb():
    return dict(profile="local_trusted", backend="worktree", network_denied=False, cleanup_verified=True)


def _phase_v2(outcome="PASS", ids=("test_one",), *, adapter="pytest_junit", sig=None, kind="assertion", err_detail=""):
    fcs = []
    if outcome in ("ASSERT_FAIL", "EXCEPTION_FAIL") and adapter != "none":
        k = "exception" if outcome == "EXCEPTION_FAIL" else kind
        s = sig if sig is not None else ("KeyError: missing" if k == "exception" else "AssertionError")
        fcs = [dict(test_id=i, kind=k, signature=s) for i in ids]
    return dict(
        adapter=adapter, cached_observation=False, sandbox=_sb(),
        module_provenance=[dict(module="target", kind="resolution_probe", resolved_path="/repo/target.py",
                                sha256="a" * 64, in_expected_tree=True)],
        attempts=[dict(exit_code=0 if outcome == "PASS" else 1, timed_out=outcome == "TIMEOUT",
                       signaled=False, duration_ms=1, outcome=outcome,
                       executed_ids=list(ids), skipped_ids=[], failed_checks=fcs, error_detail=err_detail)],
    )


def _finalize_witness(w):
    w["policy"]["policy_sha256"] = sha256(canonical_json(w["policy"]["effective"]).encode("utf-8")).hexdigest()
    w["semantic_fingerprint"] = witness_semantic_fingerprint(w)
    return w


def _witness_v2():
    eff = dict(repeats=1, timeout_ms=5000, whitespace_policy="verbatim", adapter="pytest_junit",
               sandbox_profile="local_trusted", sandbox_backend="worktree", network_denied=False,
               require_combined=False, require_base_attribution=False, skip_base_candidate=False,
               strict_witness=True, allow_candidate_paths=[], max_output_bytes=16384, expect_failure=None)
    phases = dict.fromkeys(PHASES)
    phases.update(suite_on_head=_phase_v2("PASS"), candidate_on_head=_phase_v2("ASSERT_FAIL"))
    w = dict(
        schema=WITNESS_V2, rules_version="2", owner_decision=None, semantic_fingerprint="0" * 64,
        disposition="ephemeral",
        subject=dict(base_rev=None, head_rev="b" * 40, base_tree_sha=None, head_tree_sha=None,
                     from_working_tree=False, test_cmd=["suite"],
                     candidate=dict(cmd=["cand"], patch_sha256=None, summary="checks rule",
                                    touched_paths=[], control_test_ids=[]),
                     variant=dict(present=False, patch_sha256=None, summary=None, touched_paths=[]),
                     combined_cmd=None),
        policy=dict(profile_name=None, source_sha256=None, policy_sha256="0" * 64, effective=eff),
        oracle=dict(kind="spec", ref="spec.md:1", blob_rev="b" * 40, blob_path="spec.md",
                    blob_sha256=sha256(b"The quote.").hexdigest(), quote="The quote.",
                    quote_verified=True, whitespace_policy="verbatim",
                    selected_span=dict(byte_start=0, byte_end=10, line_start=1, line_end=1),
                    source_relation="unchanged_blob", policy_question=None),
        phases=phases,
        conclusion=dict(replay_status="candidate_assert_fails", semantic_status="defect_witness",
                        head_result="defect_observed", variant_result="not_applicable",
                        base_relation="not_run", attribution="unknown", positive_control="not_provided",
                        completion_state="completed", reason_code="candidate_rejected_head",
                        sandbox=_sb(), errors=[]),
        attachments=[],
    )
    return _finalize_witness(w)


def self_test():
    failures, count = [], 0

    def expect(name, checked, error=None):
        nonlocal count
        count += 1
        passed = checked["ok"] if error is None else (not checked["ok"] and any(error in e for e in checked["errors"]))
        if not passed:
            failures.append(f"{name}: {checked}")

    for factory in (_v1_witness, _triage, _budget, _witness_v2):
        expect(factory.__name__, verify(factory()))
    for name, data in (
        ("duplicate", b'{"a":{"x":1,"x":2}}'), ("NaN", b'{"a":NaN}'),
        ("Infinity", b"Infinity"), ("negative Infinity", b"-Infinity"),
        ("UTF-8", b'"\xff"'), ("lone surrogate", b'"\\ud800"'),
        ("depth 65", b"[" * 65 + b"]" * 65),
    ):
        try:
            checked = verify(decode(data))
        except ValueError as error:
            checked = result([str(error)])
        expect(name, checked, "CG-E003")
    # Depth 64 must be accepted by decode() (matching V json_depth = 64).
    try:
        decode(b"[" * 64 + b"]" * 64)
        count += 1
    except ValueError as error:
        count += 1
        failures.append(f"depth 64 rejected: {error}")

    # Falsified non-positive MUST be rejected by total derivation!
    w_forged = _witness_v2()
    w_forged["conclusion"]["semantic_status"] = "candidate_non_discriminating"
    expect("forged non-positive", verify(w_forged), "semantic_status mismatch")

    # EXCEPTION_FAIL without positive control rejected; with passing positive control accepted!
    w_exc = _witness_v2()
    w_exc["phases"]["candidate_on_head"] = dict(
        adapter="pytest_junit", cached_observation=False, sandbox=_sb(), module_provenance=[],
        attempts=[dict(exit_code=1, timed_out=False, signaled=False, duration_ms=1, outcome="EXCEPTION_FAIL",
                       executed_ids=["ctrl", "bug"], skipped_ids=[],
                       failed_checks=[dict(test_id="bug", kind="exception", signature="ZeroDivisionError")],
                       error_detail="")],
    )
    expect("exception without control", verify(_finalize_witness(w_exc)), "semantic_status mismatch")
    w_exc["subject"]["candidate"]["control_test_ids"] = ["ctrl"]
    w_exc["conclusion"]["positive_control"] = "passed"
    expect("exception with passing control", verify(_finalize_witness(w_exc)))

    # BASE decoupling: symbol error on BASE preserves valid HEAD defect_witness!
    w_base = _witness_v2()
    w_base["subject"]["base_rev"] = "a" * 40
    w_base["phases"]["candidate_on_base"] = _phase_v2("ERROR", err_detail="ImportError: cannot import name foo")
    w_base["conclusion"]["base_relation"] = "symbol_absent_on_base"
    w_base["conclusion"]["attribution"] = "unknown"
    expect("BASE error preserves HEAD defect", verify(_finalize_witness(w_base)))

    # C1 (2A-8): generic --expect-failure must not falsely promote differing properties to preexisting_candidate.
    w_c1_diff = _witness_v2()
    w_c1_diff["subject"]["base_rev"] = "a" * 40
    w_c1_diff["policy"]["effective"]["expect_failure"] = "AssertionError"
    w_c1_diff["phases"]["candidate_on_head"] = _phase_v2("ASSERT_FAIL", ids=("test_prop",), sig="AssertionError: zero")
    w_c1_diff["phases"]["candidate_on_base"] = _phase_v2("ASSERT_FAIL", ids=("test_prop",), sig="AssertionError: rounding")
    w_c1_diff["conclusion"]["base_relation"] = "different_check_or_signature"
    w_c1_diff["conclusion"]["attribution"] = "unknown"
    expect("C1 generic expect_failure different property stays unknown", verify(_finalize_witness(w_c1_diff)))
    w_c1_forged = json.loads(json.dumps(w_c1_diff))
    w_c1_forged["conclusion"]["base_relation"] = "same_check_and_signature"
    w_c1_forged["conclusion"]["attribution"] = "preexisting_candidate"
    expect("C1 forged preexisting on generic expect_failure rejected", verify(_finalize_witness(w_c1_forged)),
           "attribution mismatch")
    w_c1_same = _witness_v2()
    w_c1_same["subject"]["base_rev"] = "a" * 40
    w_c1_same["policy"]["effective"]["expect_failure"] = "AssertionError"
    w_c1_same["phases"]["candidate_on_head"] = _phase_v2("ASSERT_FAIL", ids=("test_prop",), sig="AssertionError: zero")
    w_c1_same["phases"]["candidate_on_base"] = _phase_v2("ASSERT_FAIL", ids=("test_prop",), sig="AssertionError: zero")
    w_c1_same["conclusion"]["base_relation"] = "same_check_and_signature"
    w_c1_same["conclusion"]["attribution"] = "preexisting_candidate"
    expect("C1 generic expect_failure identical property promotes preexisting", verify(_finalize_witness(w_c1_same)))
    w_c1_unstruct = _witness_v2()
    w_c1_unstruct["subject"]["base_rev"] = "a" * 40
    w_c1_unstruct["policy"]["effective"]["strict_witness"] = False
    w_c1_unstruct["policy"]["effective"]["adapter"] = "none"
    w_c1_unstruct["phases"]["suite_on_head"] = _phase_v2("PASS", ids=(), adapter="none")
    w_c1_unstruct["phases"]["candidate_on_head"] = _phase_v2("ASSERT_FAIL", ids=(), adapter="none")
    w_c1_unstruct["phases"]["candidate_on_base"] = _phase_v2("ASSERT_FAIL", ids=(), adapter="none")
    w_c1_unstruct["conclusion"]["base_relation"] = "different_check_or_signature"
    w_c1_unstruct["conclusion"]["attribution"] = "unknown"
    expect("C1 unstructured base failure cannot promote preexisting", verify(_finalize_witness(w_c1_unstruct)))
    w_c1_unstruct_forged = json.loads(json.dumps(w_c1_unstruct))
    w_c1_unstruct_forged["conclusion"]["base_relation"] = "same_check_and_signature"
    w_c1_unstruct_forged["conclusion"]["attribution"] = "preexisting_candidate"
    expect("C1 forged preexisting on unstructured failure rejected", verify(_finalize_witness(w_c1_unstruct_forged)),
           "attribution mismatch")

    # Multiset duplicate preservation in gap_witness!
    w_dup = _witness_v2()
    w_dup["subject"]["variant"]["present"] = True
    w_dup["phases"].update(
        suite_on_head=_phase_v2("PASS", ids=("t", "t")),
        candidate_on_head=_phase_v2("PASS", ids=("c",)),
        suite_on_variant=_phase_v2("PASS", ids=("t",)),
        candidate_on_variant=_phase_v2("ASSERT_FAIL", ids=("c",)),
    )
    w_dup["conclusion"].update(semantic_status="gap_witness", head_result="pass", variant_result="discriminated",
                               attribution="not_applicable", reason_code="candidate_rejected_variant")
    expect("dropped duplicate rejected", verify(_finalize_witness(w_dup)), "reason_code mismatch")

    # CJK 8 UTF-8 bytes (< 8 chars) valid under witness/2!
    w_cjk = _witness_v2()
    cjk_quote = "日本語"  # 9 UTF-8 bytes, 3 chars
    w_cjk["oracle"].update(quote=cjk_quote, blob_sha256=sha256(cjk_quote.encode("utf-8")).hexdigest(),
                           selected_span=dict(byte_start=0, byte_end=9, line_start=1, line_end=1))
    expect("CJK 9 UTF-8 bytes accepted", verify(_finalize_witness(w_cjk), blob=cjk_quote.encode("utf-8")))

    # Blob checks & legacy receipt rejection.
    expect("blob matches", verify(_witness_v2(), blob=b"The quote."))
    expect("blob tampered", verify(_witness_v2(), blob=b"The wrong quote."), "blob_sha256 mismatch")
    expect("legacy receipt/2 rejected", verify(dict(schema="countergreen.receipt/2")),
           "expected countergreen.record/1 or countergreen.witness/2")

    # 2C-1: Free countergreen.shrink/1 verification (1-minimal certificate vs budget_exhausted vs forged global minimum).
    shrink_ok = dict(
        schema=SHRINK_V1, owner_decision=None, action_authority="none", domain="lines",
        max_attempts=32, attempts=6, budget_exhausted=False, input_satisfies_predicate=True,
        original_lines=["noise", "trigger", "more"], minimized_lines=["trigger"],
        certificate=dict(verified_domain="lines", status="one_minimal_verified",
                         one_minimal_verified=True, global_minimum_claimed=False,
                         domain_size=1, verified_removals_rejected=1),
    )
    expect("shrink/1 one_minimal_verified", verify(shrink_ok))
    shrink_global = json.loads(json.dumps(shrink_ok))
    shrink_global["certificate"]["global_minimum_claimed"] = True
    expect("shrink/1 forged global minimum rejected", verify(shrink_global), "global_minimum_claimed must be false")
    shrink_budget = dict(
        schema=SHRINK_V1, owner_decision=None, action_authority="none", domain="lines",
        max_attempts=2, attempts=2, budget_exhausted=True, input_satisfies_predicate=True,
        original_lines=["n1", "trigger", "n2"], minimized_lines=["trigger", "n2"],
        certificate=dict(verified_domain="lines", status="budget_exhausted",
                         one_minimal_verified=False, global_minimum_claimed=False,
                         domain_size=2, verified_removals_rejected=0),
    )
    expect("shrink/1 budget_exhausted", verify(shrink_budget))
    shrink_bad_cert = json.loads(json.dumps(shrink_budget))
    shrink_bad_cert["certificate"]["one_minimal_verified"] = True
    expect("shrink/1 forged one_minimal on budget_exhausted rejected", verify(shrink_bad_cert),
           "one_minimal_verified mismatch")
    # 2C-2: native cargo, cargo-nextest, and v_test adapters recognized as structured adapters.
    for native_adapter, ok_id, bug_id, sig in (
        ("cargo", "pkg/lib/test_ok", "pkg/lib/test_bug", "assertion `left == right` failed"),
        ("cargo-nextest", "pkg/lib/test_ok", "pkg/lib/test_bug", "assertion `left == right` failed"),
        ("v_test", "pkg/core_test.v::test_ok", "pkg/core_test.v::test_bug", "pkg/core_test.v:9: assert x == 4"),
    ):
        w_nat = _witness_v2()
        w_nat["policy"]["effective"]["adapter"] = native_adapter
        w_nat["phases"]["suite_on_head"] = _phase_v2("PASS", ids=(ok_id,), adapter=native_adapter)
        w_nat["phases"]["candidate_on_head"] = _phase_v2(
            "ASSERT_FAIL", ids=(bug_id,), adapter=native_adapter, sig=sig,
        )
        expect(f"native {native_adapter} witness", verify(_finalize_witness(w_nat)))
    # Handoff manifest countergreen.handoff/1 verification.
    handoff_ok = dict(
        schema=HANDOFF_V1, owner_decision=None, action_authority="none", draft_only=True,
        approval_omitted=True, owner_accepted_flag=True, drift_schema="0.3",
        contract_id="catalog-lookup-defect", profile="cg-cli@1",
        receipt_digest="a" * 64, source_schema=WITNESS_V2,
        source_semantic_status="defect_witness", adapter="pytest_junit",
        oracle=dict(kind="doc", ref="docs/catalog.md:12"),
        artifacts=dict(
            contract=dict(rel_path="catalog-lookup-defect.toml", sha256="b" * 64, bytes=420),
            test_stub=dict(rel_path="test_catalog_lookup_defect.py", language="python_pytest",
                           sha256="c" * 64, bytes=280),
        ),
    )
    expect("handoff/1 valid draft", verify(handoff_ok))
    handoff_no_draft = json.loads(json.dumps(handoff_ok))
    handoff_no_draft["draft_only"] = False
    expect("handoff/1 non-draft rejected", verify(handoff_no_draft), "draft_only must be true")
    handoff_approved = json.loads(json.dumps(handoff_ok))
    handoff_approved["approval_omitted"] = False
    expect("handoff/1 approval_omitted=false rejected", verify(handoff_approved), "approval_omitted must be true")
    handoff_policy = json.loads(json.dumps(handoff_ok))
    handoff_policy["source_semantic_status"] = "unresolved_policy"
    expect("handoff/1 unresolved_policy rejected", verify(handoff_policy), "must be defect_witness or gap_witness")
    return dict(result(failures), passed=count - len(failures), total=count)


def _counterexample_summary(w, sem, replay_st, reason):
    phases = w.get("phases") if type(w.get("phases")) is dict else {}
    phase_key = "candidate_on_head" if sem == "defect_witness" else (
        "candidate_on_variant" if sem == "gap_witness" else ""
    )
    if phase_key:
        ph = phases.get(phase_key) if type(phases.get(phase_key)) is dict else {}
        atts = ph.get("attempts") if type(ph.get("attempts")) is list else []
        if atts and type(atts[0]) is dict:
            fcs = atts[0].get("failed_checks") if type(atts[0].get("failed_checks")) is list else []
            if fcs and type(fcs[0]) is dict:
                tid = fcs[0].get("test_id") if type(fcs[0].get("test_id")) is str else ""
                sig = fcs[0].get("signature") if type(fcs[0].get("signature")) is str else ""
                if tid and sig:
                    return f"`{tid}` ({sig})"
    return f"{replay_st} · {reason}"


def _reproduce_command_md(w):
    subj = w.get("subject") if type(w.get("subject")) is dict else {}
    cand = subj.get("candidate") if type(subj.get("candidate")) is dict else {}
    cand_cmd = cand.get("cmd") if type(cand.get("cmd")) is list else []
    test_cmd = subj.get("test_cmd") if type(subj.get("test_cmd")) is list else []
    items = cand_cmd if cand_cmd else test_cmd
    if not items:
        return "cg verify"
    return " ".join(x if type(x) is str else "" for x in items)


def review_markdown(checked, code, witness=None, oracle_blob=None):
    w = witness if type(witness) is dict else {}
    verdict = {0: "verified", 1: "invalid", 2: "error"}[code]
    lines = [f"### COUNTERGREEN Review · {verdict}"]
    if w:
        conc = w.get("conclusion") if type(w.get("conclusion")) is dict else {}
        claim = w.get("oracle") if type(w.get("oracle")) is dict else {}
        sem = conc.get("semantic_status", "") if type(conc.get("semantic_status")) is str else ""
        pq = claim.get("policy_question") if type(claim.get("policy_question")) is dict else {}
        pq_q = pq.get("question", "") if type(pq.get("question")) is str else ""
        if sem == "unresolved_policy" and pq_q:
            lines += ["", f"**Owner question:** {pq_q}"]
            opts = pq.get("options") if type(pq.get("options")) is list else []
            for item in opts:
                if type(item) is dict:
                    lbl = item.get("label", "") if type(item.get("label")) is str else ""
                    crit = item.get("acceptance_criterion", "") if type(item.get("acceptance_criterion")) is str else ""
                    lines.append(f"- Option `{lbl}`: {crit}")
        else:
            ref_raw = claim.get("ref") if type(claim.get("ref")) is str else ""
            ref_txt = ref_raw if ref_raw else "—"
            quote = claim.get("quote") if type(claim.get("quote")) is str else ""
            quote_suffix = f" — “{quote}”" if quote else ""
            replay_st = conc.get("replay_status", "") if type(conc.get("replay_status")) is str else ""
            reason = conc.get("reason_code", "") if type(conc.get("reason_code")) is str else ""
            detail = _counterexample_summary(w, sem, replay_st, reason)
            repro = _reproduce_command_md(w)
            kind = claim.get("kind", "") if type(claim.get("kind")) is str else ""
            src_rel = claim.get("source_relation", "") if type(claim.get("source_relation")) is str else ""
            attr = conc.get("attribution", "") if type(conc.get("attribution")) is str else ""
            base_rel = conc.get("base_relation", "") if type(conc.get("base_relation")) is str else ""
            lines += [
                "",
                f"- **Existing promise:** {kind} · `{ref_txt}` ({src_rel}){quote_suffix}",
                f"- **Observed counterexample:** {sem} · {detail} · {attr} ({base_rel})",
                f"- **Reproduce command:** `{repro}`",
            ]
    elif "total" in checked:
        lines += ["", f"**Self-test:** {checked['passed']}/{checked['total']} passed"]
    lines += ["", "Owner decision: null"]
    if checked["errors"]:
        lines += ["", "**Errors:**", *(f"- {e}" for e in checked["errors"][:3])]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path, nargs="?")
    parser.add_argument("--dir", dest="bundle_dir", type=Path)
    parser.add_argument("--blob", type=Path)
    parser.add_argument("--compare-cli", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--as", dest="output_format", choices=("json", "md"),
                        help="output format (md renders a Markdown review card)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.json and args.output_format == "md":
        parser.error("--json cannot be combined with --as md")
    review = {} if args.output_format == "md" else None
    if args.self_test:
        if any((args.input, args.bundle_dir, args.blob, args.compare_cli)):
            parser.error("--self-test cannot be combined with evidence or --compare-cli")
        checked = self_test()
        code = 0 if checked["ok"] else 1
    else:
        if not any((args.input, args.bundle_dir)):
            parser.error("provide a witness/record file or --dir")
        malformed = False
        try:
            checked = verify_files(args.input, args.bundle_dir, args.blob, review=review)
        except (OSError, ValueError) as error:
            checked = result([str(error)])
            malformed = isinstance(error, DecodeError)
        code = 0 if checked["ok"] else 1
        if args.compare_cli is not None:
            try:
                if not compare_payloads(decode(read_bytes(args.compare_cli)), checked, malformed):
                    raise ValueError("ok, sorted errors or re_derived differ")
            except (OSError, ValueError, RecursionError) as error:
                checked = dict(checked, ok=False, errors=sorted([*checked["errors"], f"CLI parity mismatch: {error}"]))
                code = 2
    if args.json or args.output_format == "json":
        print(json.dumps(checked, sort_keys=True))
    elif args.output_format == "md":
        print(review_markdown(checked, code, review.get("witness"), review.get("oracle_blob")))
    else:
        if args.self_test:
            print(f"Self-test: {checked['passed']}/{checked['total']} passed")
        elif checked["ok"]:
            print("Countergreen evidence verified")
        for error in checked["errors"]:
            print(error.encode("utf-8", "backslashreplace").decode("utf-8"), file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
