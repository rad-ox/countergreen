#!/usr/bin/env python3
"""Filter a Stryker mutation report and verify its checked inputs."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


HUNK = re.compile(r"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?: .*)?")
SHA256 = re.compile(r"[0-9a-fA-F]{64}")
ACTIONABLE = {"Survived", "NoCoverage"}


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return number


def revision(value):
    if not re.fullmatch(r"[0-9a-fA-F]{4,64}", value):
        raise argparse.ArgumentTypeError("must be a hexadecimal commit SHA")
    return value


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--diff", type=Path)
    parser.add_argument("--lines", action="append", default=[])
    parser.add_argument("--report-rev", type=revision)
    parser.add_argument("--test-files", action="append", default=[])
    parser.add_argument("--expected-test-sha256", action="append", default=[])
    parser.add_argument("--test-manifest", type=Path)
    parser.add_argument("--allow-stale", action="store_true")
    parser.add_argument("--context-lines", type=nonnegative, default=2)
    parser.add_argument("--out", type=Path)
    return parser.parse_args(argv)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def load_json(data):
    return json.loads(data, object_pairs_hook=unique_object, parse_constant=invalid_constant)


def read_file(path):
    if not path.is_file():
        raise OSError(f"not a regular file or missing: {path}")
    return path.read_bytes()


def relative_path(root, value, *, relative_only=False):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError(f"invalid repository path: {value!r}")
    path = Path(value.replace("\\", "/"))
    try:
        if path.is_absolute():
            if relative_only:
                raise ValueError
            path = path.relative_to(root)
        elif re.match(r"^[A-Za-z]:/", value.replace("\\", "/")):
            raise ValueError
        parts = []
        for part in path.parts:
            if part == "..":
                parts.pop()
            else:
                parts.append(part)
        if not parts:
            raise ValueError
        resolved = (root / path).resolve()
        resolved.relative_to(root)
        if resolved != root.joinpath(*parts).resolve():
            raise ValueError
    except (ValueError, IndexError):
        raise ValueError(f"invalid or out-of-root repository path: {value!r}") from None
    return Path(*parts).as_posix()


def diff_path(value):
    if not value.startswith('"'):
        return value.split("\t", 1)[0]
    # Git quotes paths containing special bytes (including UTF-8 octal escapes).
    match = re.fullmatch(r'"((?:[^"\\]|\\[0-7]{3}|\\["\\abfnrtv])*)"(?:\t.*)?', value)
    if not match:
        raise ValueError("invalid quoted path in diff")
    decoded = bytearray()
    escapes = dict(zip('\"\\abfnrtv', b'\"\\\a\b\f\n\r\t\v', strict=True))
    for token in re.findall(r"\\[0-7]{3}|\\.|[^\\]", match[1]):
        if not token.startswith("\\"):
            decoded.extend(token.encode("utf-8"))
        elif len(token) == 4:
            decoded.append(int(token[1:], 8))
        else:
            decoded.append(escapes[token[1]])
    return decoded.decode("utf-8")


def diff_ranges(root, text):
    changes = {}
    destination = None
    have_destination = False
    old_left = new_left = line_on_disk = 0
    for number, line in enumerate(text.split("\n"), 1):
        line = line.removesuffix("\r")
        if line == r"\ No newline at end of file":
            continue
        if old_left or new_left:
            mark = line[:1]
            old_left -= mark in (" ", "-")
            new_left -= mark in (" ", "+")
            if mark not in (" ", "-", "+") or min(old_left, new_left) < 0:
                raise ValueError(f"invalid diff hunk body at line {number}")
            if mark == "+" and destination is not None:
                intervals = changes.setdefault(destination, [])
                if intervals and intervals[-1][1] == line_on_disk - 1:
                    intervals[-1] = (intervals[-1][0], line_on_disk)
                else:
                    intervals.append((line_on_disk, line_on_disk))
            line_on_disk += mark != "-"
        elif line.startswith("+++ "):
            name = diff_path(line[4:])
            if name == "/dev/null":
                destination = None
            elif name.startswith("b/"):
                destination = relative_path(root, name[2:], relative_only=True)
            else:
                raise ValueError(f"expected a b/ destination at diff line {number}")
            have_destination = True
        elif line.startswith("@@"):
            match = HUNK.fullmatch(line)
            if not have_destination or not match:
                raise ValueError(f"invalid diff hunk header at line {number}")
            old_start, old_count, new_start, new_count = match.groups()
            old_left = int(old_count) if old_count is not None else 1
            new_left = int(new_count) if new_count is not None else 1
            line_on_disk = int(new_start)
            if (old_left and int(old_start) == 0) or (new_left and line_on_disk == 0):
                raise ValueError(f"invalid diff hunk range at line {number}")
            if destination is None and new_left:
                raise ValueError(f"unexpected new lines for a deleted file at diff line {number}")
            if destination is not None and old_left and not new_left:
                # Anchor deletions to their neighboring lines in the head file.
                changes.setdefault(destination, []).append(
                    (max(1, line_on_disk), max(1, line_on_disk + 1))
                )
        elif line.startswith(("diff --git ", "--- ")):
            have_destination = False
        elif line and not line.startswith((
            "index ", "new file mode ", "deleted file mode ", "old mode ", "new mode ",
            "similarity index ", "dissimilarity index ", "rename from ", "rename to ",
            "copy from ", "copy to ", "Binary files ",
        )):
            raise ValueError(f"unrecognized unified diff line {number}")
    if old_left or new_left:
        raise ValueError("truncated diff hunk")
    return changes


def selected_ranges(root, args):
    if args.diff is None and not args.lines:
        return None
    ranges = diff_ranges(root, read_file(args.diff).decode("utf-8")) if args.diff else {}
    for spec in args.lines:
        path, sep, values = spec.rpartition(":")
        if not sep or not re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*(?:,[1-9][0-9]*-[1-9][0-9]*)*", values):
            raise ValueError(f"invalid --lines specification: {spec!r}")
        path = relative_path(root, path, relative_only=True)
        intervals = sorted(tuple(map(int, item.split("-"))) for item in values.split(","))
        previous_end = 0
        for start, end in intervals:
            if start > end or start <= previous_end:
                raise ValueError(f"invalid or overlapping --lines ranges: {spec!r}")
            previous_end = end
        ranges.setdefault(path, []).extend(intervals)
    return ranges


def expected_hashes(root, args, inputs):
    expected = {}

    def add(path, digest, *, relative_only=False):
        path = relative_path(root, path, relative_only=relative_only)
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError(f"invalid SHA-256 for test file: {path}")
        if path in expected and expected[path] != digest.lower():
            raise ValueError(f"conflicting expected hashes for test file: {path}")
        expected[path] = digest.lower()
        inputs.append(root / path)

    if args.test_manifest is not None:
        manifest = load_json(read_file(args.test_manifest))
        if not isinstance(manifest, dict):
            raise ValueError("test manifest must be an object mapping paths to SHA-256 hashes")
        for path, digest in manifest.items():
            add(path, digest, relative_only=True)
    for pair in args.expected_test_sha256:
        path, _, digest = pair.rpartition("=")
        add(path, digest)
    for value in args.test_files:
        path = relative_path(root, value)
        inputs.append(root / path)
        if path not in expected:
            raise ValueError(f"missing expected SHA-256 for test file: {path}")
    return expected


def head_revision(root):
    command = ["git", "-C", str(root), "rev-parse"]
    try:
        checkout = subprocess.run(
            [*command, "--show-toplevel"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if checkout.returncode:
            return None
        result = subprocess.run([*command, "HEAD"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    head = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", head):
        return None
    return head


def string_field(obj, key):
    value = obj.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def mutant_fields(file, obj):
    if not isinstance(obj, dict):
        raise ValueError(f"mutant in {file} must be an object")
    location = obj.get("location")
    positions = []
    for edge in ("start", "end"):
        point = location.get(edge) if isinstance(location, dict) else None
        line = point.get("line") if isinstance(point, dict) else None
        if type(line) is not int or line < 1:
            raise ValueError(f"invalid mutant {edge} line in {file}")
        column = point.get("column")
        if type(column) is not int or column < 1:
            raise ValueError(f"invalid mutant {edge} column in {file}")
        positions.append((line, column))
    start, end = positions
    if end < start:
        raise ValueError(f"mutant end position precedes start in {file}")
    mutant = {
        "id": string_field(obj, "id"), "file": file,
        "mutator": string_field(obj, "mutatorName"), "status": string_field(obj, "status"),
        "start_line": start[0], "end_line": end[0],
        "replacement": string_field(obj, "replacement") if "replacement" in obj else None,
    }
    # Stryker's end position is exclusive. Keep its reported line in the record,
    # but do not select an untouched next line when the end is at column one.
    return mutant, max(start[0], end[0] - (end[1] == 1))


def parse_report(root, args, record, inputs):
    data = read_file(args.report)
    record["report_sha256"] = hashlib.sha256(data).hexdigest()
    report = load_json(data)
    if not isinstance(report, dict):
        raise ValueError("report must be a JSON object")
    version = string_field(report, "schemaVersion")
    record["schema_version_detected"] = version
    match = re.fullmatch(r"([12])(?:\.(?:0|[1-9][0-9]*)){0,2}", version)
    if not match:
        raise ValueError(f"unsupported Stryker schemaVersion: {version!r}")
    record["schema_version_detected"] = f"{match[1]}.x"
    if not isinstance(report.get("files"), dict):
        raise ValueError("report files must be an object")
    files = {}
    for name, entry in report["files"].items():
        path = relative_path(root, name)
        inputs.append(root / path)
        if path in files:
            raise ValueError(f"duplicate normalized report path: {path}")
        if not isinstance(entry, dict) or not isinstance(entry.get("mutants"), list):
            raise ValueError(f"report file must be an object with a mutants list: {path}")
        source = string_field(entry, "source").encode("utf-8")
        files[path] = (source, [mutant_fields(path, mutant) for mutant in entry["mutants"]])
    return files


def count_status(counts, status):
    counts["total"] += 1
    by_status = counts["by_status"]
    by_status[status] = by_status.get(status, 0) + 1


def checked_bytes(path, label, reasons):
    try:
        return read_file(path)
    except OSError:
        reasons.append(f"{label} missing or unreadable")
        return None


def triage(args, record, inputs):
    root = args.repo_root.resolve()
    if not root.is_dir():
        raise ValueError("--repo-root must be an existing directory")
    files = parse_report(root, args, record, inputs)
    ranges = selected_ranges(root, args)
    test_hashes = expected_hashes(root, args, inputs)
    head = record["repo_rev"] = head_revision(root)
    reasons = record["staleness_reasons"]
    provenance = record["provenance"]
    if ranges is not None:
        provenance["scope_files_missing_from_report"] = sorted(ranges.keys() - files.keys())
    if args.report_rev is not None:
        if head is None:
            reasons.append("report_rev_unverifiable_no_git")
        else:
            provenance["revision_checked"] = True
            if args.report_rev.lower() != head:
                reasons.append("report revision does not match Git HEAD")
    for path, digest in sorted(test_hashes.items()):
        data = checked_bytes(root / path, f"test file {path}", reasons)
        if data is not None:
            provenance["test_files_checked"] += 1
            if hashlib.sha256(data).hexdigest() != digest:
                reasons.append(f"test file {path} SHA-256 mismatch")

    for path, (source, mutants) in sorted(files.items()):
        in_scope = ranges is None or path in ranges
        if in_scope:
            provenance["sources_checked"] += 1
            data = checked_bytes(root / path, f"source file {path}", reasons)
            if data is not None and data != source:
                reasons.append(f"source file {path} differs from report")
            source_lines = source.decode("utf-8").splitlines()
        for mutant, last_touched in mutants:
            status = mutant["status"]
            count_status(record["raw_counts"], status)
            if not in_scope:
                continue
            start = mutant["start_line"]
            if ranges is not None and not any(
                start <= high and low <= last_touched for low, high in ranges[path]
            ):
                continue
            first = max(1, start - args.context_lines)
            last = min(len(source_lines), last_touched + args.context_lines)
            mutant["snippet"] = "\n".join(f"{line}: {source_lines[line - 1]}" for line in range(first, last + 1))
            count_status(record["filtered_counts"], status)
            record["mutants"].append(mutant)

    record["mutants"].sort(key=lambda m: (m["file"], m["start_line"], m["end_line"], m["id"]))
    stale = record["stale"] = bool(reasons)
    # Missing evidence is diagnostic, not stale evidence.
    sources_checked = provenance["sources_checked"]
    tests_checked = provenance["test_files_checked"]
    if ranges is not None and not sources_checked:
        reasons.append("diff_files_not_present_in_report")
    if not stale and sources_checked and not tests_checked:
        reasons.append("test_suite_provenance_unverified")
    usable = record["usable_for_pr"] = not stale and sources_checked > 0 and tests_checked > 0
    for mutant in record["mutants"]:
        mutant["stale"] = stale
        mutant["actionable"] = usable and mutant["status"] in ACTIONABLE
        record["filtered_counts"]["actionable"] += mutant["actionable"]
    if stale:
        record["completion_state"] = "partial" if args.allow_stale else "safely_aborted"
        return 0 if args.allow_stale else 2
    record["completion_state"] = "completed" if usable else "partial"
    return 0


def fail(record, error):
    record["completion_state"] = "failed"
    record["usable_for_pr"] = False
    for mutant in record["mutants"]:
        mutant["actionable"] = False
    record["filtered_counts"]["actionable"] = 0
    record["errors"].append(str(error))


def write_record(path, record, inputs):
    target = path.resolve()
    for item in inputs:
        if target == item.resolve() or (target.exists() and item.exists() and target.samefile(item)):
            raise ValueError("--out must not overwrite an input file")
    if target.exists() and not target.is_file():
        raise ValueError("--out must name a regular file")
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    args = parse_args(argv)
    record = {
        "schema": "countergreen.record/1", "record_kind": "stryker_triage",
        "completion_state": "failed", "owner_decision": None,
        "disposition": "generated" if args.out is not None else "ephemeral",
        "errors": [], "report_path": str(args.report), "report_sha256": "",
        "schema_version_detected": "", "repo_rev": None, "report_rev": args.report_rev,
        "usable_for_pr": False, "stale": False, "staleness_reasons": [],
        "provenance": {
            "sources_checked": 0, "test_files_checked": 0, "revision_checked": False,
            "scope_files_missing_from_report": [],
        },
        "raw_counts": {"total": 0, "by_status": {}},
        "filtered_counts": {"total": 0, "actionable": 0, "by_status": {}},
        "mutants": [],
    }
    inputs = [p for p in (args.report, args.diff, args.test_manifest) if p is not None]
    try:
        code = triage(args, record, inputs)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        fail(record, error)
        code = 2
    if args.out is not None:
        try:
            write_record(args.out, record, inputs)
            return code
        except (ValueError, OSError, RuntimeError) as error:
            fail(record, error)
            record["disposition"] = "ephemeral"
            code = 2
    print(json.dumps(record, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
