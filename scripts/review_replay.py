#!/usr/bin/env python3
"""Replay one authorized witness and retain only dual-verified review cards."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import review_card
STREAM_DEFAULT_MAX_OUTPUT_BYTES = 2 * 1024 * 1024
OPTIONS = (
    "test_cmd", "candidate_patch", "candidate_cmd", "variant_patch", "variant_summary",
    "candidate_summary", "adapter", "sandbox_profile", "expected_source_kind",
    "expected_source_ref", "expected_source_quote", "policy_question", "repeats", "timeout",
    "expect_failure", "config", "runner", "policy_sig", "trust_root",
    "signer_identity", "cache_dir", "profile",
)


class StructuredReplayError(ValueError):
    def __init__(self, reason_code, message, next_action):
        super().__init__(message)
        self.reason_code = reason_code
        self.next_action = next_action


def classify_error_next(error):
    if isinstance(error, StructuredReplayError):
        return error.reason_code, error.next_action
    msg = str(error)
    if "verification failed" in msg or "matching successful results" in msg:
        return "parity_verification_failed", {
            "action": "abort_parity_mismatch",
            "hint": "V and MIT verifiers disagreed or failed; do not present a card. Inspect witness.json.",
        }
    if "hermetic bwrap hides" in msg:
        return "hermetic_mount_required", {
            "action": "fix_sandbox_mounts",
            "hint": "Pass --mount-ro HOST:GUEST for user-home runtimes or use the direct /usr binary path.",
        }
    if "outside the candidate checkout" in msg:
        return "untrusted_candidate_policy", {
            "action": "use_external_or_base_policy",
            "hint": "Move policy outside the candidate checkout, commit it on BASE, or pass --profile starter.",
        }
    if "--oracle" in msg or "expected source" in msg or "quote" in msg:
        return "invalid_oracle_input", {
            "action": "fix_oracle",
            "hint": "Run `cg intake --as md` and cite an unchanged BASE blob PATH:LINE (>= 8 UTF-8 bytes).",
        }
    return "replay_input_error", {
        "action": "fix_replay_inputs",
        "hint": msg,
    }


def load_base_policy_if_present(repo, base, head, stage_dir):
    """Load .countergreen/ policy strictly from BASE commit; abstain if HEAD modifies .countergreen/."""
    if not base:
        return None
    touched = git(repo, "diff", "--name-only", base, head, "--", ".countergreen").decode("utf-8", errors="replace").strip()
    if touched:
        raise StructuredReplayError(
            "policy_modified_by_head",
            f"PR HEAD modifies .countergreen/ ({touched.splitlines()[0]}); abstaining fail-closed "
            "(symmetric with source_modified_by_head)",
            {
                "action": "abstain_policy_tamper",
                "hint": "PR modified .countergreen/; do not auto-replay under changed policy. "
                        "Ask owner to review policy diff first or pass an external --config.",
                "touched_policy_paths": touched.splitlines(),
            },
        )
    try:
        kind = git(repo, "cat-file", "-t", f"{base}:.countergreen/policy.toml").strip()
    except subprocess.CalledProcessError:
        return None
    if kind != b"blob":
        return None
    base_dir = stage_dir / "base-policy"
    base_dir.mkdir(parents=True, exist_ok=True)
    pol = base_dir / "policy.toml"
    pol.write_bytes(git(repo, "show", f"{base}:.countergreen/policy.toml"))
    try:
        listing = git(repo, "ls-tree", "--name-only", f"{base}:.countergreen/runners").decode("utf-8", errors="replace").splitlines()
    except subprocess.CalledProcessError:
        listing = []
    if listing:
        rdir = base_dir / "runners"
        rdir.mkdir(parents=True, exist_ok=True)
        for name in listing:
            if name.endswith(".toml") and "/" not in name and name not in (".", ".."):
                (rdir / name).write_bytes(git(repo, "show", f"{base}:.countergreen/runners/{name}"))
    return pol


def fetch_unchanged_oracle_candidates(cg, repo, base, head):
    if not base:
        return []
    try:
        res = subprocess.run(
            [str(cg), "intake", "--repo-root", str(repo), "--base-ref", base, "--head-ref", head, "--json"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if res.returncode != 0:
            return []
        doc = json.loads(res.stdout)
        cands = []
        for span in doc.get("source_spans") or []:
            if isinstance(span, dict) and not span.get("modified_by_head") and span.get("path") and span.get("line"):
                ref = f"{span['path']}:{span['line']}"
                if ref not in cands:
                    cands.append(ref)
                if len(cands) >= 5:
                    break
        return cands
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def build_next_action(conc, oracle_meta, cg, repo, base, head):
    sem = conc.get("semantic_status")
    br = conc.get("base_relation")
    rc = conc.get("reason_code")
    if sem == "defect_witness":
        if br == "different_check_or_signature":
            return {
                "action": "report_with_unknown_origin",
                "hint": "Present card_l0 verbatim; note BASE failed on a different property while the HEAD defect stands.",
            }
        return {
            "action": "present_card_l0",
            "hint": "Present card_l0 verbatim to the owner; preserve owner_decision: null.",
        }
    if sem == "gap_witness":
        return {
            "action": "present_card_l0",
            "hint": "Present card_l0 verbatim to the owner; note gap_witness does not prove a defect on HEAD.",
        }
    if sem == "unresolved_policy":
        return {
            "action": "present_owner_question",
            "hint": "Present card_l0 verbatim so the owner can pick an option or ignore.",
        }
    if sem == "invalid_oracle" or rc in ("source_modified_by_head", "quote_not_verified"):
        return {
            "action": "fix_oracle",
            "reason_code": rc,
            "hint": "Cite an unchanged BASE blob PATH:LINE from unchanged_candidates, or ask an owner_question.",
            "unchanged_candidates": fetch_unchanged_oracle_candidates(cg, repo, base, head),
        }
    if sem in ("variant_already_caught", "candidate_non_discriminating") or rc == "obligation_holds_on_head":
        return {
            "action": "next_obligation_or_no_offer",
            "hint": "Obligation held on HEAD; move to the next obligation or emit the 1-line no_offer receipt.",
        }
    return {
        "action": "inspect_error_tail",
        "reason_code": rc,
        "hint": "Inspect phases.*.error_tail and adjust test command, adapter, or --mount-ro.",
    }


def check_hermetic_home_paths(sandbox_profile, command_argvs, mount_ro, repo):
    if sandbox_profile != "hermetic":
        return
    home = Path.home().resolve()
    mounts = []
    for spec in mount_ro:
        host, sep, _ = spec.partition(":")
        if sep and host:
            mounts.append(Path(host).expanduser().resolve())
    for tokens in command_argvs:
        if not tokens:
            continue
        for token in tokens:
            candidate = token.partition("=")[2] if "=" in token and not token.startswith(("/", "~")) else token
            if not candidate.startswith(("/", "~/")):
                continue
            path = Path(candidate).expanduser()
            resolved = path.resolve(strict=False)
            system_path = path.is_relative_to("/usr") or path.is_relative_to("/bin")
            if system_path and resolved.is_file() and os.access(resolved, os.X_OK):
                chain = [path]
                while path.is_symlink():
                    target = path.parent.resolve() / path.readlink()
                    path = Path(os.path.normpath(target))
                    if path in chain:
                        break
                    chain.append(path)
                if any(link.is_relative_to("/etc/alternatives") for link in chain[1:]):
                    if resolved != chain[-1]:
                        chain.append(resolved)
                    raise ValueError(
                        f"hermetic bwrap hides /etc/alternatives: {' -> '.join(map(str, chain))}; "
                        f"pass the direct binary path {resolved} under /usr/ instead"
                    )
            if resolved.is_relative_to(home) and not resolved.is_relative_to(repo):
                if not any(resolved.is_relative_to(m) for m in mounts):
                    raise ValueError(
                        f"hermetic bwrap hides user-home path {candidate!r}; pass --mount-ro "
                        "or use --sandbox-profile local_trusted on an owner-authorized checkout"
                    )


def external_policy_file(path, protected, flag):
    resolved = file_path(path)
    if any(resolved.is_relative_to(root) for root in protected):
        raise ValueError(
            f"{flag} must be outside the candidate checkout and its Git directories "
            "(refusing to load candidate-repo config as trusted policy)"
        )
    return resolved


def policy_setting(policy, key):
    entry = policy.get(key)
    if isinstance(entry, dict) and entry.get("origin") not in (None, "unset"):
        return True, entry.get("value")
    return False, None


def inspect_external_policy(cg, args, protected):
    if args.runner is not None and args.config is None:
        raise ValueError("--runner requires --config")
    if args.config is None:
        return None, None, {}, None

    config_path = external_policy_file(args.config, protected, "--config")
    runner_path = external_policy_file(args.runner, protected, "--runner") if args.runner is not None else None
    policy_sig = external_policy_file(args.policy_sig, protected, "--policy-sig") if args.policy_sig is not None else None
    trust_root = external_policy_file(args.trust_root, protected, "--trust-root") if args.trust_root is not None else None

    sibling_runners = []
    if runner_path is None:
        runners_dir = config_path.parent / "runners"
        if runners_dir.is_dir():
            for candidate in sorted(runners_dir.iterdir()):
                if candidate.name.endswith(".toml"):
                    sibling_runners.append(external_policy_file(candidate, protected, "--config sibling runner"))

    doctor_cmd = [cg, "doctor", "--config", str(config_path), "--json"]
    if runner_path is not None:
        doctor_cmd.extend(("--runner", str(runner_path)))
    if policy_sig is not None:
        doctor_cmd.extend(("--policy-sig", str(policy_sig)))
    if trust_root is not None:
        doctor_cmd.extend(("--trust-root", str(trust_root)))
    if args.signer_identity is not None:
        doctor_cmd.extend(("--signer-identity", args.signer_identity))
    doctor = subprocess.run(doctor_cmd, capture_output=True, check=False, timeout=30)
    if doctor.returncode != 0:
        detail = doctor.stderr.decode(errors="replace").strip() or doctor.stdout.decode(errors="replace").strip()
        raise ValueError(f"invalid external policy or runner (exit {doctor.returncode}): {detail}")
    doctor_doc = json_object(doctor.stdout)
    policy = doctor_doc.get("policy") if isinstance(doctor_doc.get("policy"), dict) else {}

    selected_runner = None
    if runner_path is not None:
        selected_runner = tomllib.loads(runner_path.read_text(encoding="utf-8"))
    elif sibling_runners and not policy_setting(policy, "governance.signed_policy_required")[1]:
        loaded = [tomllib.loads(path.read_text(encoding="utf-8")) for path in sibling_runners]
        if len(loaded) == 1:
            selected_runner = loaded[0]
        elif args.test_cmd is not None:
            explicit = shlex.split(args.test_cmd)
            matches = [entry for entry in loaded if entry.get("argv") == explicit]
            if len(matches) == 1:
                selected_runner = matches[0]
    return config_path, runner_path, policy, selected_runner


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", repo, *args], stderr=subprocess.PIPE, timeout=30
    )


def git_path(repo, *args):
    return Path(os.fsdecode(git(repo, *args).rstrip(b"\n"))).resolve(strict=True)


def commit(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def file_path(path):
    path = path.resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"not a regular file: {path}")
    return path


def diff_path(prefix, dest):
    path = f"{prefix}/{dest}".encode()
    if b" " in path or b'"' in path:
        return b'"' + path.replace(b'"', b'\\"') + b'"'
    return path


def diff_lines(data):
    # Git counts LF only; keep CRLF, arbitrary bytes, and the final newline intact.
    *lines, last = data.split(b"\n")
    return [line + b"\n" for line in lines] + ([last] if last else [])


def patch_for_files(repo, head, specs):
    patch = bytearray()
    seen = set()
    for spec in specs:
        dest, sep, src = spec.partition("=")
        if (not sep or not src or any(part.lower() in ("", ".", "..", ".git") for part in dest.split("/"))
                or any(c in ":\\\x7f" or ord(c) < 32 for c in dest)):
            raise ValueError(f"expected DEST=SRC with a clean repo-relative POSIX path, got {dest!r}")
        if dest in seen:
            raise ValueError(f"duplicate patch destination: {dest!r}")
        seen.add(dest)
        new = file_path(Path(src)).read_bytes()
        a, b = diff_path("a", dest), diff_path("b", dest)
        header = b"diff --git " + a + b" " + b + b"\n"
        obj = f"{head}:{dest}"
        try:
            git(repo, "cat-file", "-e", obj)
        except subprocess.CalledProcessError as error:
            if error.returncode != 128 or git(repo, "--literal-pathspecs", "ls-tree", "-z", head, "--", dest):
                raise
            patch.extend(header + b"new file mode 100644\n")
            lines = diff_lines(new)
            if not lines:
                continue
            patch.extend(b"--- /dev/null\n+++ " + b + f"\n@@ -0,0 +1,{len(lines)} @@\n".encode())
            changes = (b"+" + line for line in lines)
        else:
            entry = git(repo, "--literal-pathspecs", "ls-tree", "-z", head, "--", dest)
            if not entry.startswith((b"100644 blob ", b"100755 blob ")):
                raise ValueError(f"destination is not a regular file at HEAD: {dest!r}")
            old = git(repo, "show", obj)
            if old == new:
                continue
            patch.extend(header)
            changes = difflib.diff_bytes(difflib.unified_diff, diff_lines(old), diff_lines(new), a, b)
        for line in changes:
            patch.extend(line)
            if not line.endswith(b"\n"):
                patch.extend(b"\n\\ No newline at end of file\n")
    if not patch:
        raise ValueError("file inputs do not change HEAD")
    return patch


def json_object(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def new_file(path, data):
    with path.open("xb") as stream:
        stream.write(data)


ASCII_WS = " \t\r\n\v\f"


def check_quote_length(quote, label):
    if len(quote.strip(ASCII_WS).encode("utf-8")) < 8:
        raise ValueError(f"{label} has fewer than 8 trimmed UTF-8 bytes")


def resolve_oracle_shorthand(repo, base, spec):
    path, sep, raw_line = spec.rpartition(":")
    if not sep or not path or not raw_line.isdigit() or int(raw_line) < 1:
        raise ValueError(f"--oracle must be PATH:LINE with a positive 1-based line number, got {spec!r}")
    line_no = int(raw_line)
    if git(repo, "cat-file", "-t", f"{base}:{path}").strip() != b"blob":
        raise ValueError(f"--oracle path must name a Git blob at BASE: {path!r}")
    lines = git(repo, "show", f"{base}:{path}").splitlines()
    if line_no > len(lines):
        raise ValueError(f"--oracle line {line_no} out of range for {path!r} ({len(lines)} lines)")
    quote = lines[line_no - 1].decode("utf-8").strip(ASCII_WS)
    check_quote_length(quote, f"--oracle line {path}:{line_no}")
    return path, quote, f"{base}:{path}:{line_no}"


def patch_touched_paths(patch_bytes):
    paths = []
    for line in patch_bytes.splitlines():
        if line.startswith(b"+++ b/"):
            p = line[6:].decode("utf-8", errors="replace").strip()
            if p and p not in paths:
                paths.append(p)
    return paths


def variant_restores_base(repo, base, head, variant_bytes):
    if not base or not variant_bytes:
        return False
    raw = bytes(variant_bytes)
    added = {
        line[1:].strip() for line in raw.splitlines()
        if line.startswith(b"+") and not line.startswith(b"+++")
    } - {b""}
    if not added:
        return False
    paths = patch_touched_paths(raw)
    if not paths:
        return False
    undone = {
        line[1:].strip()
        for line in git(repo, "diff", "-U0", head, base, "--", *paths).splitlines()
        if line.startswith(b"+") and not line.startswith(b"+++")
    } - {b""}
    return bool(undone) and len(added & undone) * 2 >= len(added)


def derive_baseline_status(phases):
    suite = phases.get("suite_on_head")
    if not isinstance(suite, dict):
        return None
    return {
        "PASS": "clean",
        "FLAKY": "flaky",
        "ASSERT_FAIL": "already_red",
    }.get(suite.get("outcome"), "inconclusive")


def phase_outcome_from_attempts(attempts):
    if not attempts:
        return "ERROR"
    outcomes = [a.get("outcome") for a in attempts]
    if all(o == "PASS" for o in outcomes):
        return "PASS"
    if all(o == "ASSERT_FAIL" for o in outcomes):
        return "ASSERT_FAIL"
    if all(o == "EXCEPTION_FAIL" for o in outcomes):
        return "EXCEPTION_FAIL"
    if any(o == "TIMEOUT" for o in outcomes):
        return "TIMEOUT"
    if any(o == "ERROR" for o in outcomes):
        return "ERROR"
    if any(o == "PASS" for o in outcomes) and any(o in ("ASSERT_FAIL", "EXCEPTION_FAIL") for o in outcomes):
        return "FLAKY"
    return outcomes[0] or "ERROR"


def phase_failure_signature(attempts):
    for attempt in attempts:
        for fc in attempt.get("failed_checks") or []:
            sig = (fc.get("signature") or "").strip()
            if sig:
                return sig
        detail = (attempt.get("error_detail") or "").strip()
        if detail:
            return detail
    return None


def summarize_phases(witness_doc, out_dir):
    phases = {}
    for name, obs in (witness_doc.get("phases") or {}).items():
        if not isinstance(obs, dict):
            continue
        attempts = obs.get("attempts") or []
        outcome = phase_outcome_from_attempts(attempts)
        tail_path = out_dir / "tails" / f"{name}.txt"
        tail = tail_path.read_text(encoding="utf-8", errors="replace").strip() if tail_path.is_file() else ""
        phases[name] = {
            "outcome": outcome,
            "exit_codes": [a.get("exit_code") for a in attempts],
            "failure_signature": phase_failure_signature(attempts),
            "duration_ms": [a.get("duration_ms") for a in attempts],
            "cached_observation": bool(obs.get("cached_observation")),
            "error_tail": tail or None if outcome != "PASS" else None,
        }
    return phases


def review(args):
    started = time.monotonic()
    repo = args.repo_root.resolve(strict=True)
    if repo != git_path(repo, "rev-parse", "--show-toplevel"):
        raise ValueError("--repo-root must be the checkout root")
    protected = (repo, git_path(repo, "rev-parse", "--absolute-git-dir"),
                 git_path(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    out = args.out_dir.resolve()
    if any(out.is_relative_to(path) for path in protected):
        raise ValueError("--out-dir must be outside the checkout and its Git directories")
    if args.cache_dir is not None:
        cache_dir = args.cache_dir.resolve()
        if any(cache_dir.is_relative_to(path) for path in protected):
            raise ValueError("--cache-dir must be outside the checkout and its Git directories")
    witness, card = (out / n for n in ("witness.json", "card.md"))
    patch_files = {
        out / f"{kind}.patch": getattr(args, f"{kind}_file")
        for kind in ("candidate", "variant") if getattr(args, f"{kind}_file")
    }
    for path in (witness, card, *patch_files):
        if path.exists() or path.is_symlink():
            raise ValueError(f"refusing to overwrite {path}")

    has_candidate = bool(args.candidate_patch or args.candidate_file or args.candidate_cmd)
    has_variant = bool(args.variant_patch or args.variant_file)
    if args.expected_source_kind == "owner_question" and (has_candidate or has_variant):
        raise ValueError("owner_question does not execute a candidate or variant; omit candidate/variant flags")

    cg = file_path(args.cg_bin or Path(shutil.which("cg") or ROOT / ".build" / "cg"))
    if not os.access(cg, os.X_OK):
        raise ValueError(f"cg is not executable: {cg}")
    verifier = file_path(args.verifier_bin)
    verifier_argv = [sys.executable, "-B", verifier] if verifier.suffix == ".py" else [verifier]
    head = commit(repo, args.head_ref)
    base = commit(repo, args.base_ref) if args.base_ref else None
    if args.profile is not None:
        if args.config is not None:
            raise ValueError("pass either --config or --profile, not both")
        if args.profile != "starter":
            raise ValueError(f"unknown --profile {args.profile!r} (available: starter)")
        args.config = ROOT / "examples" / "profiles" / "starter.toml"
    base_policy_tmp = None
    if args.config is None and base is not None:
        base_policy_tmp = tempfile.TemporaryDirectory(prefix=".cg-base-policy-")
        base_pol = load_base_policy_if_present(repo, base, head, Path(base_policy_tmp.name))
        if base_pol is not None:
            args.config = base_pol
    try:
        return _review_with_resolved_policy(args, started, repo, protected, out, witness, card,
                                            patch_files, has_candidate, has_variant, cg, verifier_argv, head, base)
    finally:
        if base_policy_tmp is not None:
            base_policy_tmp.cleanup()


def _review_with_resolved_policy(args, started, repo, protected, out, witness, card,
                                 patch_files, has_candidate, has_variant, cg, verifier_argv, head, base):
    config_path, runner_path, policy, selected_runner = inspect_external_policy(cg, args, protected)

    has_cfg_profile, cfg_profile = policy_setting(policy, "sandbox.profile")
    effective_profile = (
        args.sandbox_profile if args.sandbox_profile is not None
        else (cfg_profile if has_cfg_profile and isinstance(cfg_profile, str) else "local_trusted")
    )
    runner_adapter = selected_runner.get("adapter") if isinstance(selected_runner, dict) else None
    effective_adapter = (
        args.adapter if args.adapter is not None
        else (runner_adapter if isinstance(runner_adapter, str) else "none")
    )
    runner_argv = selected_runner.get("argv") if isinstance(selected_runner, dict) else None
    effective_test_argv = (
        shlex.split(args.test_cmd) if args.test_cmd is not None
        else (list(runner_argv) if isinstance(runner_argv, list) and runner_argv else None)
    )
    if effective_test_argv is None:
        raise ValueError("--test-cmd is required unless supplied by --config/--runner")
    if has_candidate and not has_variant and args.expected_source_kind != "owner_question" and effective_adapter == "none":
        raise ValueError(
            "strict defect replay requires a structured --adapter (pytest_junit, vitest_json, go_json, tap, cargo, cargo-nextest, or v_test), not 'none'"
        )

    candidate_argv = shlex.split(args.candidate_cmd) if args.candidate_cmd else None
    check_hermetic_home_paths(effective_profile, (effective_test_argv, candidate_argv), args.mount_ro, repo)

    blob_rev = None
    blob_path = args.expected_source_blob_path
    source_quote = args.expected_source_quote
    source_ref = args.expected_source_ref
    if args.oracle:
        if not base:
            raise ValueError("--oracle requires --base-ref")
        blob_path, source_quote, default_ref = resolve_oracle_shorthand(repo, base, args.oracle)
        blob_rev = base
        if not source_ref:
            source_ref = default_ref
    elif source_quote is not None:
        check_quote_length(source_quote, "--expected-source-quote")

    has_cfg_repeats, _ = policy_setting(policy, "replay.repeats")
    has_cfg_timeout_ms, _ = policy_setting(policy, "replay.timeout_ms")
    has_cfg_timeout_secs, _ = policy_setting(policy, "replay.timeout_secs")
    has_cfg_max_output, _ = policy_setting(policy, "sandbox.max_output_bytes")
    has_cfg_base_attr, cfg_base_attr = policy_setting(policy, "replay.require_base_attribution")
    effective_repeats = args.repeats if args.repeats is not None else (
        2 if (args.config is None or not has_cfg_repeats) else None
    )
    effective_timeout = args.timeout if args.timeout is not None else (
        60 if (args.config is None or (not has_cfg_timeout_ms and not has_cfg_timeout_secs and selected_runner is None))
        else None
    )
    cli_adapter = args.adapter if args.adapter is not None else ("none" if args.config is None else None)
    cli_profile = args.sandbox_profile if args.sandbox_profile is not None else (
        "local_trusted" if args.config is None else None
    )

    replay = [cg, "replay", "--repo-root", repo, "--head-ref", head]
    if base:
        replay.extend(("--base-ref", base))
    overrides = {
        "expected_source_quote": source_quote,
        "expected_source_ref": source_ref,
        "adapter": cli_adapter,
        "sandbox_profile": cli_profile,
        "repeats": effective_repeats,
        "timeout": effective_timeout,
        "config": config_path,
        "runner": runner_path,
    }
    for key in OPTIONS:
        value = overrides[key] if key in overrides else getattr(args, key)
        if isinstance(value, Path) and key != "cache_dir":
            value = file_path(value)
        elif key == "cache_dir" and value is not None:
            value = value.resolve()
        if value is not None:
            replay.extend(("--" + key.replace("_", "-"), str(value)))
    for cid in args.control_test_id:
        replay.extend(("--control-test-id", cid))
    for option in args.policy_option:
        replay.extend(("--policy-option", option))
    for mount in args.mount_ro:
        replay.extend(("--mount-ro", mount))
    for key in args.env_pass:
        replay.extend(("--env-pass", key))
    for item in args.env_set:
        replay.extend(("--env-set", item))
    max_output = args.max_output_bytes
    if max_output is None and effective_adapter in ("go_json", "tap", "cargo", "cargo-nextest", "v_test") and not has_cfg_max_output:
        max_output = STREAM_DEFAULT_MAX_OUTPUT_BYTES
    if max_output is not None:
        replay.extend(("--max-output-bytes", str(max_output)))
    if args.require_base_attribution is True:
        if not base:
            raise ValueError("--require-base-attribution requires --base-ref")
        replay.append("--require-base-attribution")
    elif args.require_base_attribution is False and base:
        replay.append("--skip-base-candidate")
    elif args.require_base_attribution is None:
        if has_cfg_base_attr:
            if cfg_base_attr is True and not base:
                raise ValueError("--require-base-attribution requires --base-ref")
        elif base and has_candidate:
            replay.append("--require-base-attribution")

    if blob_path:
        if blob_rev is None:
            blob_rev = commit(repo, args.expected_source_blob_rev)
            if git(repo, "cat-file", "-t", f"{blob_rev}:{blob_path}").strip() != b"blob":
                raise ValueError("expected source path must name a Git blob")
        replay.extend(("--expected-source-blob-rev", blob_rev, "--expected-source-blob-path", blob_path))

    warnings = []
    if base and args.variant_patch is not None:
        if variant_restores_base(repo, base, head, file_path(args.variant_patch).read_bytes()):
            warnings.append("variant_restores_base")

    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".review-replay-", dir=out) as directory:
        work = Path(directory)
        env = dict(os.environ, TMPDIR=str(work))
        for path, specs in patch_files.items():
            generated = work / path.name
            patch_bytes = patch_for_files(repo, head, specs)
            if path.stem == "variant" and base and variant_restores_base(repo, base, head, patch_bytes):
                warnings.append("variant_restores_base")
            new_file(generated, patch_bytes)
            replay.extend((f"--{path.stem}-patch", generated))
        if "variant_restores_base" in warnings:
            print(
                "review-replay: warning: variant restores BASE lines; verify unchanged oracle supports HEAD "
                "(otherwise assert the BASE-side obligation on unmodified HEAD without a variant)",
                file=sys.stderr,
            )

        def run(*argv):
            return subprocess.run(argv, cwd=work, env=env, capture_output=True, check=False)

        bundle_work = work / "bundle"
        built = run(*replay, "--dir", bundle_work)
        work_witness = bundle_work / "witness.json"
        if not work_witness.is_file():
            detail = built.stderr.decode(errors="replace").strip()
            raise ValueError(f"replay did not produce witness bundle (exit {built.returncode}): {detail}")
        # Publish witness + bundle attachments unchanged; link fails if a destination appeared meanwhile.
        witness.hardlink_to(work_witness)
        for dest in patch_files:
            dest.hardlink_to(work / dest.name)
        witness_raw = witness.read_bytes()
        witness_doc = json_object(witness_raw)
        if witness_doc.get("schema") != "countergreen.witness/2" or witness_doc.get("owner_decision", False) is not None:
            raise ValueError("invalid envelope or non-null owner decision for countergreen.witness/2")
        for att in witness_doc.get("attachments") or []:
            rel = att.get("rel_path") if isinstance(att, dict) else None
            if not isinstance(rel, str) or not rel:
                continue
            src_att = bundle_work / rel
            dst_att = out / rel
            if src_att.is_file():
                dst_att.parent.mkdir(parents=True, exist_ok=True)
                if dst_att.exists() or dst_att.is_symlink():
                    raise ValueError(f"refusing to overwrite {dst_att}")
                dst_att.hardlink_to(src_att)

        evidence = ["--dir", out]
        # S4-tech: run V and MIT independent verifiers in parallel.
        with ThreadPoolExecutor(max_workers=2) as pool:
            v_fut = pool.submit(run, cg, "verify", *evidence, "--json")
            mit_fut = pool.submit(run, *verifier_argv, *evidence, "--json")
            v = v_fut.result()
            mit = mit_fut.result()
        if v.returncode or mit.returncode:
            details = b"\n".join((v.stdout, v.stderr, mit.stdout, mit.stderr)).decode(errors="replace").strip()
            raise ValueError(f"verification failed (V={v.returncode}, MIT={mit.returncode}): {details}")
        v_result, mit_result = json_object(v.stdout), json_object(mit.stdout)
        if v_result.get("ok") is not True or mit_result.get("ok") is not True or v_result != mit_result:
            raise ValueError("verification did not return matching successful results")

        card_text = review_card.render_review_card(
            witness_doc, bundle_dir=out, v_result=v_result, mit_result=mit_result,
            bundle_hint=str(out),
        )
        if "\nOwner decision: null" not in card_text and "owner_decision: null" not in card_text:
            raise ValueError("review card invalid: missing owner_decision: null")
        new_file(card, card_text.encode("utf-8"))

    conc = witness_doc.get("conclusion") if isinstance(witness_doc.get("conclusion"), dict) else {}
    oracle_meta = witness_doc.get("oracle") if isinstance(witness_doc.get("oracle"), dict) else {}
    sandbox_meta = conc.get("sandbox") if isinstance(conc.get("sandbox"), dict) else {}
    phases = summarize_phases(witness_doc, out)
    source_relation = oracle_meta.get("source_relation")
    source_modified = (
        source_relation in ("changed_span", "deleted_in_head")
        if isinstance(source_relation, str)
        else None
    )
    if source_modified is True and not args.policy_option:
        print(
            f"review-replay: hint: oracle path {blob_path!r} was modified by HEAD; cite an unchanged BASE path "
            "(e.g. from cg intake --as md) or ask an owner_question with two --policy-option flags",
            file=sys.stderr,
        )
    return dict(
        ok=True,
        verified_parity=True,
        replay_exit=built.returncode,
        completion_state=conc.get("completion_state"),
        baseline_status=derive_baseline_status(phases),
        witness_class=conc.get("semantic_status"),
        replay_status=conc.get("replay_status"),
        semantic_status=conc.get("semantic_status"),
        attribution=conc.get("attribution"),
        base_relation=conc.get("base_relation"),
        positive_control=conc.get("positive_control"),
        reason=conc.get("reason_code"),
        reason_code=conc.get("reason_code"),
        errors=conc.get("errors", []),
        oracle_kind=oracle_meta.get("kind"),
        source_relation=source_relation,
        source_modified_by_head=source_modified,
        sandbox_network_denied=sandbox_meta.get("network_denied"),
        cleanup_verified=sandbox_meta.get("cleanup_verified"),
        phases=phases,
        error_tail_scope="stderr_last_attempt",
        warnings=warnings,
        wall_s=round(time.monotonic() - started, 3),
        witness_path=str(witness),
        witness_sha256=hashlib.sha256(witness_raw).hexdigest(),
        semantic_fingerprint=witness_doc.get("semantic_fingerprint"),
        card_path=str(card),
        card_l0=review_card.extract_card_l0(card_text),
        next=build_next_action(conc, oracle_meta, cg, repo, base, head),
        owner_decision=None,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("repo-root", "out-dir", "cg-bin", "config", "runner", "policy-sig", "trust-root", "cache-dir"):
        parser.add_argument("--" + name, type=Path, required=name in ("repo-root", "out-dir"))
    for kind in ("candidate", "variant"):
        inputs = parser.add_mutually_exclusive_group()
        inputs.add_argument(f"--{kind}-patch", type=Path)
        inputs.add_argument(f"--{kind}-file", action="append", default=[], metavar="DEST=SRC")
    parser.add_argument("--verifier-bin", type=Path, default=ROOT / "verifier" / "cg_verify.py")
    for name in ("base-ref", "head-ref", "test-cmd", "candidate-cmd", "variant-summary",
                 "candidate-summary", "expected-source-ref", "expected-source-quote",
                 "expected-source-blob-rev", "expected-source-blob-path", "policy-question",
                 "signer-identity"):
        parser.add_argument("--" + name, required=name == "head-ref")
    parser.add_argument("--oracle", metavar="PATH:LINE",
                        help="shorthand for an unchanged BASE blob path + 1-based quote line")
    parser.add_argument("--expected-source-kind", required=True, choices=(
        "spec", "doc", "reference_impl", "fixture", "metamorphic", "owner_question", "characterization",
    ))
    parser.add_argument("--adapter", choices=("pytest_junit", "vitest_json", "go_json", "tap", "cargo", "cargo-nextest", "v_test", "none"))
    parser.add_argument("--profile", help="named immutable policy profile (e.g. starter)")
    parser.add_argument("--sandbox-profile", choices=("local_trusted", "hermetic"))
    parser.add_argument("--control-test-id", action="append", default=[], metavar="TEST_ID")
    parser.add_argument("--policy-option", action="append", default=[], metavar="LABEL::CRITERION")
    parser.add_argument("--mount-ro", action="append", default=[], metavar="HOST:GUEST")
    parser.add_argument("--env-pass", action="append", default=[], metavar="KEY")
    parser.add_argument("--env-set", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--expect-failure", help="required failure_signature substring for strict candidate failure")
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--timeout", type=float, help="seconds per replay attempt")
    parser.add_argument("--max-output-bytes", type=int, help="native per-attempt capture limit")
    parser.add_argument("--require-base-attribution", action=argparse.BooleanOptionalAction,
                        help="require attribution (default: on when both base and candidate are given)")
    args = parser.parse_args(argv)
    if args.oracle and any((args.expected_source_blob_rev, args.expected_source_blob_path,
                            args.expected_source_quote)):
        parser.error("--oracle cannot be combined with --expected-source-blob-rev, --expected-source-blob-path, or --expected-source-quote")
    if bool(args.expected_source_blob_rev) != bool(args.expected_source_blob_path):
        parser.error("--expected-source-blob-rev and --expected-source-blob-path must be supplied together")
    if args.repeats is not None and not 1 <= args.repeats <= 2**31 - 1:
        parser.error("--repeats must be positive and within native replay limits")
    if args.timeout is not None and (not math.isfinite(args.timeout) or not 0 < args.timeout <= 9e12):
        parser.error("--timeout must be positive and within native replay limits")
    if args.max_output_bytes is not None and not 1 <= args.max_output_bytes <= 16 * 1024 * 1024:
        parser.error("--max-output-bytes must be between 1 byte and 16 MiB")
    if args.test_cmd is None and args.config is None and args.profile is None and args.base_ref is None:
        parser.error("--test-cmd is required unless --config, --profile, or BASE .countergreen/ supplies a runner profile")
    if (args.test_cmd is not None and not args.test_cmd.strip()) or (
            args.candidate_cmd is not None and not args.candidate_cmd.strip()):
        parser.error("test commands must not be empty")
    if any(not all(part.strip() for part in option.partition("::")[::2]) for option in args.policy_option):
        parser.error("--policy-option requires LABEL::CRITERION")
    try:
        summary = review(args)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        reason_code, next_action = classify_error_next(error)
        err_doc = {
            "ok": False,
            "verified_parity": False,
            "reason_code": reason_code,
            "error": str(error),
            "next": next_action,
            "owner_decision": None,
        }
        print(json.dumps(err_doc, sort_keys=True))
        print(f"review-replay: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
