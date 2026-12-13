#!/usr/bin/env python3
"""Replay authorized test commands and patches in separate scratch checkouts.

Scratch checkouts isolate file changes made relative to the checkout; they are
not a sandbox for repository code or commands with access to the original.
"""

import argparse
import codecs
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time


SOURCE_KINDS = (
    "spec", "doc", "reference_impl", "fixture", "metamorphic",
    "owner_question", "characterization",
)


class ReplayError(Exception):
    def __init__(self, reason, message, *, state="failed", witness="inconclusive"):
        super().__init__(message)
        self.reason = reason
        self.state = state
        self.witness = witness


def command(value):
    try:
        argv = shlex.split(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if not argv or not argv[0].strip() or "\0" in value:
        raise argparse.ArgumentTypeError("must name an executable")
    return argv


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--base-ref")
    checkout = parser.add_mutually_exclusive_group()
    checkout.add_argument("--head-ref", help="commit to replay in Git worktree mode (default: HEAD)")
    checkout.add_argument("--from-working-tree", action="store_true")
    parser.add_argument("--test-cmd", type=command, required=True)
    parser.add_argument("--variant-patch", type=Path)
    parser.add_argument("--variant-summary")
    parser.add_argument("--candidate-patch", type=Path)
    parser.add_argument("--candidate-cmd", type=command)
    parser.add_argument("--candidate-summary")
    parser.add_argument("--allow-candidate-path", action="append", default=[], metavar="RELPATH")
    parser.add_argument("--expected-source-kind", choices=SOURCE_KINDS, required=True)
    parser.add_argument("--expected-source-ref")
    parser.add_argument("--expected-source-quote")
    parser.add_argument("--expected-source-file", type=Path)
    parser.add_argument("--policy-question")
    parser.add_argument("--policy-option", action="append", default=[])
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.repeats < 1:
        parser.error("--repeats must be at least 1")
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be finite and greater than 0")
    return args


def empty_run():
    return {
        "total": 0, "passed": 0, "failed": 0, "timed_out": 0,
        "consistent": False, "exit_codes": [], "duration_ms": [], "output_tail": "",
    }


def make_record(args):
    return {
        "schema": "countergreen.record/1", "record_kind": "witness_replay",
        "completion_state": "safely_aborted", "owner_decision": None,
        "disposition": "ephemeral", "errors": [],
        "revs": {"base": None, "head": None},
        "variant": {
            "present": args.variant_patch is not None, "patch_sha256": None,
            "summary": args.variant_summary, "touched_paths": [],
        },
        "test_cmd": args.test_cmd,
        "candidate": {
            "cmd": args.candidate_cmd or (args.test_cmd if args.candidate_patch else None),
            "patch_sha256": None, "summary": args.candidate_summary, "touched_paths": [],
        },
        "expected_source": {
            "kind": args.expected_source_kind, "ref": args.expected_source_ref,
            "quote": args.expected_source_quote, "quote_verified": None,
        },
        "repeats": args.repeats,
        "runs": {
            "suite_on_head": empty_run(), "suite_on_variant": None,
            "candidate_on_head": None, "candidate_on_variant": None,
        },
        "witness_class": "inconclusive", "reason": "", "policy_question": None,
    }


def finish(record, witness, state, reason, code):
    record.update(witness_class=witness, completion_state=state, reason=reason)
    return code


def read_file(path):
    if not path.is_file():
        raise OSError(f"not a regular file or missing: {path}")
    return path.read_bytes()


def invalid_oracle(reason, message):
    return ReplayError(reason, message, state="safely_aborted", witness="invalid_oracle")


ASCII_WS = " \t\r\n\v\f"


def stripped_quote_len(text):
    return len((text or "").strip(ASCII_WS).encode("utf-8"))


def verify_oracle(args, record):
    source = record["expected_source"]
    quote = source["quote"]
    if args.expected_source_file is not None:
        source["quote_verified"] = False
    if quote is not None and stripped_quote_len(quote) < 8:
        raise invalid_oracle("expected_source_quote_too_short",
                             "--expected-source-quote must contain at least 8 UTF-8 bytes after stripping")
    if args.expected_source_file is not None:
        if not quote:
            raise invalid_oracle("quote_not_verified", "--expected-source-quote is required with a source file")
        try:
            matched = os.fsencode(quote) in read_file(args.expected_source_file)
        except OSError as error:
            raise invalid_oracle("expected_source_file_unreadable", str(error)) from error
        if not matched:
            raise invalid_oracle("quote_not_verified", "quote not found verbatim in source file")
        source["quote_verified"] = True

    if source["kind"] == "owner_question":
        if not args.policy_question or not args.policy_question.strip():
            raise invalid_oracle("invalid_policy_question", "owner_question requires --policy-question")
        options = []
        for option in args.policy_option:
            label, _, criterion = option.partition("::")
            if not label.strip() or not criterion.strip():
                raise invalid_oracle("invalid_policy_option", "use --policy-option label::acceptance_criterion")
            options.append({"label": label, "acceptance_criterion": criterion})
        if len(options) < 2:
            raise invalid_oracle("insufficient_policy_options", "owner_question requires at least two --policy-option entries")
        record["policy_question"] = {"question": args.policy_question, "options": options}
    elif args.policy_question is not None or args.policy_option:
        raise invalid_oracle("invalid_policy_question", "policy questions and options require owner_question")


def git(root, env, *argv, data=None):
    return subprocess.run(
        ["git", "-C", str(root), "-c", f"core.hooksPath={os.devnull}", *argv],
        env=env, input=data, stdin=subprocess.DEVNULL if data is None else None,
        capture_output=True, shell=False,
    )


def git_error(reason, result, *, state="failed"):
    return ReplayError(reason, os.fsdecode(result.stderr).strip() or reason, state=state)


def git_root(root, env):
    top = git(root, env, "rev-parse", "--show-toplevel")
    if top.returncode == 0:
        return Path(os.fsdecode(top.stdout.removesuffix(b"\n"))).resolve()
    # Do not silently copy a checkout whose Git metadata cannot be opened.
    if (root / ".git").exists() or (root / ".git").is_symlink():
        raise git_error("git_repository_unavailable", top, state="safely_aborted")
    bare = git(root, env, "rev-parse", "--is-bare-repository", "--show-prefix")
    if bare.returncode == 0 and bare.stdout.splitlines() == [b"true"]:
        return root
    return None


def resolve_commit(root, env, ref):
    result = git(root, env, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    if result.returncode:
        raise git_error("invalid_revision", result, state="safely_aborted")
    return result.stdout.decode("ascii").strip()


def diff_path(header, prefix):
    quoted = re.match(rb'"((?:[^"\\]|\\[abfnrtv"\\]|\\[0-3][0-7]{2})*)"', header)
    if quoted:
        path = codecs.escape_decode(quoted[1])[0]
    else:
        path = header.split(b"\t", 1)[0].removesuffix(b"\r")
    return None if path == b"/dev/null" else os.fsdecode(path.removeprefix(prefix))


def diff_headers(data):
    touched, existing, added = set(), set(), Counter()
    old = None
    old_lines = new_lines = 0
    for line in data.split(b"\n"):
        if old_lines or new_lines:
            # Hunk content can itself start with --- or +++.
            old_lines -= line.startswith((b" ", b"-"))
            new_lines -= line.startswith((b" ", b"+"))
            continue
        hunk = re.match(rb"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)
        if hunk:
            old_lines, new_lines = (int(count) if count is not None else 1 for count in hunk.groups())
        if old is not None and line.startswith(b"+++ "):
            before, after = diff_path(old, b"a/"), diff_path(line[4:], b"b/")
            if before is not None:
                touched.add(before)
                existing.add(before)
            if after is not None:
                touched.add(after)
                if before is None:
                    added[after] += 1
        old = line[4:] if line.startswith(b"--- ") else None
    return touched, existing, added


def unsafe_patch_path(path):
    windows = PureWindowsPath(path)
    return not path or bool(windows.anchor) or ".." in windows.parts


def verify_patch_scope(args, record, root, env, temp, patches):
    touched_by_kind, existing_by_kind = {}, {}
    patch_errors = []
    for kind, data in patches.items():
        touched, existing, added = diff_headers(data)
        # Also ask Git which paths it would actually apply, including extended
        # headers (mode changes, renames, etc.) with no unified path lines.
        # An explicit, nonexistent git-dir keeps this independent of cwd's Git prefix.
        for flags in ((), ("--reverse",)):
            result = git(temp, env, "--git-dir", str(temp / "unused.git"),
                         "apply", "--numstat", "-z", *flags, "-", data=data)
            if result.returncode:
                patch_errors.append(git_error(f"{kind}_patch_apply_failed", result))
                break
            paths = Counter(os.fsdecode(line.split(b"\t", 2)[2])
                            for line in result.stdout.split(b"\0") if line)
            touched.update(paths)
            existing.update(paths - added)
        record[kind]["touched_paths"] = sorted(touched)
        touched_by_kind[kind] = touched
        existing_by_kind[kind] = existing

    if any(unsafe_patch_path(path) for paths in touched_by_kind.values() for path in paths):
        raise invalid_oracle("patch_path_traversal_forbidden", "patch paths must be relative and cannot contain '..'")

    def path_key(path):
        return os.path.normcase(os.path.normpath(path))

    variant = {path_key(path) for path in touched_by_kind.get("variant", ())}
    candidate = {path_key(path) for path in touched_by_kind.get("candidate", ())}
    if variant & candidate:
        raise invalid_oracle("candidate_patch_overlaps_variant_paths", "candidate and variant patches overlap")

    allowed = {path_key(path) for path in args.allow_candidate_path if not unsafe_patch_path(path)}
    for path in sorted(existing_by_kind.get("candidate", ())):
        key = path_key(path)
        if key not in allowed and not any(word in key.casefold() for word in ("test", "spec")):
            raise invalid_oracle("candidate_patch_modifies_non_test_file",
                                 f"candidate modifies {path!r}; use --allow-candidate-path to permit it")

    for arg in args.test_cmd:
        path = Path(path_key(arg))
        if path.is_absolute():
            if not path.is_relative_to(root):
                continue
            path = path.relative_to(root)
        if str(path) in variant:
            raise invalid_oracle("variant_patch_modifies_test_suite", f"variant touches test command path {arg!r}")

    if patch_errors:
        raise patch_errors[0]


def safe_output(path, protected, inputs):
    target = path.resolve()
    if any(target.is_relative_to(root) for root in protected):
        raise ValueError("--out must be outside the source repository and its Git directory")
    if any(target == item.resolve() for item in inputs):
        raise ValueError("--out must not overwrite an input file")
    if target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
        raise ValueError("--out must name a regular file without hard links")
    return target


def run_command(argv, scratch, env, args, summary, phase):
    for _ in range(args.repeats):
        start = time.monotonic()
        try:
            with subprocess.Popen(
                argv, cwd=scratch, env=env, shell=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", start_new_session=os.name == "posix",
            ) as proc:
                try:
                    stdout, stderr = proc.communicate(timeout=args.timeout)
                except subprocess.TimeoutExpired:
                    if os.name == "posix" and hasattr(os, "killpg"):
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            proc.kill()
                    else:
                        proc.kill()
                    stdout, stderr = proc.communicate()
                    summary["timed_out"] = 1
                else:
                    summary["exit_codes"].append(proc.returncode)
                    summary["passed" if proc.returncode == 0 else "failed"] += 1
        except OSError as error:
            raise ReplayError(f"{phase}_launch_failed", str(error)) from error
        # communicate() captures separate streams; put failure diagnostics last.
        summary["output_tail"] = (stdout + stderr)[-1024:]
        summary["total"] += 1
        summary["duration_ms"].append(round((time.monotonic() - start) * 1000, 3))
        if summary["timed_out"]:
            break
    summary["consistent"] = not summary["timed_out"] and len(set(summary["exit_codes"])) == 1


def remove_worktree(root, scratch, env):
    result = git(root, env, "worktree", "remove", "--force", str(scratch))
    if result.returncode:
        # A failed add need not have registered anything. Never prune others' worktrees.
        registry = git(root, env, "worktree", "list", "--porcelain", "-z")
        entry = b"worktree " + os.fsencode(scratch)
        if registry.returncode or entry in registry.stdout.split(b"\0"):
            raise git_error("worktree_remove_failed", result)


def run_phase(args, record, root, env, temp, phase, patches, *, candidate):
    scratch = temp / phase
    head = record["revs"]["head"]
    try:
        if head is not None:
            result = git(root, env, "worktree", "add", "--detach", str(scratch), head)
            if result.returncode:
                raise git_error("worktree_add_failed", result)
        else:
            shutil.copytree(temp / "source", scratch, symlinks=True)
            if patches:
                result = git(scratch, env, "init", "-q", "--template=")
                if result.returncode:
                    raise git_error("scratch_git_init_failed", result)

        for kind, data in patches:
            result = git(scratch, env, "apply", "-", data=data)
            if result.returncode:
                raise git_error(f"{kind}_patch_apply_failed", result)
        summary = record["runs"][phase] = empty_run()
        argv = record["candidate"]["cmd"] if candidate else record["test_cmd"]
        run_command(argv, scratch, env, args, summary, phase)
        return summary
    finally:
        if head is not None:
            remove_worktree(root, scratch, env)


def classify(args, record, root, env, temp, patches):
    def phase(name, *kinds, candidate=False):
        selected = [(kind, patches[kind]) for kind in kinds if kind in patches]
        return run_phase(args, record, root, env, temp, name, selected, candidate=candidate)

    def unusable(summary, name):
        if summary["timed_out"]:
            return finish(record, "inconclusive", "partial", f"{name}_timeout", 1)
        if not summary["consistent"]:
            return finish(record, "inconclusive", "partial", f"{name}_flaky", 1)
        if summary["exit_codes"][0] < 0:
            return finish(record, "inconclusive", "partial", f"{name}_terminated_by_signal", 1)
        return None

    head = phase("suite_on_head")
    if (stop := unusable(head, "suite_on_head")) is not None:
        return stop
    if not head["passed"]:
        return finish(record, "inconclusive", "safely_aborted", "baseline_already_red", 1)
    if args.expected_source_kind == "owner_question":
        return finish(record, "unresolved_policy", "completed", "owner_question", 0)

    if "variant" in patches:
        variant = phase("suite_on_variant", "variant")
        if (stop := unusable(variant, "suite_on_variant")) is not None:
            return stop
        if not variant["passed"]:
            return finish(record, "variant_already_caught", "completed", "suite_rejected_variant", 0)

    if record["candidate"]["cmd"] is None:
        return finish(record, "inconclusive", "safely_aborted", "candidate_required", 2)

    candidate_head = phase("candidate_on_head", "candidate", candidate=True)
    if (stop := unusable(candidate_head, "candidate_on_head")) is not None:
        return stop
    if not candidate_head["passed"]:
        if args.expected_source_kind in ("characterization", "owner_question"):
            return finish(record, "invalid_oracle", "safely_aborted",
                          "defect_witness_forbidden_for_characterization_or_owner_question", 2)
        source = record["expected_source"]
        if not (source["ref"] or "").strip() or not source["quote"]:
            raise invalid_oracle("defect_witness_requires_source_ref_and_quote",
                                 "defect_witness requires --expected-source-ref and --expected-source-quote")
        return finish(record, "defect_witness", "completed", "candidate_rejected_head", 0)

    if "variant" not in patches:
        return finish(record, "candidate_non_discriminating", "completed",
                      "candidate_passed_head_without_variant", 0)
    candidate_variant = phase("candidate_on_variant", "variant", "candidate", candidate=True)
    if (stop := unusable(candidate_variant, "candidate_on_variant")) is not None:
        return stop
    if not candidate_variant["passed"]:
        return finish(record, "gap_witness", "completed", "candidate_rejected_variant", 0)
    return finish(record, "candidate_non_discriminating", "completed", "candidate_passed_variant", 0)


def inspect_repository(root, protected):
    # Git variables inherited from a parent command must not redirect scratch
    # operations (including Git commands started by the tests) to another index.
    local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], shell=False)
    env = os.environ.copy()
    for key in local_vars.decode("ascii").splitlines():
        env.pop(key, None)
    toplevel = git_root(root, env) if root.is_dir() else None
    if toplevel is not None:
        if toplevel != root:
            protected.append(toplevel)
        common = git(root, env, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if common.returncode:
            raise git_error("git_repository_unavailable", common, state="safely_aborted")
        protected.append(Path(os.fsdecode(common.stdout.removesuffix(b"\n"))).resolve())
    return env, toplevel


def replay(args, record, root, env, toplevel, protected):
    verify_oracle(args, record)
    if not root.is_dir():
        raise ReplayError("repo_root_missing", f"not a directory: {root}", state="safely_aborted")

    is_git = toplevel is not None
    if is_git and root != toplevel and not args.from_working_tree:
        raise ReplayError("repo_root_not_toplevel",
                          "--repo-root must be the repository toplevel for worktree mode (or pass --from-working-tree)",
                          state="safely_aborted")
    if args.base_ref is not None:
        record["revs"]["base"] = resolve_commit(root, env, args.base_ref) if is_git else args.base_ref
    if is_git and not args.from_working_tree:
        record["revs"]["head"] = resolve_commit(root, env, "HEAD" if args.head_ref is None else args.head_ref)

    patches = {}
    for kind, path in (("variant", args.variant_patch), ("candidate", args.candidate_patch)):
        if path is not None:
            try:
                patches[kind] = read_file(path)
            except OSError as error:
                raise ReplayError(f"{kind}_patch_unreadable", str(error), state="safely_aborted") from error
            record[kind]["patch_sha256"] = hashlib.sha256(patches[kind]).hexdigest()

    # Choose the parent before tempfile can probe an environment-supplied path.
    parent = Path(env.get("TMPDIR") or env.get("TEMP") or env.get("TMP")
                  or ("/tmp" if os.name == "posix" else root.parent)).resolve()
    if any(parent.is_relative_to(path) for path in protected):
        raise ReplayError("unsafe_scratch_directory", "temporary directory must be outside the source repository",
                          state="safely_aborted")
    with tempfile.TemporaryDirectory(prefix="countergreen-replay-", dir=parent) as work:
        temp = Path(work)
        verify_patch_scope(args, record, root, env, temp, patches)
        if record["revs"]["head"] is None:
            shutil.copytree(root, temp / "source", symlinks=True,
                            ignore=shutil.ignore_patterns(".git", "__pycache__"))
        return classify(args, record, root, env, temp, patches)


def main(argv=None):
    args = parse_args(argv)
    record = make_record(args)
    inputs = [p for p in (args.variant_patch, args.candidate_patch, args.expected_source_file) if p is not None]
    out = None
    try:
        root = args.repo_root.resolve()
        protected = [root]
        env, toplevel = inspect_repository(root, protected)
        if args.out is not None:
            try:
                out = safe_output(args.out, protected, inputs)
            except (OSError, ValueError, RuntimeError) as error:
                raise ReplayError("output_write_failed", str(error)) from error
        code = replay(args, record, root, env, toplevel, protected)
    except ReplayError as error:
        record["errors"].append(str(error))
        code = finish(record, error.witness, error.state, error.reason, 2)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        record["errors"].append(str(error) or type(error).__name__)
        code = finish(record, "inconclusive", "failed", "replay_failed", 2)

    if out is not None:
        try:
            if safe_output(args.out, protected, inputs) != out:
                raise ValueError("--out resolved to a different path after replay")
            record["disposition"] = "generated"
            out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            return code
        except (OSError, ValueError, RuntimeError) as error:
            record["errors"].append(str(error))
            code = finish(record, "inconclusive", "failed", "output_write_failed", 2)
            record["disposition"] = "ephemeral"
    print(json.dumps(record, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
