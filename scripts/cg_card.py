#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Timed Review Card /2 TUI/CLI recorder writing a single row to dispositions.json."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import review_card


KEY_MAP = {
    "1": "accepted_test",
    "2": "confirmed_defect",
    "3": "intended_behavior",
    "4": "rejected",
    "5": "pending",
    "0": "no_offer",
    "accepted_test": "accepted_test",
    "confirmed_defect": "confirmed_defect",
    "intended_behavior": "intended_behavior",
    "rejected": "rejected",
    "pending": "pending",
    "no_offer": "no_offer",
}


def infer_offer_kind(witness: dict, disposition: str) -> str:
    if disposition == "no_offer":
        return "no_offer"
    sem = (witness.get("conclusion") or {}).get("semantic_status")
    if sem == "unresolved_policy":
        return "owner_question"
    if sem in ("variant_already_caught", "candidate_non_discriminating"):
        return "no_offer"
    return "test_candidate"


def record_disposition(
    dispositions_path: Path,
    *,
    pr_id: str,
    witness: dict,
    disposition: str,
    human_minutes: float | None,
    offer_kind: str | None = None,
    defect_key: str | None = None,
    note: str | None = None,
) -> dict:
    if dispositions_path.is_symlink():
        raise ValueError(f"refusing symlinked dispositions file: {dispositions_path}")
    if dispositions_path.exists():
        doc = json.loads(dispositions_path.read_bytes())
        if not isinstance(doc, dict) or not isinstance(doc.get("prs"), list):
            raise ValueError("dispositions file must be a JSON object with a 'prs' array")
    else:
        doc = {"prs": []}
    conc = witness.get("conclusion") or {}
    kind = offer_kind or infer_offer_kind(witness, disposition)
    row = {
        "id": pr_id,
        "eligible": True,
        "offered": disposition != "no_offer",
        "offer_kind": kind,
        "disposition": disposition,
        "confirmed_defect": disposition == "confirmed_defect",
        "human_minutes": round(human_minutes, 2) if human_minutes is not None else None,
        "semantic_status": conc.get("semantic_status"),
        "card_version": "review_card/2",
    }
    if disposition == "confirmed_defect":
        if defect_key:
            row["defect_key"] = defect_key
        row["attribution"] = conc.get("attribution") or "unknown"
    if note:
        row["note"] = note
    # Upsert by PR id preserving order.
    replaced = False
    for idx, existing in enumerate(doc["prs"]):
        if isinstance(existing, dict) and existing.get("id") == pr_id:
            doc["prs"][idx] = row
            replaced = True
            break
    if not replaced:
        doc["prs"].append(row)
    dispositions_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dispositions_path.with_suffix(dispositions_path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dispositions_path)
    return row


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--dir", type=Path, dest="bundle_dir", help="verified witness/2 bundle directory")
    src.add_argument("--witness", type=Path, help="verified countergreen.witness/2 JSON")
    parser.add_argument("--pr-id", required=True, help="unique PR identifier (e.g. repo-pr-42)")
    parser.add_argument("--dispositions", type=Path, required=True, help="path to dispositions.json")
    parser.add_argument("--choice", help="non-interactive disposition key (1..5, 0, or canonical name)")
    parser.add_argument("--elapsed-seconds", type=float, help="explicit elapsed seconds (for non-interactive mode)")
    parser.add_argument("--defect-key", help="shared deduplication key when disposition=confirmed_defect")
    parser.add_argument("--note", help="optional 1-line maintainer rationale")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    wpath = (args.bundle_dir / "witness.json") if args.bundle_dir else args.witness
    witness = json.loads(wpath.read_bytes())
    if witness.get("schema") != "countergreen.witness/2" or witness.get("owner_decision") is not None:
        print("cg card: invalid countergreen.witness/2 or non-null owner_decision", file=sys.stderr)
        return 1
    card_path = (args.bundle_dir / "card.md") if args.bundle_dir else None
    if card_path is not None and card_path.is_file():
        card_md = card_path.read_text(encoding="utf-8")
    else:
        card_md = review_card.render_review_card(
            witness, bundle_dir=args.bundle_dir, verified_parity=True,
            bundle_hint=str(args.bundle_dir or wpath.parent),
        )

    started = time.monotonic()
    if args.choice is None:
        print(review_card.render_terminal_l0(card_md))
        print("\n[1] accepted_test  [2] confirmed_defect  [3] intended_behavior  [4] rejected  [5] pending  [0] no_offer")
        raw = input("Choice (stopwatch running): ").strip()
    else:
        raw = args.choice.strip()
    elapsed_s = args.elapsed_seconds if args.elapsed_seconds is not None else max(0.0, time.monotonic() - started)
    disp = KEY_MAP.get(raw)
    if disp is None:
        print(f"cg card: invalid choice {raw!r}", file=sys.stderr)
        return 2
    row = record_disposition(
        args.dispositions,
        pr_id=args.pr_id,
        witness=witness,
        disposition=disp,
        human_minutes=elapsed_s / 60.0,
        defect_key=args.defect_key,
        note=args.note,
    )
    if args.json:
        print(json.dumps({"ok": True, "row": row, "owner_decision": None}, sort_keys=True))
    else:
        print(f"Recorded {args.pr_id}: {disp} ({row['human_minutes']} min, offer_kind={row['offer_kind']}) -> {args.dispositions}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
