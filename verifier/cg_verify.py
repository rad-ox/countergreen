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
RECEIPT = "countergreen.receipt/1"
COMPLETIONS = "completed partial failed safely_aborted"
SOURCES = "spec doc reference_impl fixture metamorphic owner_question characterization"
INDEPENDENT_SOURCES = {"spec", "doc", "reference_impl", "fixture", "metamorphic"}
MIN_QUOTE_LEN = 8
WITNESSES = ("gap_witness defect_witness unresolved_policy variant_already_caught "
             "candidate_non_discriminating invalid_oracle inconclusive")
POSITIVES = {"gap_witness", "defect_witness"}
PHASES = ("suite_on_head", "suite_on_variant", "candidate_on_head", "candidate_on_variant",
          "combined_on_head", "combined_on_variant", "candidate_on_base")
NON_ASSERTION = "ERROR SKIP ZERO_TESTS TIMEOUT FLAKY INVENTORY_MISMATCH"
ADAPTERS = ("none", "pytest_junit", "vitest_json", "go_json", "tap")
STRUCTURED_ADAPTERS = frozenset(ADAPTERS) - {"none"}
ATTRIBUTIONS = "introduced_candidate preexisting_candidate contract_change not_applicable unknown"
HEX = re.compile(r"[0-9a-f]{64}")


class DecodeError(ValueError):
    """Malformed evidence, as distinct from a semantic verification error."""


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
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_float=Decimal,
                          parse_constant=reject)
    except (ValueError, DecimalException, RecursionError) as error:
        raise DecodeError(f"CG-E003: {error}") from error


def number(value):
    return type(value) is int or (type(value) is Decimal and value.is_finite())


def integer(value):
    return number(value) and (type(value) is int or value == value.to_integral_value())


# Frozen schema shapes embedded so this file can also be used on its own.
# A dict is a closed object with all listed keys required; a one-element list
# is an array rule, a tuple is anyOf, and a string is an enum of string values.
NULL = type(None)
TEXT = (str, NULL)
STRINGS = [str]
NAT = lambda value: integer(value) and value >= 0
POS = lambda value: integer(value) and value >= 1
NONNEG = lambda value: number(value) and value >= 0
DIGEST = lambda value: type(value) is str and HEX.fullmatch(value) is not None
COMMAND = lambda value: type(value) is list and bool(value) and all(type(x) is str for x in value)
COMMON = dict(schema=RECORD, completion_state=COMPLETIONS, owner_decision=NULL,
              disposition="ephemeral generated", errors=STRINGS)
COUNTS = dict(total=NAT, passed=NAT, failed=NAT, timed_out=NAT, consistent=bool, exit_codes=[integer])
RUN = dict(COUNTS, duration_ms=[number], output_tail=str)
SOURCE = dict(kind=SOURCES, ref=TEXT, quote=TEXT, quote_verified=(bool, NULL))
WITNESS = dict(
    COMMON, record_kind="witness_replay", revs=dict(base=TEXT, head=TEXT), repeats=POS,
    variant=dict(present=bool, patch_sha256=TEXT, summary=TEXT, touched_paths=STRINGS),
    test_cmd=COMMAND, candidate=dict(cmd=(STRINGS, NULL), patch_sha256=TEXT, summary=TEXT,
                                     touched_paths=STRINGS),
    expected_source=SOURCE, runs={p: RUN if i == 0 else (RUN, NULL) for i, p in enumerate(PHASES[:4])},
    witness_class=WITNESSES, reason=str,
    policy_question=(dict(question=str, options=[dict(label=str, acceptance_criterion=str)]), NULL),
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
PHASE = dict(COUNTS, adapter=" ".join(ADAPTERS), outcome="PASS ASSERT_FAIL " + NON_ASSERTION,
             test_ids=STRINGS, failure_signature=str)
RECEIPT_SHAPE = dict(
    schema=RECEIPT, record_sha256=(DIGEST, lambda value: value == ""), policy_sha256=(DIGEST, NULL),
    rules_version="1", owner_decision=NULL, replay_status=("baseline_stable variant_survives "
                                                          "candidate_passes candidate_assert_fails inconclusive"),
    semantic_status=WITNESSES + " behavioral_divergence", attribution=ATTRIBUTIONS,
    completion_state=COMPLETIONS, reason=str,
    oracle=dict(SOURCE, blob_rev=TEXT, blob_path=TEXT, blob_sha256=TEXT, whitespace_policy="verbatim normalized_ws",
                source_modified_by_head=bool),
    module_provenance=[dict(phase=" ".join(PHASES), module=str, resolved_path=str, sha256=DIGEST,
                            in_expected_tree=bool)],
    phases=dict.fromkeys(PHASES, (PHASE, NULL)),
    sandbox=dict(profile="local_trusted hermetic untrusted_pr", backend="worktree bwrap oci",
                 network_denied=bool, cleanup_verified=bool),
    errors=STRINGS,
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
        # Preserve the specific nested error for nullable objects/arrays.
        if type(value) in (dict, list):
            return next((errors for branch, errors in zip(rule, branches) if type(branch) is type(value)),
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


def record_run(run, repeats, path, errors):
    if run is None:
        return None
    codes = run["exit_codes"]
    passed = codes.count(0)
    # A timeout contributes one attempt, but no exit code; the runner then stops.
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


# Operational failures are not replayable from v1. Recognize producer failure
# markers only with recorded errors, and never use them to justify a witness.
ORACLE_ABORTS = frozenset("""
expected_source_quote_too_short expected_source_file_unreadable quote_not_verified
invalid_policy_question invalid_policy_option insufficient_policy_options
patch_path_traversal_forbidden candidate_patch_overlaps_variant_paths
candidate_patch_modifies_non_test_file variant_patch_modifies_test_suite
defect_witness_requires_source_ref_and_quote
""".split())
SAFE_ABORTS = frozenset("""
repo_root_missing repo_root_not_toplevel invalid_revision git_repository_unavailable
variant_patch_unreadable candidate_patch_unreadable unsafe_scratch_directory
""".split())
FAILED_REASONS = frozenset("""
replay_failed output_write_failed worktree_add_failed worktree_remove_failed scratch_git_init_failed
variant_patch_apply_failed candidate_patch_apply_failed
""".split()) | {f"{p}_launch_failed" for p in PHASES[:4]}


def derive_witness(record, runs, errors):
    source, candidate = record["expected_source"], record["candidate"]
    policy, variant = record["policy_question"], record["variant"]["present"]
    head, variant_suite, candidate_head, candidate_variant = (runs[p] for p in PHASES[:4])
    cmd = bool(candidate["cmd"])
    if not variant and (variant_suite or candidate_variant):
        errors.append("variant runs require variant.present")
    if not cmd and (candidate_head or candidate_variant):
        errors.append("candidate runs require a non-empty candidate.cmd")
    if record["errors"]:
        reason = record["reason"]
        if reason in ORACLE_ABORTS:
            return "invalid_oracle", "safely_aborted"
        if reason in SAFE_ABORTS:
            return "inconclusive", "safely_aborted"
        check(reason in FAILED_REASONS, errors, "unrecognized operational failure reason")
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

    result = classify()
    for phase in PHASES[:4]:
        check(phase in visited or record["runs"][phase] is None, errors,
              f"{phase}: observation after replay would have stopped")
    return result


def verify_witness(record, errors):
    runs = {phase: record_run(run, record["repeats"], phase, errors)
            for phase, run in record["runs"].items()}
    witness, state = derive_witness(record, runs, errors)
    compare_claim(record, "witness_class", witness, errors)
    compare_claim(record, "completion_state", state, errors)
    return dict(witness_class=witness, completion_state=state)


def exact_sum(values):
    amounts = [Decimal(v) for v in values if v != 0]
    if not amounts:
        return Decimal(0)
    # Avoid huge allocations for a tiny input like 1 + 1e-999999999. The
    # producer caps cost scale at 1000 and magnitude below float infinity.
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


def stripped_quote_len(text):
    return len((text or "").strip(" \t\r\n\v\f").encode("utf-8"))


def normalized_ws(text):
    return re.sub(r"[ \t\r\n]+", " ", text.strip(" \t\r\n"))


def normalized_blob_path(path):
    return (bool(path) and not any(c in path for c in "\\:\0")
            and all(part not in ("", ".", "..", ".git") for part in path.split("/")))


def verify_blob(oracle, blob, errors):
    check(oracle["blob_sha256"] == sha256(blob).hexdigest(), errors, "oracle.blob_sha256 mismatch")
    quote = oracle["quote"]
    if stripped_quote_len(quote) == 0:
        errors.append("oracle.quote is empty or missing")
        return
    if stripped_quote_len(quote) < MIN_QUOTE_LEN:
        errors.append("CG-E006: expected_source_quote_too_short")
        return
    try:
        if oracle["whitespace_policy"] == "normalized_ws":
            matched = normalized_ws(quote) in normalized_ws(blob.decode("utf-8"))
        else:
            matched = quote.encode("utf-8") in blob
    except UnicodeError:
        errors.append("CG-E006: oracle blob or quote is not valid UTF-8")
        return
    check(matched, errors, "oracle.quote not found under oracle.whitespace_policy")


def oracle_match(oracle, blob):
    quote = oracle["quote"].encode("utf-8")
    first = blob.find(quote)
    line = blob.count(b"\n", 0, first) + 1 if first >= 0 else "normalized"
    if oracle["whitespace_policy"] == "normalized_ws":
        occurrences = normalized_ws(blob.decode("utf-8")).count(normalized_ws(oracle["quote"]))
    else:
        occurrences = blob.count(quote)
    return line, occurrences


def verify_receipt(receipt, errors, record_bytes, blob, review):
    oracle, phases, semantic = receipt["oracle"], receipt["phases"], receipt["semantic_status"]
    if record_bytes is not None:
        check(receipt["record_sha256"] == sha256(record_bytes).hexdigest(), errors, "record_sha256 mismatch")
    if blob is not None:
        before = len(errors)
        verify_blob(oracle, blob, errors)
        if review is not None and len(errors) == before:
            review["match"] = oracle_match(oracle, blob)

    def outcome(name):
        phase = phases[name]
        return phase["outcome"] if phase is not None else None

    derived = {}
    bad = [name for name in PHASES if outcome(name) in NON_ASSERTION.split()]
    if bad:
        derived["semantic_status"] = "inconclusive"
        check(semantic == "inconclusive", errors, f"{', '.join(bad)}: non-assertion outcome requires inconclusive")
    if semantic != "defect_witness" and oracle["source_modified_by_head"] and not bad:
        check(semantic in {"unresolved_policy", "invalid_oracle", "behavioral_divergence"}, errors,
              "oracle.source_modified_by_head requires unresolved_policy, invalid_oracle or behavioral_divergence")
    if semantic in POSITIVES:
        def require_phase(name, expected):
            phase = phases[name]
            check(outcome(name) == expected and phase["consistent"] and phase["total"] > 0
                  and not phase["timed_out"]
                  and (phase["passed"] > 0 and not phase["failed"] if expected == "PASS" else phase["failed"] > 0),
                  errors, f"{name}: {semantic} requires a consistent {expected} observation")

        require_phase("suite_on_head", "PASS")
        if semantic == "defect_witness":
            require_phase("candidate_on_head", "ASSERT_FAIL")
            candidate = phases["candidate_on_head"]
            check(candidate is not None and candidate["adapter"] in STRUCTURED_ADAPTERS, errors,
                  "defect_witness_requires_structured_adapter")
            check(oracle["kind"] in INDEPENDENT_SOURCES, errors, "defect_witness requires an independent oracle.kind")
            check(stripped_quote_len(oracle["ref"]) > 0, errors, "defect_witness requires non-empty oracle.ref")
            check(stripped_quote_len(oracle["quote"]) >= MIN_QUOTE_LEN, errors,
                  "defect_witness requires oracle.quote of at least 8 stripped bytes")
            check(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", oracle["blob_rev"] or "") is not None, errors,
                  "defect_witness requires valid oracle.blob_rev")
            check(normalized_blob_path(oracle["blob_path"]), errors,
                  "defect_witness requires normalized relative oracle.blob_path")
            check(oracle["quote_verified"] is True, errors, "defect_witness requires oracle.quote_verified true")
            check(DIGEST(oracle["blob_sha256"]), errors, "defect_witness requires valid oracle.blob_sha256")
            check(oracle["source_modified_by_head"] is False, errors,
                  "defect_witness requires oracle.source_modified_by_head false")
        else:
            require_phase("suite_on_variant", "PASS")
            require_phase("candidate_on_head", "PASS")
            require_phase("candidate_on_variant", "ASSERT_FAIL")
        for i, entry in enumerate(receipt["module_provenance"]):
            if phases[entry["phase"]] is not None:
                check(entry["in_expected_tree"], errors, f"module_provenance[{i}].in_expected_tree must be true")
        if phases["combined_on_head"] is not None:
            require_phase("combined_on_head", "PASS")
            suite = phases["suite_on_head"]
            if suite is not None:
                check(set(suite["test_ids"]) <= set(phases["combined_on_head"]["test_ids"]), errors,
                      "combined_on_head test inventory is missing suite_on_head IDs")
        if receipt["completion_state"] == "completed":
            check(receipt["sandbox"]["cleanup_verified"], errors, "completed witness requires verified sandbox cleanup")
        if not errors:
            derived["semantic_status"] = semantic

    base, head = outcome("candidate_on_base"), outcome("candidate_on_head")
    if head == "ASSERT_FAIL" and base in ("PASS", "ASSERT_FAIL"):
        attribution = "introduced_candidate" if base == "PASS" else "preexisting_candidate"
        derived["attribution"] = attribution
        compare_claim(receipt, "attribution", attribution, errors)
    elif base is None:
        check(receipt["attribution"] in ("unknown", "not_applicable"), errors,
              "attribution mismatch: no candidate_on_base; expected unknown or not_applicable")
    else:
        check(receipt["attribution"] not in ("introduced_candidate", "preexisting_candidate"), errors,
              "attribution mismatch: no qualifying BASE/HEAD outcome pair")
    return derived


RECORD_KINDS = {
    "witness_replay": (WITNESS, verify_witness), "stryker_triage": (TRIAGE, verify_triage),
    "budget_plan": (BUDGET, verify_budget),
}


def result(errors, derived=None):
    return dict(ok=not errors, errors=sorted(errors), re_derived=derived or {})


def verify(value, *, record_bytes=None, blob=None, review=None):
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
        elif schema == RECEIPT:
            errors = shape_errors(value, RECEIPT_SHAPE)
            derived = verify_receipt(value, errors, record_bytes, blob, review) if not errors else {}
        else:
            return result(["$.schema: expected countergreen.record/1 or countergreen.receipt/1"])
    except (DecimalException, ValueError, RecursionError) as error:
        errors.append(f"cannot verify evidence: {error}")
        derived = {}
    return result(errors, derived)


def read_bytes(path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"{path}: expected a regular file")
    return path.read_bytes()


def verify_files(primary, record_path, receipt_path, blob_path, *, review=None):
    documents = {}
    for path, expected in ((primary, None), (record_path, RECORD), (receipt_path, RECEIPT)):
        if path is None:
            continue
        data = read_bytes(path)
        value = decode(data)
        schema = value.get("schema") if type(value) is dict else None
        if expected is not None and schema != expected:
            return result([f"{path}: expected {expected}"])
        if schema not in (RECORD, RECEIPT):
            return verify(value)
        if schema in documents:
            return result([f"provide at most one {schema} document"])
        documents[schema] = (value, data)
        if review is not None and schema == RECEIPT:
            review["receipt"] = value
    if blob_path is not None and RECEIPT not in documents:
        return result(["--blob requires a receipt"])
    record, record_bytes = documents.get(RECORD, (None, None))
    blob = read_bytes(blob_path) if blob_path is not None else None
    checked = {}
    if record is not None:
        checked["record"] = verify(record)
    if RECEIPT in documents:
        checked["receipt"] = verify(documents[RECEIPT][0], record_bytes=record_bytes, blob=blob, review=review)
    if len(checked) == 1:
        return next(iter(checked.values()))
    return result([f"{name}: {error}" for name, item in checked.items() for error in item["errors"]],
                  {name: item["re_derived"] for name, item in checked.items()})


def normalize(payload):
    if not (type(payload) is dict and type(payload.get("ok")) is bool
            and type(payload.get("errors")) is list and all(type(e) is str for e in payload["errors"])
            and type(payload.get("re_derived")) is dict):
        raise ValueError("expected CLI output with ok, errors and re_derived")
    # Canonicalize JSON types too: Python considers True == 1.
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
        # Parser wording is implementation-specific; retain it in both outputs.
        # Require the syntax error code and distinguish duplicate-key rejection.
        (error,) = actual[1]
        if (error.startswith("CG-E003: ")
                and error.startswith("CG-E003: duplicate JSON key")
                == expected[1][0].startswith("CG-E003: duplicate JSON key")):
            return True
    return actual == expected


def _record(kind):
    return dict(schema=RECORD, record_kind=kind, completion_state="completed", owner_decision=None,
                disposition="ephemeral", errors=[])


def _run(passed=True):
    return dict(total=1, passed=int(passed), failed=int(not passed), timed_out=0, consistent=True,
                exit_codes=[0 if passed else 1], duration_ms=[1], output_tail="")


def _witness():
    return dict(_record("witness_replay"), revs=dict(base=None, head=None),
                variant=dict(present=True, patch_sha256=None, summary=None, touched_paths=[]),
                test_cmd=["suite"], candidate=dict(cmd=["candidate"], patch_sha256=None,
                                                   summary=None, touched_paths=[]),
                expected_source=dict(kind="spec", ref="catalog.md", quote="The quote.", quote_verified=True),
                repeats=1, runs=dict(zip(PHASES, (_run(), _run(), _run(), _run(False)))),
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


def _phase(outcome="PASS", ids=("test_one",)):
    run = _run(outcome == "PASS")
    return {**{k: run[k] for k in COUNTS}, "adapter": "pytest_junit", "outcome": outcome,
            "test_ids": list(ids), "failure_signature": "" if outcome == "PASS" else "AssertionError"}


def _receipt():
    phases = dict.fromkeys(PHASES)
    phases.update(suite_on_head=_phase(), candidate_on_head=_phase("ASSERT_FAIL"))
    return dict(schema=RECEIPT, record_sha256="", policy_sha256=None, rules_version="1", owner_decision=None,
                replay_status="candidate_assert_fails", semantic_status="defect_witness", attribution="unknown",
                completion_state="completed", reason="candidate assertion failed on HEAD",
                oracle=dict(kind="spec", ref="spec.md", blob_rev="b" * 40, blob_path="spec.md",
                            blob_sha256=sha256(b"The quote.").hexdigest(), quote="The quote.",
                            quote_verified=True, whitespace_policy="verbatim", source_modified_by_head=False),
                module_provenance=[dict(phase="candidate_on_head", module="target", resolved_path="target.py",
                                        sha256="a" * 64, in_expected_tree=True)],
                phases=phases,
                sandbox=dict(profile="local_trusted", backend="worktree", network_denied=False,
                             cleanup_verified=True), errors=[])


def self_test():
    failures, count = [], 0

    def expect(name, checked, error=None):
        nonlocal count
        count += 1
        if error is None:
            passed = checked["ok"]
        else:
            passed = not checked["ok"] and any(error in entry for entry in checked["errors"])
        if not passed:
            failures.append(f"{name}: {checked}")

    for factory in (_witness, _triage, _budget, _receipt):
        expect(factory.__name__, verify(factory()))
    for name, data in (
        ("duplicate", b'{"a":{"x":1,"x":2}}'), ("NaN", b'{"a":NaN}'),
        ("Infinity", b"Infinity"), ("negative Infinity", b"-Infinity"), ("UTF-8", b'"\xff"'),
    ):
        try:
            checked = verify(decode(data))
        except ValueError as error:
            checked = result([str(error)])
        expect(name, checked, "CG-E003")
    for factory, edits, diagnostic in (
        (_witness, {"witness_class": "defect_witness"}, "witness_class mismatch"),
        (_witness, {"completion_state": "partial"}, "completion_state mismatch"),
        (_witness, {"owner_decision": {}}, "owner_decision"),
        (_witness, {"unknown": 1}, "unexpected property"),
        (_witness, {"repeats": True}, "repeats"),
        (_receipt, {"owner_decision": "approve"}, "owner_decision"),
        (_receipt, {"attribution": "introduced_candidate"}, "attribution mismatch"),
        (_receipt, {"record_sha256": "A" * 64}, "record_sha256"),
        (_receipt, {"policy_sha256": ""}, "policy_sha256"),
    ):
        expect(f"{factory.__name__} {edits}", verify(dict(factory(), **edits)), diagnostic)
    for key, value in (("quote_verified", None), ("source_modified_by_head", True), ("blob_sha256", None),
                       ("kind", "characterization"), ("blob_rev", None), ("blob_path", None),
                       ("quote", "short"), ("ref", None)):
        receipt = _receipt()
        receipt["oracle"][key] = value
        expect(key, verify(receipt), f"oracle.{key}")
    receipt = _receipt()
    receipt["phases"]["candidate_on_head"]["adapter"] = "none"
    expect("exit-code-only defect", verify(receipt), "defect_witness_requires_structured_adapter")
    for adapter, test_id in (("go_json", "example.org/pkg::TestCandidate"), ("tap", "candidate assertion")):
        receipt = _receipt()
        receipt["phases"]["candidate_on_head"].update(adapter=adapter, test_ids=[test_id])
        expect(f"{adapter} defect witness", verify(receipt))
    for outcome in NON_ASSERTION.split():
        receipt = _receipt()
        receipt["phases"]["candidate_on_head"]["outcome"] = outcome
        expect(outcome, verify(receipt), "requires inconclusive")
    receipt = _receipt()
    receipt["module_provenance"][0]["in_expected_tree"] = False
    expect("wrong module tree", verify(receipt), "in_expected_tree")
    receipt = _receipt()
    receipt["phases"]["combined_on_head"] = _phase(ids=("other",))
    expect("combined inventory", verify(receipt), "test inventory")
    receipt = _receipt()
    receipt["sandbox"]["cleanup_verified"] = False
    expect("cleanup", verify(receipt), "cleanup")
    receipt = _receipt()
    receipt["phases"]["candidate_on_base"] = _phase("ASSERT_FAIL")
    receipt["attribution"] = "introduced_candidate"
    expect("BASE attribution fraud", verify(receipt), "re-derived 'preexisting_candidate'")
    receipt["attribution"] = "preexisting_candidate"
    expect("BASE confirms preexistence", verify(receipt))
    expect("record digest", verify(_receipt(), record_bytes=b"record"), "record_sha256 mismatch")
    expect("blob matches", verify(_receipt(), blob=b"The quote."))
    expect("blob tampered", verify(_receipt(), blob=b"The wrong quote."), "blob_sha256 mismatch")
    budget = _budget()
    budget["totals"]["total_cost"] = Decimal("0.30000000000000000000000000000001")
    expect("exact cost", verify(budget), "total_cost")
    triage = _triage()
    triage["mutants"][0]["actionable"] = True
    triage["filtered_counts"]["actionable"] = 1
    expect("Timeout tampering", verify(triage), "Timeout")
    return dict(result(failures), passed=count - len(failures), total=count)


def oracle_ref_path(ref):
    path = re.split(r"[#?]", ref.strip(" \t\r\n"), maxsplit=1)[0]
    if "://" in path:
        authority_and_path = path.split("://", 1)[1]
        _, slash, tail = authority_and_path.partition("/")
        path = slash + tail
    elif ":" in path:
        path = path.split(":", 1)[1]
    return path if "/" in path or "." in path else ""


def oracle_warnings(oracle):
    kind = oracle.get("kind")
    if kind in ("doc", "spec"):
        path = oracle.get("blob_path")
        if not isinstance(path, str) or not path:
            ref = oracle.get("ref")
            path = oracle_ref_path(ref) if isinstance(ref, str) else ""
        path = path.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))
        directories, _, filename = path.rpartition("/")
        if (filename and not filename.endswith((".md", ".rst", ".adoc", ".txt", ".toml"))
                and not {"docs", "doc", "spec", "specs", "guide", "contracts"}.intersection(directories.split("/"))):
            yield (f"- source path looks like production code for kind={kind}; "
                   "confirm the quote states an independent consumer promise")
    quote = oracle.get("quote")
    if isinstance(quote, str):
        token = quote.strip(" \t\r\n\v\f")
        if token and not any(ch in token for ch in " \t\n\r"):
            yield ("- quote is a single token without whitespace; confirm it states an enforceable "
                   "expectation rather than a call site or symbol name")


def review_markdown(checked, code, receipt=None, match=None):
    def obj(value):
        return value if type(value) is dict else {}

    def text(value, limit=96):
        if value is None:
            return "—"
        if type(value) not in (str, bool, int, Decimal):
            return "—"
        plain = " ".join(str(value).split())
        if len(plain) > limit:
            plain = plain[:limit - 1] + "…"

        # Treat receipt contents as text, not Markdown, HTML, or PR mentions.
        def escape(index, ch):
            if not ch.isprintable():
                return "�"
            if (ch == "_" and 0 < index < len(plain) - 1
                    and plain[index - 1].isalnum() and plain[index + 1].isalnum()):
                return ch
            return f"&#{ord(ch)};" if ch in "\\`*_{}[]<>()#+!|&@~" else ch

        return "".join(escape(index, ch) for index, ch in enumerate(plain)) or "—"

    receipt = obj(receipt)
    verdict = {0: "verified", 1: "invalid", 2: "error"}[code]
    lines = [f"### COUNTERGREEN Review · {verdict}"]
    if receipt:
        phases = obj(receipt.get("phases"))
        oracle = obj(receipt.get("oracle"))
        sandbox = obj(receipt.get("sandbox"))
        lines += [
            "",
            f"**Semantic:** {text(receipt.get('semantic_status'))} · "
            f"**Replay:** {text(receipt.get('replay_status'))} · "
            f"**Attribution:** {text(receipt.get('attribution'))}",
            f"**Reason:** {text(receipt.get('reason'), 140)}",
            "",
            "| Phase | Outcome | Adapter | Attempts | Failure signature |",
            "| --- | --- | --- | ---: | --- |",
        ]
        rows = []
        for name in PHASES:
            phase = obj(phases.get(name))
            if phase:
                rows.append(f"| `{name}` | {text(phase.get('outcome'))} | "
                            f"{text(phase.get('adapter'))} | {text(phase.get('total'))} | "
                            f"{text(phase.get('failure_signature'), 72)} |")
        lines += rows or ["| — | — | — | — | — |"]
        lines += [
            "",
            f"**Oracle provenance:** {text(oracle.get('kind'))} · {text(oracle.get('ref'))} · "
            f"{text(oracle.get('blob_path'))} @ {text(oracle.get('blob_rev'), 16)} · "
            f"SHA-256 {text(oracle.get('blob_sha256'), 16)} · quote verified: {text(oracle.get('quote_verified'))}",
        ]
        if match is not None:
            line, occurrences = match
            lines.append(f"**Oracle match:** line={line}; occurrences={occurrences}")
        warnings = list(oracle_warnings(oracle))
        if warnings:
            lines += ["", "**Oracle warnings:**", *warnings, ""]
        lines += [
            f"**Sandbox:** {text(sandbox.get('profile'))} / {text(sandbox.get('backend'))} · "
            f"network denied: {text(sandbox.get('network_denied'))} · "
            f"cleanup verified: {text(sandbox.get('cleanup_verified'))}",
        ]
    elif "total" in checked:
        lines += ["", f"**Self-test:** {checked['passed']}/{checked['total']} passed"]
    lines += ["", "Owner decision: null"]
    diagnostics = list(checked["errors"])
    if type(receipt.get("errors")) is list:
        diagnostics.extend(item for item in receipt["errors"] if type(item) is str)
    if diagnostics:
        lines += ["", "**Errors:**", *(f"- {text(item, 140)}" for item in diagnostics[:3])]
        if len(diagnostics) > 3:
            lines.append(f"- … {len(diagnostics) - 3} more")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path, nargs="?")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--record", type=Path)
    parser.add_argument("--blob", type=Path)
    parser.add_argument("--compare-cli", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--as", dest="output_format", choices=("json", "md"),
                        help="output format (md renders a compact Markdown review card)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.json and args.output_format == "md":
        parser.error("--json cannot be combined with --as md")
    review = {} if args.output_format == "md" else None
    if args.self_test:
        if any((args.input, args.receipt, args.record, args.blob, args.compare_cli)):
            parser.error("--self-test cannot be combined with evidence or --compare-cli")
        checked = self_test()
        code = 0 if checked["ok"] else 1
    else:
        if not any((args.input, args.receipt, args.record)):
            parser.error("provide a record or receipt")
        malformed = False
        try:
            checked = verify_files(args.input, args.record, args.receipt, args.blob, review=review)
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
        print(review_markdown(checked, code, review.get("receipt"), review.get("match")))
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
