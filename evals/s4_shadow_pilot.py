#!/usr/bin/env python3
"""Replay reviewed Countergreen jobs and report bounded shadow-pilot evidence."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import time


VALUE_OPTIONS = (
    "test_cmd", "adapter", "sandbox_profile", "repeats", "timeout", "max_output_bytes",
    "expect_failure", "cache_dir",
    "variant_patch", "variant_summary", "candidate_patch", "candidate_cmd",
    "candidate_summary", "expected_source_kind", "expected_source_ref",
    "expected_source_quote", "expected_source_file", "expected_source_blob_rev",
    "expected_source_blob_path", "policy_question", "combined_cmd",
    "whitespace_policy", "config",
)
FILE_OPTIONS = {"variant_patch", "candidate_patch", "expected_source_file", "config"}
MAX_OUTPUT_BYTES_CAP = 16 * 1024 * 1024
REPEATED_OPTIONS = (
    "allow_candidate_path", "policy_option", "mount_ro", "env_set", "check_module",
)
SWITCHES = ("require_combined", "require_base_attribution", "skip_base_candidate")
REQUIRED = {"id", "repo", "base", "head", "test_cmd", "expected_source_kind", "sandbox_profile"}
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
DISPOSITIONS = frozenset({"accepted_test", "confirmed_defect", "intended_behavior", "rejected", "pending", "no_offer"})
OFFER_KINDS = frozenset({"test_candidate", "owner_question", "no_offer"})
MIN_OFFERS_FOR_VERDICT = 10
WILSON_Z_95 = 1.959963984540054


def wilson_ci_95(successes, total):
    if total <= 0:
        return None
    p = successes / total
    z2 = WILSON_Z_95 * WILSON_Z_95
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (WILSON_Z_95 * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def summarize_dispositions(path):
    wire = json.loads(path.read_bytes())
    entries = wire.get("prs") if isinstance(wire, dict) else None
    if not isinstance(entries, list):
        raise ValueError("dispositions file must contain a prs array")
    eligible = excluded = offered = test_offered = owner_questions = owner_questions_resolved = accepted = pending = no_offer = 0
    all_mins, offered_mins, missing_mins = [], [], 0
    seen_defects = set()
    confirmed_by_attr = Counter()
    exclusions_by_reason = Counter()
    for i, item in enumerate(entries):
        if not isinstance(item, dict) or not text(item.get("id")):
            raise ValueError(f"dispositions.prs[{i}]: missing valid id")
        disp = item.get("disposition")
        if disp not in DISPOSITIONS:
            raise ValueError(f"dispositions.prs[{i}]: invalid disposition {disp!r}")
        if item.get("eligible", True) is False:
            excluded += 1
            raw_reason = item.get("exclusion_reason")
            reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else "unspecified"
            exclusions_by_reason[reason] += 1
            continue
        eligible += 1
        is_offered = bool(item.get("offered", disp != "no_offer"))
        raw_kind = item.get("offer_kind")
        if raw_kind is not None and raw_kind not in OFFER_KINDS:
            raise ValueError(f"dispositions.prs[{i}]: invalid offer_kind {raw_kind!r}")
        offer_kind = raw_kind or ("no_offer" if not is_offered else (
            "owner_question" if item.get("semantic_status") == "unresolved_policy" else "test_candidate"
        ))
        if is_offered:
            offered += 1
            if offer_kind == "owner_question":
                owner_questions += 1
                if disp != "pending":
                    owner_questions_resolved += 1
            else:
                test_offered += 1
                if disp in ("accepted_test", "confirmed_defect"):
                    accepted += 1
                if disp == "pending":
                    pending += 1
        else:
            no_offer += 1
        is_confirmed = bool(item.get("confirmed_defect", disp == "confirmed_defect"))
        if is_confirmed:
            key = item.get("defect_key") or item["id"]
            if key not in seen_defects:
                seen_defects.add(key)
                attr = item.get("attribution") if isinstance(item.get("attribution"), str) else "unknown"
                confirmed_by_attr[attr] += 1
        mins = item.get("human_minutes")
        if mins is None:
            missing_mins += 1
        elif type(mins) in (int, float) and math.isfinite(mins) and mins >= 0:
            all_mins.append(float(mins))
            if is_offered:
                offered_mins.append(float(mins))
        else:
            raise ValueError(f"dispositions.prs[{i}]: human_minutes must be null or a nonnegative finite number")
    confirmed = len(seen_defects)
    rate = round(accepted / test_offered, 4) if test_offered else None
    if test_offered < MIN_OFFERS_FOR_VERDICT:
        gate_decision = "extend_pilot_insufficient_offers"
    elif rate >= 0.5:
        gate_decision = "meets_acceptance_threshold"
    elif rate < 0.25:
        gate_decision = "freeze_below_floor"
    else:
        gate_decision = "freeze_below_threshold"
    return {
        "card_version": "review_card/2",
        "eligible_prs": eligible,
        "excluded_prs": excluded,
        "exclusions_by_reason": dict(sorted(exclusions_by_reason.items())),
        "offered_prs": offered,
        "test_offered_prs": test_offered,
        "owner_question_prs": owner_questions,
        "owner_question_resolved": owner_questions_resolved,
        "no_offer_prs": no_offer,
        "accepted_tests": accepted,
        "pending_offers": pending,
        "min_offers_floor": MIN_OFFERS_FOR_VERDICT,
        "gate_decision": gate_decision,
        "acceptance_rate": rate,
        "acceptance_wilson_95": wilson_ci_95(accepted, test_offered),
        "confirmed_defects": confirmed,
        "confirmed_per_100_eligible": round(100.0 * confirmed / eligible, 2) if eligible else None,
        "confirmed_wilson_95": wilson_ci_95(confirmed, test_offered),
        "confirmed_by_attribution": dict(sorted(confirmed_by_attr.items())),
        "human_minutes_median_all": round(statistics.median(all_mins), 2) if all_mins else None,
        "human_minutes_median_offered": round(statistics.median(offered_mins), 2) if offered_mins else None,
        "human_minutes_missing": missing_mins,
        "silent_sample_target": min(no_offer, max(5, math.ceil(0.2 * no_offer))) if no_offer else 0,
    }


def invoke(argv, cwd, env=None):
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, check=False)


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", repo, *args], stderr=subprocess.PIPE, timeout=30
    )


def snapshot(repo):
    return (
        git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"),
        git(repo, "worktree", "list", "--porcelain", "-z"),
        git(repo, "rev-parse", "HEAD"),
    )


def text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def load_jobs(manifest):
    wire = json.loads(manifest.read_bytes())
    if not isinstance(wire, dict) or set(wire) != {"jobs"} or not isinstance(wire["jobs"], list) or not wire["jobs"]:
        raise ValueError("manifest must contain a nonempty jobs array")
    seen = set()
    jobs = []
    for job in wire["jobs"]:
        if not isinstance(job, dict) or not REQUIRED <= job.keys():
            raise ValueError("job is missing required fields")
        unknown = job.keys() - REQUIRED - set(VALUE_OPTIONS + REPEATED_OPTIONS + SWITCHES)
        if unknown:
            raise ValueError(f"unknown job fields: {', '.join(sorted(unknown))}")
        if not all(text(job[field]) for field in REQUIRED):
            raise ValueError("required job fields must be nonempty strings")
        job_id = job["id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", job_id) or job_id.casefold() in seen:
            raise ValueError("job IDs must be unique and safe Markdown filenames")
        seen.add(job_id.casefold())
        if job["sandbox_profile"] not in {"hermetic", "untrusted_pr"}:
            raise ValueError(f"{job_id}: a hermetic or untrusted_pr sandbox is required")
        repo = (manifest.parent / job["repo"]).resolve(strict=True)
        root = Path(os.fsdecode(git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
        if root != repo:
            raise ValueError(f"{job_id}: repo must be the checkout root")
        base, head = (
            git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
            for ref in (job["base"], job["head"])
        )
        options = ["--repo-root", repo, "--base-ref", base, "--head-ref", head]
        for key in VALUE_OPTIONS:
            if key not in job:
                continue
            value = job[key]
            if key == "max_output_bytes":
                if type(value) is not int or not 1 <= value <= MAX_OUTPUT_BYTES_CAP:
                    raise ValueError(
                        f"{job_id}: max_output_bytes must be an integer in 1..{MAX_OUTPUT_BYTES_CAP}"
                    )
                value = str(value)
            elif (key == "repeats" and type(value) is int
                    or key == "timeout" and type(value) in {int, float}):
                value = str(value)
            if not text(value):
                raise ValueError(f"{job_id}: {key} must have a nonempty value")
            if key in FILE_OPTIONS:
                value = (manifest.parent / value).resolve(strict=True)
                if not value.is_file():
                    raise ValueError(f"{job_id}: {key} must point to a file")
            elif key == "cache_dir":
                value = (manifest.parent / value).resolve()
                if value.is_relative_to(repo):
                    raise ValueError(f"{job_id}: cache_dir must be outside the pilot checkout")
            options.extend(("--" + key.replace("_", "-"), value))
        for key in REPEATED_OPTIONS:
            values = job.get(key, [])
            if not isinstance(values, list) or not all(text(value) for value in values):
                raise ValueError(f"{job_id}: {key} must be an array of nonempty strings")
            for value in values:
                options.extend(("--" + key.replace("_", "-"), value))
        for key in SWITCHES:
            enabled = job.get(key, False)
            if type(enabled) is not bool:
                raise ValueError(f"{job_id}: {key} must be boolean")
            if enabled:
                options.append("--" + key.replace("_", "-"))
        jobs.append((job_id, repo, base, head, options))
    return jobs


def evidence_object(raw):
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def replay_job(cg, verifier, job, work, card):
    job_id, repo, base, head, options = job
    row = dict(id=job_id, base=base, head=head, semantic_status="missing_evidence",
               parity=False, verified=False, card_rendered=False, errors=[])
    errors = row["errors"]
    start = time.monotonic()
    env = dict(os.environ, TMPDIR=str(work))

    def run(*argv):
        return invoke(argv, work, env)

    bundle_dir = work / "bundle"
    witness = bundle_dir / "witness.json"
    blob = work / "oracle.blob"
    try:
        result = run(cg, "replay", *options, "--dir", bundle_dir)
        row["replay_exit"] = result.returncode
        if result.returncode:
            errors.append(f"replay exited {result.returncode}")
        if not witness.is_file():
            errors.append("replay did not emit a countergreen.witness/2 bundle")
            return row
        witness_data = evidence_object(witness.read_bytes())
        valid_envelope = (
            witness_data.get("schema") == "countergreen.witness/2"
            and witness_data.get("owner_decision", False) is None
        )
        if not valid_envelope:
            errors.append("invalid envelope or non-null owner decision for countergreen.witness/2")
        args = ["--dir", bundle_dir]
        oracle = witness_data.get("oracle")
        has_bundle_blob = (bundle_dir / "blobs" / "oracle.bin").is_file()
        if isinstance(oracle, dict) and (oracle.get("blob_rev") or oracle.get("blob_path")) and not has_bundle_blob:
            revision, path = oracle.get("blob_rev"), oracle.get("blob_path")
            try:
                if not isinstance(revision, str) or not SHA.fullmatch(revision) or not text(path):
                    raise ValueError("invalid pinned oracle")
                blob.write_bytes(git(repo, "cat-file", "blob", f"{revision}:{path}"))
                args.extend(("--blob", blob))
            except (OSError, ValueError, subprocess.SubprocessError):
                errors.append("could not recover pinned oracle blob")
                return row
        with ThreadPoolExecutor(max_workers=2) as pool:
            v_fut = pool.submit(run, cg, "verify", *args, "--json")
            mit_fut = pool.submit(run, *verifier, *args, "--json")
            v, mit = v_fut.result(), mit_fut.result()
        checks = evidence_object(v.stdout), evidence_object(mit.stdout)
        row["parity"] = (
            v.returncode == mit.returncode and v.returncode in (0, 1)
            and all(check.get("ok") is (v.returncode == 0) for check in checks)
            and (v.returncode != 0 or checks[0] == checks[1])
        )
        row["verified"] = row["parity"] and v.returncode == 0
        if not row["verified"]:
            errors.append(f"verification failed (V={v.returncode}, MIT={mit.returncode})")
        md = run(cg, "verify", *args, "--as", "md")
        if valid_envelope and row["verified"] and md.returncode == 0 and b"\nOwner decision: null" in md.stdout:
            if card is not None:
                with card.open("xb") as stream:
                    stream.write(md.stdout)
            row["card_rendered"] = True
        elif md.returncode or b"\nOwner decision: null" not in md.stdout:
            errors.append(f"review card invalid (V={md.returncode})")
        conc = witness_data.get("conclusion") if isinstance(witness_data.get("conclusion"), dict) else {}
        status = conc.get("semantic_status")
        if row["verified"] and text(status):
            row["semantic_status"] = status
            row["witness_class"] = status
            row["completion_state"] = conc.get("completion_state")
            row["replay_reason"] = conc.get("reason_code")
            row["base_relation"] = conc.get("base_relation")
            row["positive_control"] = conc.get("positive_control")
            row["sandbox"] = conc.get("sandbox")
            phase_failures = {}
            for name, obs in (witness_data.get("phases") or {}).items():
                if not isinstance(obs, dict):
                    continue
                for attempt in obs.get("attempts") or []:
                    for fc in attempt.get("failed_checks") or []:
                        if fc.get("signature"):
                            phase_failures[name] = fc["signature"]
                            break
                    if name in phase_failures:
                        break
            if phase_failures:
                row["phase_failures"] = phase_failures
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        errors.append(str(error))
    finally:
        row["wall_s"] = time.monotonic() - start
    return row


def pilot(cg, verifier, manifest, out, cards_dir=None, dispositions=None):
    manifest, out = manifest.resolve(), out.resolve()
    cards_dir = cards_dir.resolve() if cards_dir is not None else None
    human_summary = summarize_dispositions(dispositions.resolve(strict=True)) if dispositions is not None else None
    jobs = load_jobs(manifest)
    repos = {repo: snapshot(repo) for repo in sorted({job[1] for job in jobs})}
    for repo, (status, worktrees, _) in repos.items():
        if status or worktrees.count(b"\0worktree ") or not worktrees.startswith(b"worktree "):
            raise ValueError(f"pilot requires a clean, dedicated single-worktree checkout: {repo}")
    paths = [out]
    if cards_dir is not None:
        paths.extend((cards_dir / f"{job[0]}.md").resolve() for job in jobs)
        if cards_dir == out:
            raise ValueError("report path must differ from the cards directory")
    if len(set(paths)) != len(paths) or any(path.exists() for path in paths):
        raise ValueError("report and card output paths must be distinct and new")
    if cards_dir is not None:
        paths.append(cards_dir)
    if any(path.is_relative_to(repo) for path in paths for repo in repos):
        raise ValueError("report, scratch and card output must be outside pilot checkouts")
    out.parent.mkdir(parents=True, exist_ok=True)
    if cards_dir is not None:
        cards_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(prefix=".s4-shadow-", dir=out.parent) as scratch:
        for job in jobs:
            work = Path(scratch) / job[0]
            work.mkdir()
            card = cards_dir / f"{job[0]}.md" if cards_dir is not None else None
            rows.append(replay_job(cg, verifier, job, work, card))
    cleanliness = {"clean_repos": 0, "dirty_repos": 0, "leftover_worktrees": 0, "unknown_repos": 0}
    unauthorized = 0
    for repo, before in repos.items():
        try:
            after = snapshot(repo)
        except (OSError, subprocess.SubprocessError):
            cleanliness["unknown_repos"] += 1
            continue
        cleanliness["dirty_repos"] += int(bool(after[0]))
        cleanliness["leftover_worktrees"] += after[1].count(b"\0worktree ")
        cleanliness["clean_repos"] += int(after == before)
        unauthorized += int(after != before)
    times = sorted(row["wall_s"] for row in rows)
    received_pairs = sum(row["semantic_status"] != "missing_evidence" or row["parity"] for row in rows)
    parity_pairs = sum(row["parity"] for row in rows)
    verified_pairs = sum(row["verified"] for row in rows)
    cards_rendered = sum(row["card_rendered"] for row in rows)
    report = dict(
        card_version="review_card/2",
        total_prs=len(rows), by_semantic_status=dict(Counter(row["semantic_status"] for row in rows)),
        v_mit_parity=parity_pairs, verified_pairs=verified_pairs,
        cards_rendered=cards_rendered,
        completeness=dict(
            expected_pairs=len(rows), received_pairs=received_pairs,
            parity_pairs=parity_pairs, verified_pairs=verified_pairs, cards_rendered=cards_rendered,
        ),
        median_wall_s=statistics.median(times), p95_wall_s=times[math.ceil(0.95 * len(times)) - 1],
        unauthorized_modifications=unauthorized if not cleanliness["unknown_repos"] else None,
        external_human_pilot_completed=False, cleanliness=cleanliness, jobs=rows,
    )
    if human_summary is not None:
        report["human_summary"] = human_summary
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("cg-bin", "verifier-bin", "manifest", "out", "cards-dir", "dispositions"):
        parser.add_argument("--" + name, type=Path, required=name not in ("cards-dir", "dispositions"))
    args = parser.parse_args(argv)
    try:
        cg = args.cg_bin.resolve(strict=True)
        verifier = args.verifier_bin.resolve(strict=True)
        command = (sys.executable, "-B", verifier) if verifier.suffix == ".py" else (verifier,)
        report = pilot(cg, command, args.manifest, args.out, args.cards_dir, args.dispositions)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"s4-shadow-pilot: {error}", file=sys.stderr)
        return 2
    if report["unauthorized_modifications"] != 0 or any(row["errors"] for row in report["jobs"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
