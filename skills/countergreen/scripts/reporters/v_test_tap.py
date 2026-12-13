#!/usr/bin/env python3
"""Convert an explicitly authorized V test command to flat TAP 14.

Runs each targeted `*_test.v` file via `v ... -stats run <file>` and strictly
separates genuine assertion failures (`<file>:<line>: fn ...` + `> assert`)
from propagated errors (`failed propagation with error:`), panics, compile/C
errors, and incomplete summaries (which mirror bounded diagnostics to stderr
and emit `Bail out!` so Countergreen classifies them as ERROR, never
ASSERT_FAIL).
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
HEADER = re.compile(r"running tests in:\s*(.+)")
POINT = re.compile(
    r"(OK|FAIL)\s+\[([0-9]+)/([0-9]+)\]\s+[0-9.]+\s+ms\s+([0-9]+)\s+asserts?\s+\|\s+([^\s()]+)\(\)"
)
SUMMARY = re.compile(
    r'Summary for running V tests in "([^"]+)": (?:([0-9]+) failed, )?([0-9]+) passed, ([0-9]+) total\.\s+Elapsed time:.*'
)
ASSERT_HEADER = re.compile(r"(.+:[0-9]+):\s*fn\s+(\S+)")
ASSERT_LINE = re.compile(r">\s+(assert\b.*)")
PROPAGATED_ERROR = re.compile(r".+:[0-9]+:\s*fn\s+(\S+)\s+failed propagation with error:\s*(.*)")
FLAGS_WITH_VALUE = frozenset({
    "-cc", "-cflags", "-ldflags", "-d", "-gc", "-o", "-os", "-arch",
    "-path", "-test-runner", "-autofree-engine", "-run-only", "-exclude",
})


def strip_ansi(text):
    return ANSI.sub("", text)


def parse_command(args):
    words = list(args)
    env_overrides = {}
    if words and Path(words[0]).name == "env":
        words = words[1:]
        while words:
            arg = words[0]
            if arg == "--":
                words = words[1:]
                break
            if arg in ("-u", "--unset") and len(words) >= 2:
                words = words[2:]
            elif arg in ("-i", "--ignore-environment") or arg.startswith("--unset="):
                words = words[1:]
            elif re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", arg, re.S):
                key, _, val = arg.partition("=")
                env_overrides[key] = val
                words = words[1:]
            else:
                break
    if not words or Path(words[0]).name not in ("v", "v.exe"):
        raise ValueError("expected a V executable (v)")
    v_exe = words[0]
    flags = []
    index = 1
    while index < len(words):
        tok = words[index]
        if tok in ("test", "run"):
            break
        if tok == "-stats":
            index += 1
            continue
        flags.append(tok)
        if tok in FLAGS_WITH_VALUE:
            if index + 1 >= len(words):
                raise ValueError(f"missing value for {tok}")
            flags.append(words[index + 1])
            index += 2
        else:
            index += 1
    if index >= len(words) or words[index] not in ("test", "run"):
        raise ValueError("provide `v ... test <paths...>` or `v ... run <file_test.v>`")
    subcmd = words[index]
    targets = words[index + 1:]
    if not targets:
        raise ValueError(f"v {subcmd} requires at least one file or directory target")
    if subcmd == "run" and len(targets) != 1:
        raise ValueError("v run expects a single *_test.v file target")
    return v_exe, flags, subcmd, targets, env_overrides


def discover_tests(targets, subcmd):
    cwd = Path.cwd().resolve()
    discovered = []
    seen = set()
    for raw in targets:
        p = Path(raw)
        if p.is_absolute():
            raise ValueError(f"test target must be repo-relative: {raw!r}")
        resolved = (cwd / p).resolve()
        if not resolved.is_relative_to(cwd):
            raise ValueError(f"test target escapes working directory: {raw!r}")
        if resolved.is_file():
            if not resolved.name.endswith("_test.v"):
                raise ValueError(f"expected *_test.v file, got {raw!r}")
            rel = resolved.relative_to(cwd).as_posix()
            if rel not in seen:
                seen.add(rel)
                discovered.append(rel)
        elif resolved.is_dir():
            if subcmd == "run":
                raise ValueError(f"v run requires a file, not directory {raw!r}")
            for child in sorted(resolved.rglob("*_test.v")):
                if child.is_file() and not child.is_symlink():
                    rel = child.relative_to(cwd).as_posix()
                    if rel not in seen:
                        seen.add(rel)
                        discovered.append(rel)
        else:
            raise ValueError(f"test target not found: {raw!r}")
    if not discovered:
        raise ValueError("no *_test.v files matched")
    return discovered


def parse_stderr_diagnostics(stderr_text):
    lines = strip_ansi(stderr_text).splitlines()
    prop_errors = []
    assert_blocks = []
    for idx, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        if "V panic:" in line:
            raise ValueError(f"V runtime panic: {line}")
        if match := PROPAGATED_ERROR.fullmatch(line):
            prop_errors.append(f"{match[1]}: {match[2]}")
            continue
        if match := ASSERT_HEADER.fullmatch(line):
            loc, fn_name = match.groups()
            if idx + 1 < len(lines):
                next_match = ASSERT_LINE.fullmatch(lines[idx + 1].strip())
                if next_match:
                    assert_blocks.append((fn_name, f"{loc}: {next_match[1]}"))
    return prop_errors, assert_blocks


def parse_v_stats(relpath, stdout_text, stderr_text, exit_code):
    clean_out = strip_ansi(stdout_text)
    if "V panic:" in clean_out:
        raise ValueError(f"{relpath}: V runtime panic")
    prop_errors, assert_blocks = parse_stderr_diagnostics(stderr_text)
    if prop_errors:
        raise ValueError(f"{relpath}: propagated error ({prop_errors[0]})")

    saw_header = False
    expected_total = None
    summary = None
    points = []
    for raw in clean_out.splitlines():
        line = raw.strip()
        if not line:
            continue
        if not saw_header:
            if HEADER.fullmatch(line):
                saw_header = True
            continue
        if match := POINT.fullmatch(line):
            status_word, raw_idx, raw_total, _asserts, raw_name = match.groups()
            idx_num, total_num = int(raw_idx), int(raw_total)
            if expected_total is None:
                expected_total = total_num
            elif total_num != expected_total:
                raise ValueError(f"{relpath}: inconsistent V test total ({total_num} != {expected_total})")
            if idx_num != len(points) + 1:
                raise ValueError(f"{relpath}: out-of-order V test index {idx_num}")
            fn_name = raw_name[5:] if raw_name.startswith("main.") else raw_name
            points.append((f"{relpath}::{fn_name}", "fail" if status_word == "FAIL" else "pass", fn_name))
        elif match := SUMMARY.fullmatch(line):
            sum_file, raw_failed, raw_passed, raw_total = match.groups()
            summary = (sum_file, int(raw_failed or 0), int(raw_passed), int(raw_total))

    if not saw_header or summary is None or expected_total is None or expected_total < 1:
        raise ValueError(f"{relpath}: incomplete or missing V -stats output (exit={exit_code})")
    sum_file, sum_failed, sum_passed, sum_total = summary
    if sum_file != Path(relpath).name:
        raise ValueError(f"{relpath}: summary file mismatch ({sum_file!r})")
    if sum_total != expected_total or len(points) != sum_total or sum_failed + sum_passed != sum_total:
        raise ValueError(f"{relpath}: V -stats count mismatch (observed={len(points)}, total={sum_total})")

    failed_indices = [i for i, (_, status, _) in enumerate(points) if status == "fail"]
    if len(failed_indices) != sum_failed:
        raise ValueError(f"{relpath}: failed count mismatch ({len(failed_indices)} != {sum_failed})")
    if bool(exit_code) != (sum_failed > 0):
        raise ValueError(f"{relpath}: exit code ({exit_code}) disagrees with V -stats results")
    if sum_failed > 0 and len(assert_blocks) < sum_failed:
        raise ValueError(f"{relpath}: failed test without recorded assertion diagnostic")

    messages = [msg for _, msg in assert_blocks]
    by_fn = {}
    for fn_name, msg in assert_blocks:
        by_fn.setdefault(fn_name, msg)

    rendered = []
    msg_cursor = 0
    for test_id, status, fn_name in points:
        if status == "fail":
            msg = by_fn.get(fn_name)
            if not msg and msg_cursor < len(messages):
                msg = messages[msg_cursor]
            msg_cursor += 1
            rendered.append((test_id, "fail", msg or f"assertion failed: {test_id}"))
        else:
            rendered.append((test_id, "pass", ""))
    return rendered


def bail(reason, code, detail=""):
    if detail:
        lines = [line.rstrip() for line in strip_ansi(detail).splitlines() if line.strip()][-15:]
        if lines:
            print("\n".join(lines)[-900:], file=sys.stderr)
    print(f"Bail out! {reason}")
    return code if code > 0 else 128 - code if code < 0 else 1


def emit(points):
    print(f"1..{len(points)}")
    for index, (name, status, message) in enumerate(points, 1):
        clean_name = " ".join(name.split()).replace("#", r"\#")
        prefix = "not ok" if status == "fail" else "ok"
        print(f"{prefix} {index} - {clean_name}")
        if status == "fail":
            summary = " ".join((message or f"assertion failed: {clean_name}").split())[:300]
            print(f"  # {summary}\n  ---\n  message: '{summary.replace(chr(39), chr(39) * 2)}'\n  ...")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        description=__doc__, usage="%(prog)s -- <v [flags...] test <paths...>>"
    )
    if argv in (["-h"], ["--help"]):
        parser.print_help()
        return 0
    try:
        if argv[:1] != ["--"]:
            raise ValueError("the -- separator is required")
        v_exe, flags, subcmd, targets, env_overrides = parse_command(argv[1:])
        files = discover_tests(targets, subcmd)
    except ValueError as error:
        parser.error(str(error))

    print("TAP version 14")
    all_points = []
    any_fail = False
    run_env = {
        **os.environ,
        "NO_COLOR": "1",
        "TERM": "dumb",
        "V_C_ERROR_BUG_REPORT_DISABLED": "1",
        **env_overrides,
    }
    for relpath in files:
        cmd = [v_exe, *flags, "-stats", "run", relpath]
        try:
            child = subprocess.run(
                cmd, shell=False, env=run_env, capture_output=True, text=True,
                errors="replace", timeout=600,
            )
        except OSError:
            return bail(f"v launch failed on {relpath} (code=127)", 127)
        except subprocess.TimeoutExpired:
            return bail(f"v test timed out on {relpath}", 124)
        code = child.returncode
        if code in (126, 127) or code < 0:
            return bail(
                f"v launch or signal failure on {relpath} (code={code})",
                code,
                child.stderr or child.stdout,
            )
        try:
            points = parse_v_stats(relpath, child.stdout, child.stderr, code)
        except ValueError as error:
            detail = child.stderr.strip() or child.stdout.strip()
            return bail(str(error), code if code else 1, detail)
        if any(status == "fail" for _, status, _ in points):
            any_fail = True
        all_points.extend(points)

    if not all_points:
        return bail("zero V tests executed", 1)
    emit(all_points)
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main())
