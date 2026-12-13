#!/usr/bin/env python3
"""Convert an explicitly authorized Node test command to flat TAP 14."""

import argparse
import re
import subprocess
import sys


POINT = re.compile(r"(not ok|ok) ([0-9]+) - (.+)")
DIRECTIVE = re.compile(r" # (SKIP|TODO)(?:\s.*)?$", re.I)
PLAN = re.compile(r"1\.\.([0-9]+)(?: # SKIP(?:\s.*)?)?", re.I)
FIELD = re.compile(r"([A-Za-z][A-Za-z_]*):(?: (.*))?")


def command(words):
    if not words or words[0].rsplit("/", 1)[-1] != "node":
        raise ValueError("provide an explicit node --test command after --")
    stop = words.index("--") if "--" in words else len(words)
    if "--test" not in words[1:stop]:
        raise ValueError("provide an explicit node --test command after --")
    test = words.index("--test", 1, stop)
    # A test flag after a script filename is only a script argument to Node.
    prefix = words[1:test]
    if prefix not in ([], ["--test-reporter=tap"], ["--test-reporter", "tap"]):
        raise ValueError("put --test before other Node arguments")
    reporter = False
    for index in range(1, stop):
        arg = words[index]
        if arg == "--test-reporter-destination" or arg.startswith("--test-reporter-destination="):
            raise ValueError("the TAP reporter must write to stdout")
        if arg == "--test-reporter" or arg.startswith("--test-reporter="):
            value = (words[index + 1] if index + 1 < stop else "") if arg == "--test-reporter" else arg[16:]
            if reporter or value != "tap":
                raise ValueError("use only the tap reporter")
            reporter = True
    return words if reporter else [words[0], "--test-reporter=tap", *words[1:]]


def scalar(value):
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def diagnostics(lines, index, indent):
    pad = " " * indent
    fields = {}
    if index == len(lines) or lines[index] != pad + "---":
        return fields, index
    index += 1
    while index < len(lines):
        line = lines[index]
        index += 1
        if line == pad + "...":
            return fields, index
        if not line.startswith(pad) and line.strip():
            break
        if match := FIELD.fullmatch(line[indent:]):
            key, value = match[1], match[2] or ""
            if key == "error" and value.startswith(("|", ">")):
                body = []
                while index < len(lines):
                    content = lines[index]
                    if content.strip() and not content.startswith(pad + " "):
                        break
                    body.append(content.strip())
                    index += 1
                fields[key] = " ".join(body)
            else:
                fields[key] = scalar(value)
    raise ValueError("truncated Node diagnostic")


def is_assertion(fields):
    return (fields.get("failureType") == "testCodeFailure"
            and fields.get("code") == "ERR_ASSERTION"
            and fields.get("name") == "AssertionError")


def parse_level(lines, index, indent=0, parents=()):
    leaves = []
    number = 0
    plan = None
    pending = None
    pad = " " * indent
    while index < len(lines):
        raw = lines[index]
        if not raw.strip():
            index += 1
            continue
        if not raw.startswith(pad):
            break
        line = raw[indent:]
        if line.startswith(" "):
            if pending is None or pending[1] is not None:
                raise ValueError("unexpected nested Node TAP")
            name, _ = pending
            children, index = parse_level(lines, index, indent + 4, (*parents, name))
            pending = name, children
            continue
        index += 1
        if line.startswith("# Subtest: "):
            if pending is not None or plan is not None:
                raise ValueError("missing Node subtest result")
            pending = line.removeprefix("# Subtest: "), None
        elif line.startswith("#"):
            if "generated asynchronous activity" in line:
                raise ValueError("Node asynchronous activity after a test")
        elif match := PLAN.fullmatch(line):
            if plan is not None or pending is not None:
                raise ValueError("invalid Node TAP plan")
            plan = int(match[1])
        elif match := POINT.fullmatch(line):
            number += 1
            if number != int(match[2]) or plan is not None:
                raise ValueError("unexpected Node TAP point number")
            failed = match[1] == "not ok"
            tail = match[3]
            directive = DIRECTIVE.search(tail)
            name = tail[:directive.start()] if directive else tail
            skip = directive is not None
            if pending is not None and pending[0] != name:
                raise ValueError("Node TAP subtest name mismatch")
            children = pending[1] if pending else None
            pending = None
            fields, index = diagnostics(lines, index, indent + 2)
            test_id = " > ".join((*parents, name))
            own_assertion = failed and is_assertion(fields)
            if children is not None:
                child_failed = any(status == "fail" for _, status, _ in children)
                if failed and not own_assertion and (
                    fields.get("failureType") != "subtestsFailed" or not child_failed
                ):
                    raise ValueError("Node test parent failed outside its subtests")
                if child_failed and not failed and not skip:
                    raise ValueError("Node parent disagrees with its subtests")
                leaves.extend((test_id, "skip" if skip else status, message)
                              for test_id, status, message in children)
                if own_assertion:
                    leaves.append((test_id, "skip" if skip else "fail", fields.get("error", "")))
            else:
                if failed and not own_assertion:
                    raise ValueError("Node test execution failed outside an assertion")
                if failed or fields.get("type") != "suite":
                    leaves.append((test_id, "skip" if skip else "fail" if failed else "pass",
                                   fields.get("error", "")))
        else:
            raise ValueError("unexpected Node TAP content")
    if pending is not None or plan != number:
        raise ValueError("missing or truncated Node TAP plan")
    return leaves, index


def emit(points):
    print(f"1..{len(points)}")
    for index, (name, status, message) in enumerate(points, 1):
        name = " ".join(name.split())
        name = re.sub(r"(?<!\\)#", r"\\#", name)
        prefix = "not ok" if status == "fail" else "ok"
        directive = " # SKIP" if status == "skip" else ""
        print(f"{prefix} {index} - {name}{directive}")
        if status == "fail" and message:
            summary = " ".join(message.split())[:300]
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
    parser = argparse.ArgumentParser(description=__doc__, usage="%(prog)s -- <node --test argv...>")
    if argv in (["-h"], ["--help"]):
        parser.print_help()
        return 0
    try:
        if argv[:1] != ["--"]:
            raise ValueError("the -- separator is required")
        authorized = command(argv[1:])
    except ValueError as error:
        parser.error(str(error))
    print("TAP version 14")
    try:
        child = subprocess.run(authorized, shell=False, capture_output=True, text=True, errors="replace")
    except OSError:
        return bail("node launch failed (code=127)", 127)
    code = child.returncode
    if code in (126, 127) or code < 0:
        return bail(f"node launch failed (code={code})", code, child.stderr)
    try:
        lines = child.stdout.splitlines()
        if not lines or lines[0] not in ("TAP version 13", "TAP version 14"):
            raise ValueError("missing Node TAP version")
        points, _ = parse_level(lines, 1)
        if bool(code) != any(status == "fail" for _, status, _ in points):
            raise ValueError("Node exit and TAP result disagree")
    except (ValueError, RecursionError) as error:
        return bail(str(error), code, child.stderr or child.stdout)
    emit(points)
    return code


if __name__ == "__main__":
    sys.exit(main())
