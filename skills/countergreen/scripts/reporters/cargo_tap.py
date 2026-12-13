#!/usr/bin/env python3
"""Convert an explicitly authorized Cargo test command to flat TAP 14."""

import argparse
from collections import Counter
import re
import subprocess
import sys


HEADER = re.compile(r"running ([0-9]+) tests?")
POINT = re.compile(r"test (.+?) \.\.\. (ok|FAILED|ignored)(?:, .+)?")
SUMMARY = re.compile(
    r"test result: (ok|FAILED)\. ([0-9]+) passed; ([0-9]+) failed; ([0-9]+) ignored;.*"
)
FAILURE = re.compile(r"---- (.+) (?:stdout|stderr) ----")
PANIC = re.compile(r"thread .+ panicked at .*")
BUILD_ERROR = re.compile(
    r"error\[E|could not compile|error: aborting due to|"
    r"error: failed to run custom build command|linking with .* failed|"
    r"process didn't exit successfully|could not execute process"
)


def command(args):
    words = args
    if words and words[0] == "env":
        words = words[1:]
        while words:
            arg = words[0]
            if arg == "--":
                words = words[1:]
                break
            if arg in ("-u", "--unset") and len(words) >= 2:
                words = words[2:]
            elif (arg in ("-i", "--ignore-environment") or arg.startswith("--unset=")
                  or re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*=.*", arg, re.S)):
                words = words[1:]
            else:
                break
    if not words or words[0].rsplit("/", 1)[-1] != "cargo":
        return False
    subcommand = words[2:3] if words[1:2] and words[1].startswith("+") else words[1:2]
    return subcommand == ["test"]


def parse(output):
    points = []
    diagnostics = {}
    count = None
    completed = 0
    block = []
    failure = None
    for raw in output.splitlines():
        line = raw.strip()
        if match := HEADER.fullmatch(line):
            if count is not None:
                raise ValueError("unfinished test binary")
            count, block, failure, diagnostics = int(match[1]), [], None, {}
        elif match := SUMMARY.fullmatch(line):
            totals = tuple(map(int, match.groups()[1:]))
            actual = Counter(status for _, status in block)
            if (count != len(block) or totals != tuple(actual[key] for key in ("ok", "FAILED", "ignored"))
                    or (match[1] == "FAILED") != bool(actual["FAILED"])):
                raise ValueError("test summary does not match test points")
            points.extend((name, status, failure_summary(diagnostics.get(name, [])))
                          for name, status in block)
            completed += 1
            count = None
        elif count is not None:
            if match := FAILURE.fullmatch(line):
                failure = match[1]
            elif line == "failures:":
                failure = None
            elif failure is not None and line:
                diagnostics.setdefault(failure, []).append(line)
            elif match := POINT.fullmatch(line):
                block.append(match.groups())
    if not completed or count is not None:
        raise ValueError("missing or incomplete test harness")
    return points


def failure_summary(lines):
    panic_message = ""
    for index, line in enumerate(lines):
        if line.startswith("assertion"):
            return line
        if not panic_message and PANIC.fullmatch(line) and index + 1 < len(lines):
            panic_message = lines[index + 1]
    return panic_message or next((line for line in lines if not PANIC.fullmatch(line)), "")


def emit(points):
    print(f"1..{len(points)}")
    for index, (name, status, message) in enumerate(points, 1):
        name = " ".join(name.split()).replace("#", r"\#")
        prefix = "not ok" if status == "FAILED" else "ok"
        directive = " # SKIP" if status == "ignored" else ""
        print(f"{prefix} {index} - {name}{directive}")
        if status == "FAILED":
            summary = " ".join((message or f"test failed: {name}").split())[:300]
            # The consumer captures only a YAML message scalar, not comment lines.
            print(f"  # {summary}\n  ---\n  message: '{summary.replace(chr(39), chr(39) * 2)}'\n  ...")


def bail(reason, code, detail=""):
    if detail:
        lines = [line.rstrip() for line in detail.splitlines() if line.strip()][-15:]
        if lines:
            snippet = "\n".join(lines)[-900:]
            print(snippet, file=sys.stderr)
    print(f"Bail out! {reason}")
    return code if code > 0 else 128 - code if code < 0 else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__, usage="%(prog)s -- <cargo test argv...>")
    if argv in (["-h"], ["--help"]):
        parser.print_help()
        return 0
    if argv[:1] != ["--"] or not command(argv[1:]):
        parser.error("provide an explicit cargo test command after --")
    print("TAP version 14")
    try:
        child = subprocess.run(
            argv[1:], shell=False, capture_output=True, text=True, errors="replace", timeout=600,
        )
    except OSError:
        return bail("cargo launch failed (code=127)", 127)
    except subprocess.TimeoutExpired:
        return bail("cargo launch failed (code=124)", 124)
    code = child.returncode
    if code in (126, 127) or code < 0:
        return bail(f"cargo launch failed (code={code})", code, child.stderr)
    output = child.stdout + "\n" + child.stderr
    if BUILD_ERROR.search(output):
        return bail("cargo build or test harness error", code, child.stderr or child.stdout)
    try:
        points = parse(output)
    except ValueError:
        return bail("cargo build or test harness error", code, child.stderr or child.stdout)
    if not any(status != "ignored" for _, status, _ in points):
        return bail("zero tests executed", code, child.stderr or child.stdout)
    if bool(code) != any(status == "FAILED" for _, status, _ in points):
        return bail("cargo build or test harness error", code, child.stderr or child.stdout)
    emit(points)
    return code


if __name__ == "__main__":
    sys.exit(main())
