#!/usr/bin/env python3
"""Rank candidate test additions; never accept pruning or deletion directives.

Non-clean candidates are excluded before checking cost. Clean candidates over
budget are reported as infeasible; affordable candidates without coverage are
ignored. Neither kind of ineligible candidate counts toward the exact limit.
"""

import argparse
import json
import math
from pathlib import Path
import sys
from typing import NamedTuple


PRIORITIES = ("P1", "P2", "P3")
COST_BASES = ("measured", "estimated")
BASELINE_STATUSES = ("clean", "flaky", "already_red", "inconclusive")
ZERO = (0, 0, 0)


class Amount(NamedTuple):
    coefficient: int
    places: int

    def units(self, scale: int) -> int:
        return self.coefficient * 10 ** (scale - self.places)

    def json_number(self) -> str:
        digits = str(self.coefficient).zfill(self.places + 1)
        if not self.places:
            return digits
        return (digits[:-self.places] + "." + digits[-self.places:]).rstrip("0").rstrip(".")


class Entry(NamedTuple):
    id: str
    cost: Amount
    cost_basis: str
    baseline_status: str
    covers: set[str]


class Candidate(NamedTuple):
    entry: Entry
    cost: int
    masks: tuple[int, int, int]


def parse_amount(token: str) -> Amount:
    # The float is only a range check. All comparisons and output use exact
    # decimal digits. Bound scale expansion for exponents supplied by callers.
    if not math.isfinite(float(token)):
        raise ValueError("number exceeds the finite numeric range")
    mantissa, _, exponent = token.lower().partition("e")
    whole, _, fraction = mantissa.lstrip("-").partition(".")
    digits = whole + fraction
    trimmed = digits.rstrip("0")
    if not trimmed:
        return Amount(0, 0)
    places = len(fraction) - int(exponent or "0") - (len(digits) - len(trimmed))
    if places > 1000:
        raise ValueError("number exceeds 1000 decimal places")
    coefficient = int(trimmed) * (-1 if token.startswith("-") else 1)
    return Amount(coefficient * 10 ** max(0, -places), max(0, places))


def reject_constant(token: str) -> None:
    raise ValueError(f"non-finite JSON number: {token}")


def unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def decode(text: str):
    return json.loads(
        text, parse_int=parse_amount, parse_float=parse_amount,
        parse_constant=reject_constant, object_pairs_hook=unique_object,
    )


def encode(value) -> str:
    """Keep Amount values as JSON numbers without converting them to floats."""
    if isinstance(value, Amount):
        return value.json_number()
    if isinstance(value, dict):
        return "{" + ", ".join(json.dumps(k) + ": " + encode(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(encode, value)) + "]"
    return json.dumps(value, allow_nan=False)


def require_fields(value, required: set[str], label: str, optional=()) -> None:
    if not isinstance(value, dict) or not required <= value.keys() <= required.union(optional):
        raise ValueError(f"{label} has missing or unexpected fields, or is not an object")


def require_array(value, label: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    return value


def require_id(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def require_amount(value, label: str) -> Amount:
    if not isinstance(value, Amount) or value.coefficient < 0:
        raise ValueError(f"{label} must be a finite nonnegative number")
    return value


def read_matrix(value) -> tuple[dict[str, str], list[Entry]]:
    require_fields(value, {"candidates"}, "matrix", optional=("risks",))
    priorities: dict[str, str] = {}

    def read_risks(items, label: str) -> set[str]:
        risk_ids = set()
        for risk in require_array(items, label):
            require_fields(risk, {"risk_id", "priority"}, label)
            risk_id = require_id(risk["risk_id"], "risk_id")
            priority = risk["priority"]
            if priority not in PRIORITIES:
                raise ValueError(f"invalid priority for risk {risk_id!r}")
            if priorities.setdefault(risk_id, priority) != priority:
                raise ValueError(f"conflicting priorities for risk {risk_id!r}")
            risk_ids.add(risk_id)
        return risk_ids

    if "risks" in value:
        read_risks(value["risks"], "risks")
    entries = []
    seen = set()
    for item in require_array(value["candidates"], "candidates"):
        require_fields(item, {"id", "cost", "cost_basis", "baseline_status", "covers"}, "candidate")
        candidate_id = require_id(item["id"], "candidate id")
        if candidate_id in seen:
            raise ValueError(f"duplicate candidate id: {candidate_id!r}")
        seen.add(candidate_id)
        cost = require_amount(item["cost"], "candidate cost")
        if item["cost_basis"] not in COST_BASES:
            raise ValueError(f"invalid cost_basis for candidate {candidate_id!r}")
        if item["baseline_status"] not in BASELINE_STATUSES:
            raise ValueError(f"invalid baseline_status for candidate {candidate_id!r}")
        covers = read_risks(item["covers"], "covers")
        entries.append(Entry(candidate_id, cost, item["cost_basis"], item["baseline_status"], covers))
    return priorities, entries


def exact(candidates: list[Candidate], budget: int) -> tuple[int, ...]:
    # Candidates are in ID order, so an index tuple also breaks ties by ID.
    n = len(candidates)
    unions = [ZERO] * (n + 1)
    max_gains = [ZERO] * (n + 1)
    min_costs = [budget] * (n + 1)
    for i in range(n - 1, -1, -1):
        candidate = candidates[i]
        unions[i] = tuple(a | b for a, b in zip(candidate.masks, unions[i + 1], strict=True))
        max_gains[i] = tuple(max(a.bit_count(), b) for a, b in zip(candidate.masks, max_gains[i + 1], strict=True))
        min_costs[i] = min(candidate.cost, min_costs[i + 1])

    best_score = (*ZERO, 0, 0)
    best = ()
    stack = [(0, ZERO, 0, ())]
    while stack:
        i, covered, cost, chosen = stack.pop()
        counts = tuple(mask.bit_count() for mask in covered)
        score = (*counts, -cost, -len(chosen))
        if score > best_score or (score == best_score and chosen < best):
            best_score, best = score, chosen
        if i == n:
            continue

        # Bound each priority by both reachable risks and the maximum gain
        # per remaining affordable slot (ignoring overlap for the latter).
        remaining = budget - cost
        floor = min_costs[i]
        slots = min(n - i, remaining // floor) if floor else n - i
        upper = tuple(
            min((mask | suffix).bit_count(), count + slots * gain)
            for mask, suffix, count, gain in zip(covered, unions[i], counts, max_gains[i], strict=True)
        )
        if upper < best_score[:3]:
            continue
        if upper == best_score[:3]:
            needed = max(
                ((target - count + gain - 1) // gain if target > count else 0)
                for target, count, gain in zip(upper, counts, max_gains[i], strict=True)
            )
            optimistic = (*upper, -(cost + needed * floor), -(len(chosen) + needed))
            if optimistic < best_score or (
                optimistic == best_score and chosen + tuple(range(i, i + needed)) >= best
            ):
                continue

        candidate = candidates[i]
        stack.append((i + 1, covered, cost, chosen))
        if candidate.cost <= remaining:
            combined = tuple(a | b for a, b in zip(covered, candidate.masks, strict=True))
            # With nonnegative costs, including a candidate with no new
            # coverage cannot improve any extension of the current subset.
            if combined != covered:
                stack.append((i + 1, combined, cost + candidate.cost, chosen + (i,)))
    return best


def greedy(candidates: list[Candidate], budget: int) -> tuple[int, ...]:
    """Pick lexicographic marginal coverage, then cheaper cost and earlier ID."""
    covered = ZERO
    selected = []
    while True:
        best_key = (*ZERO, 0, 0)
        best_index = None
        for i, candidate in enumerate(candidates):
            if candidate.cost <= budget:
                gains = tuple((mask & ~seen).bit_count() for mask, seen in zip(candidate.masks, covered, strict=True))
                key = (*gains, -candidate.cost, -i)
                if key > best_key:
                    best_key, best_index = key, i
        if best_index is None:
            return tuple(sorted(selected))
        candidate = candidates[best_index]
        selected.append(best_index)
        budget -= candidate.cost
        covered = tuple(a | b for a, b in zip(covered, candidate.masks, strict=True))


def plan(matrix, budget: Amount, exact_limit: int, disposition: str) -> dict:
    if type(exact_limit) is not int or exact_limit < 1:
        raise ValueError("exact_limit must be a positive integer")
    priorities, entries = read_matrix(matrix)
    scale = max([budget.places] + [entry.cost.places for entry in entries])
    budget_units = budget.units(scale)
    sorted_risks = sorted(priorities, key=lambda rid: (priorities[rid], rid))
    bits = {rid: i for i, rid in enumerate(sorted_risks)}
    ranks = {priority: i for i, priority in enumerate(PRIORITIES)}

    def risk_record(rid: str) -> dict:
        return {"risk_id": rid, "priority": priorities[rid]}

    excluded = []
    eligible = []
    for entry in sorted(entries):
        cost = entry.cost.units(scale)
        if entry.baseline_status != "clean":
            excluded.append({
                "id": entry.id, "reason": f"baseline_status:{entry.baseline_status}",
                "baseline_status": entry.baseline_status,
            })
        elif cost > budget_units:
            excluded.append({"id": entry.id, "reason": "exceeds_budget", "baseline_status": "clean"})
        elif entry.covers:
            masks = [0, 0, 0]
            for rid in entry.covers:
                masks[ranks[priorities[rid]]] |= 1 << bits[rid]
            eligible.append(Candidate(entry, cost, tuple(masks)))

    use_exact = len(eligible) <= exact_limit
    indices = (exact if use_exact else greedy)(eligible, budget_units)
    selected = []
    covered = set()
    costs = dict.fromkeys(COST_BASES, 0)
    for i in indices:
        entry, cost, _ = eligible[i]
        covered.update(entry.covers)
        costs[entry.cost_basis] += cost
        covers = sorted(entry.covers, key=bits.__getitem__)
        selected.append({
            "id": entry.id, "cost": entry.cost, "cost_basis": entry.cost_basis,
            "covers": [risk_record(rid) for rid in covers],
        })

    totals = {
        "selected_count": len(selected),
        "total_cost": Amount(sum(costs.values()), scale),
        "measured_cost": Amount(costs["measured"], scale),
        "estimated_cost": Amount(costs["estimated"], scale),
    }
    for priority in PRIORITIES:
        totals[f"covered_{priority.lower()}"] = sum(priorities[rid] == priority for rid in covered)
        totals[f"total_{priority.lower()}"] = sum(p == priority for p in priorities.values())
    return {
        "schema": "countergreen.record/1",
        "record_kind": "budget_plan",
        "completion_state": "completed",
        "owner_decision": None,
        "disposition": disposition,
        "errors": [],
        "mode": "additions_only",
        "budget": budget,
        "selection_method": "exact" if use_exact else "greedy_heuristic",
        "exact_limit": exact_limit,
        "selected": selected,
        "excluded": excluded,
        "uncovered_risks": [risk_record(rid) for rid in sorted_risks if rid not in covered],
        "totals": totals,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", required=True, help="matrix JSON path, or - for stdin")
    parser.add_argument("--budget", required=True, help="nonnegative JSON number")
    parser.add_argument("--exact-limit", type=int, default=20, help="positive eligible count limit for exact search")
    parser.add_argument("--out", type=Path, help="write the plan to this path instead of stdout")
    args = parser.parse_args(argv)
    if args.exact_limit < 1:
        parser.error("--exact-limit must be positive")
    try:
        input_path = None if args.input == "-" else Path(args.input)
        if input_path is not None and args.out is not None:
            source, target = input_path.resolve(), args.out.resolve()
            if source == target or (source.exists() and target.exists() and source.samefile(target)):
                raise ValueError("--out must not overwrite --input")
        budget = require_amount(decode(args.budget), "budget")
        text = sys.stdin.read() if input_path is None else input_path.read_text(encoding="utf-8")
        record = plan(decode(text), budget, args.exact_limit, "generated" if args.out else "ephemeral")
        output = encode(record) + "\n"
        if args.out:
            args.out.write_text(output, encoding="utf-8")
        else:
            sys.stdout.write(output)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
