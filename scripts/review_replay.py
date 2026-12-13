#!/usr/bin/env python3
"""Replay one authorized witness and retain only dual-verified review cards."""

import argparse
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
STREAM_DEFAULT_MAX_OUTPUT_BYTES = 2 * 1024 * 1024
OPTIONS = (
    "test_cmd", "candidate_patch", "candidate_cmd", "variant_patch", "variant_summary",
    "candidate_summary", "adapter", "sandbox_profile", "expected_source_kind",
    "expected_source_ref", "expected_source_quote", "policy_question", "repeats", "timeout",
    "expect_failure", "receipt_version", "config", "runner", "policy_sig", "trust_root",
    "signer_identity", "cache_dir",
)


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


def check_quote_length(quote, label, receipt_version=1):
    if len(quote.strip(ASCII_WS).encode("utf-8")) < 8:
        raise ValueError(f"{label} has fewer than 8 trimmed UTF-8 bytes")
    if receipt_version != 2 and len(quote.strip()) < 8:
        raise ValueError(
            f"CG-E006: legacy_quote_incompatible: {label} has >=8 UTF-8 bytes but fewer than 8 "
            "Unicode characters required by countergreen.record/1; pick a quote of at least 8 characters "
            "or pass --receipt-version 2"
        )


def resolve_oracle_shorthand(repo, base, spec, receipt_version=1):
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
    check_quote_length(quote, f"--oracle line {path}:{line_no}", receipt_version)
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


def summarize_phases(record_doc, receipt_doc):
    runs = record_doc.get("runs") or {}
    phases = {}
    for name, obs in (receipt_doc.get("phases") or {}).items():
        if not isinstance(obs, dict):
            continue
        run = runs.get(name) if isinstance(runs.get(name), dict) else None
        outcome = obs.get("outcome")
        tail = (run.get("output_tail") or "").strip() if run is not None else ""
        phases[name] = {
            "outcome": outcome,
            "exit_codes": obs.get("exit_codes"),
            "failure_signature": obs.get("failure_signature") or None,
            "duration_ms": run.get("duration_ms") if run is not None else None,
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
    record, receipt, blob, card = (out / n for n in ("record.json", "receipt.json", "oracle.blob", "card.md"))
    patch_files = {
        out / f"{kind}.patch": getattr(args, f"{kind}_file")
        for kind in ("candidate", "variant") if getattr(args, f"{kind}_file")
    }
    for path in (record, receipt, blob, card, *patch_files):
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
            "strict defect replay requires a structured --adapter (pytest_junit, vitest_json, go_json, or tap), not 'none'"
        )

    head = commit(repo, args.head_ref)
    base = commit(repo, args.base_ref) if args.base_ref else None
    candidate_argv = shlex.split(args.candidate_cmd) if args.candidate_cmd else None
    check_hermetic_home_paths(effective_profile, (effective_test_argv, candidate_argv), args.mount_ro, repo)

    blob_rev = None
    blob_path = args.expected_source_blob_path
    source_quote = args.expected_source_quote
    source_ref = args.expected_source_ref
    receipt_version = args.receipt_version or 1
    if args.oracle:
        if not base:
            raise ValueError("--oracle requires --base-ref")
        blob_path, source_quote, default_ref = resolve_oracle_shorthand(repo, base, args.oracle, receipt_version)
        blob_rev = base
        if not source_ref:
            source_ref = default_ref
    elif source_quote is not None:
        check_quote_length(source_quote, "--expected-source-quote", receipt_version)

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

    replay = [cg, "replay", "--strict-receipt", "--repo-root", repo, "--head-ref", head]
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
    for option in args.policy_option:
        replay.extend(("--policy-option", option))
    for mount in args.mount_ro:
        replay.extend(("--mount-ro", mount))
    for key in args.env_pass:
        replay.extend(("--env-pass", key))
    for item in args.env_set:
        replay.extend(("--env-set", item))
    max_output = args.max_output_bytes
    if max_output is None and effective_adapter in ("go_json", "tap") and not has_cfg_max_output:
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

        built = run(*replay, "--out", work / record.name, "--receipt-out", work / receipt.name)
        if not all((work / dest.name).is_file() for dest in (record, receipt)):
            detail = built.stderr.decode(errors="replace").strip()
            raise ValueError(f"replay did not produce both artifacts (exit {built.returncode}): {detail}")
        # Publish the producer files unchanged; link fails if a destination appeared meanwhile.
        for dest in (*patch_files, record, receipt):
            dest.hardlink_to(work / dest.name)
        record_raw, receipt_raw = record.read_bytes(), receipt.read_bytes()
        record_doc, receipt_doc = json_object(record_raw), json_object(receipt_raw)
        expected_receipt_schema = f"countergreen.receipt/{receipt_version}"
        for document, schema in ((record_doc, "countergreen.record/1"), (receipt_doc, expected_receipt_schema)):
            if document.get("schema") != schema or document.get("owner_decision", False) is not None:
                raise ValueError(f"invalid envelope or non-null owner decision for {schema}")
        evidence = ["--record", record, "--receipt", receipt]
        if blob_rev:
            new_file(blob, git(repo, "show", f"{blob_rev}:{blob_path}"))
            evidence.extend(("--blob", blob))

        v = run(cg, "verify", *evidence, "--json")
        v_json = work / "cli.json"
        v_json.write_bytes(v.stdout)
        mit = run(*verifier_argv, *evidence, "--compare-cli", v_json, "--json")
        if v.returncode or mit.returncode:
            details = b"\n".join((v.stdout, v.stderr, mit.stdout, mit.stderr)).decode(errors="replace").strip()
            raise ValueError(f"verification failed (V={v.returncode}, MIT={mit.returncode}): {details}")
        v_result, mit_result = json_object(v.stdout), json_object(mit.stdout)
        if v_result.get("ok") is not True or mit_result.get("ok") is not True or v_result != mit_result:
            raise ValueError("verification did not return matching successful results")

        md = run(cg, "verify", *evidence, "--as", "md")
        if md.returncode or b"\nOwner decision: null" not in md.stdout:
            raise ValueError(f"review card invalid (V={md.returncode})")
        new_file(card, md.stdout)

    oracle_meta = receipt_doc.get("oracle") if isinstance(receipt_doc.get("oracle"), dict) else {}
    sandbox_meta = receipt_doc.get("sandbox") if isinstance(receipt_doc.get("sandbox"), dict) else {}
    phases = summarize_phases(record_doc, receipt_doc)
    source_modified = oracle_meta.get("source_modified_by_head")
    if source_modified is True and not args.policy_option:
        print(
            f"review-replay: hint: oracle path {blob_path!r} was modified by HEAD; cite an unchanged BASE path "
            "(e.g. from cg intake --as md) or ask an owner_question with two --policy-option flags",
            file=sys.stderr,
        )
    return dict(
        verified_parity=True,
        replay_exit=built.returncode,
        completion_state=record_doc.get("completion_state"),
        baseline_status=derive_baseline_status(phases),
        witness_class=record_doc["witness_class"],
        semantic_status=receipt_doc["semantic_status"],
        attribution=receipt_doc["attribution"],
        reason=receipt_doc.get("reason") or record_doc.get("reason"),
        errors=record_doc.get("errors", []),
        oracle_kind=(record_doc.get("expected_source") or {}).get("kind"),
        source_modified_by_head=source_modified,
        sandbox_network_denied=sandbox_meta.get("network_denied"),
        cleanup_verified=sandbox_meta.get("cleanup_verified"),
        phases=phases,
        error_tail_scope="stderr_last_attempt",
        warnings=warnings,
        wall_s=round(time.monotonic() - started, 3),
        record_path=str(record),
        record_sha256=hashlib.sha256(record_raw).hexdigest(),
        receipt_path=str(receipt),
        receipt_sha256=hashlib.sha256(receipt_raw).hexdigest(),
        card_path=str(card),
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
    parser.add_argument("--adapter", choices=("pytest_junit", "vitest_json", "go_json", "tap", "none"))
    parser.add_argument("--sandbox-profile", choices=("local_trusted", "hermetic"))
    parser.add_argument("--policy-option", action="append", default=[], metavar="LABEL::CRITERION")
    parser.add_argument("--mount-ro", action="append", default=[], metavar="HOST:GUEST")
    parser.add_argument("--env-pass", action="append", default=[], metavar="KEY")
    parser.add_argument("--env-set", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--expect-failure", help="required failure_signature substring for strict candidate failure")
    parser.add_argument("--receipt-version", type=int, choices=(1, 2),
                        help="receipt contract version (1=default receipt/1, 2=receipt/2 property-aware attribution)")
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
    if args.test_cmd is None and args.config is None:
        parser.error("--test-cmd is required unless --config supplies a runner profile")
    if (args.test_cmd is not None and not args.test_cmd.strip()) or (
            args.candidate_cmd is not None and not args.candidate_cmd.strip()):
        parser.error("test commands must not be empty")
    if any(not all(part.strip() for part in option.partition("::")[::2]) for option in args.policy_option):
        parser.error("--policy-option requires LABEL::CRITERION")
    try:
        summary = review(args)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        print(f"review-replay: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
