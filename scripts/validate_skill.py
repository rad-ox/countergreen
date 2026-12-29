#!/usr/bin/env python3
"""Validate a trusted local COUNTERGREEN package, including executing its scripts with --help."""

import argparse
import ast
from itertools import pairwise
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote


NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VOCABULARY = (
    "completed", "partial", "failed", "safely_aborted", "owner_decision", "witness_class",
    "gap_witness", "defect_witness", "unresolved_policy", "variant_already_caught",
    "candidate_non_discriminating", "invalid_oracle", "inconclusive",
)
SCRIPTS = ("stryker_triage.py", "budget_select.py", "replay_witness.py")
FIELD = re.compile(r"([\w-]+):(?:[ \t]+(.*)|$)")
ABSOLUTE = re.compile(
    r"""(?:https?://|mailto:)[^\s<>"'`]+"""
    r"""|\b(?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS)\s+/[\w./%{}~+-]+"""
    r"""|(?P<local>(?<![\w.:/#<])/(?:[\w.~%+-]+/)*[\w.~%+-]+/?"""
    r"""|(?<!\w)[a-zA-Z]:[\\/]|(?<![\w\\])\\\\[^\\\s]+\\[^\\\s]+)"""
)


def block_scalar(lines, style):
    """Decode default-indented literal/folded YAML strings and strip/clip chomping."""
    content = [line for line in lines if line.strip()]
    if not content:
        return ""
    indent = len(content[0]) - len(content[0].lstrip(" "))
    if not indent or any(not line.startswith(" " * indent) for line in content):
        raise ValueError("invalid block indentation")
    body = [line[indent:] if line.strip() else "" for line in lines]
    while body and not body[-1]:
        body.pop()
    if style.startswith("|"):
        text = "\n".join(body)
    else:
        # A blank line in a folded paragraph becomes one newline; extra-indented
        # passages preserve line breaks on both sides.
        text = "\n" * next(i for i, line in enumerate(body) if line)
        occupied = [(i, line) for i, line in enumerate(body) if line]
        text += occupied[0][1]
        for (i, previous), (j, current) in pairwise(occupied):
            breaks = j - i
            if previous.startswith((" ", "\t")) or current.startswith((" ", "\t")):
                text += "\n" * breaks
            else:
                text += " " if breaks == 1 else "\n" * (breaks - 1)
            text += current
    return text if style.endswith("-") else text + "\n"


def read_frontmatter(text):
    """Read name/description from the supported YAML scalar forms, not general YAML."""
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        raise ValueError("SKILL.md must start with --- frontmatter")
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if end is None:
        raise ValueError("frontmatter is not closed")
    fields = {}
    i = 1
    while i < end:
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        field = FIELD.fullmatch(line)
        if not field:
            raise ValueError(f"invalid frontmatter field at line {i}")
        key, value = field[1], (field[2] or "").strip()
        start = i
        while i < end and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
            i += 1
        if key not in {"name", "description"}:
            continue
        if key in fields:
            raise ValueError(f"duplicate frontmatter key: {key}")
        if value.startswith('"'):
            value, consumed = json.JSONDecoder().raw_decode(value)
            tail = field[2].strip()[consumed:]
        elif value.startswith("'"):
            quoted = re.match(r"'((?:[^']|'')*)'", value)
            if not quoted:
                raise ValueError(f"invalid single-quoted {key}")
            value, tail = quoted[1].replace("''", "'"), value[quoted.end():]
        else:
            value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].rstrip()
            if value in {">-", ">", "|-", "|"}:
                fields[key] = block_scalar(lines[start:i], value)
                continue
            if (not value or value[0] in "[{!&*|>@`%?" or value == "-" or value.startswith("- ")
                    or re.search(r":(?:\s|$)", value)
                    or re.fullmatch(r"~|null|true|false|[+-]?(?:\d[\d_]*(?:\.\d*)?|\.\d+)"
                                    r"(?:e[+-]?\d+)?|[+-]?\.(?:inf|nan)"
                                    r"|0(?:x[0-9a-f]+|o[0-7]+)", value, re.I)):
                raise ValueError(f"{key} must be a YAML string")
            tail = ""
        if ((tail and not re.fullmatch(r"\s+#.*|\s*", tail))
                or any(part.strip() and not part.lstrip().startswith("#") for part in lines[start:i])):
            raise ValueError(f"unsupported continuation for {key}")
        fields[key] = value
    return fields


def finite_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


TYPES = {
    "null": lambda v: v is None,
    "boolean": lambda v: type(v) is bool,
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": finite_number,
    "integer": lambda v: finite_number(v) and (type(v) is int or v.is_integer()),
}


def json_equal(left, right):
    if finite_number(left) and finite_number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    return left == right


def validate_instance(instance, schema):
    """Return a list of violations (empty means valid) for the package's 2020-12 subset.

    Only document-local JSON Pointer references are supported. An unsupported or
    malformed schema is itself a violation, not a way to accept the instance.
    """
    mappings = {"$defs", "properties"}
    singles = {"items", "additionalProperties", "unevaluatedProperties"}
    alternatives = {"oneOf", "anyOf"}
    supported = mappings | singles | alternatives | {
        "$schema", "title", "description", "$ref", "type", "const", "enum",
        "required", "minItems", "minimum",
    }
    known = set()
    refs = []

    def inspect(rule):
        if isinstance(rule, bool):
            known.add(id(rule))
            return
        if not isinstance(rule, dict):
            raise ValueError("expected an object or boolean subschema")
        known.add(id(rule))
        for key, value in rule.items():
            if key not in supported:
                raise ValueError(f"unsupported keyword {key!r}")
            if key in mappings and isinstance(value, dict):
                for child in value.values():
                    inspect(child)
            elif key in singles:
                inspect(value)
            elif key in alternatives and isinstance(value, list) and value:
                for child in value:
                    inspect(child)
            elif key == "$ref" and isinstance(value, str):
                refs.append(value)
            elif key == "type":
                names = value if isinstance(value, list) else [value]
                if not names or not all(isinstance(n, str) and n in TYPES for n in names):
                    raise ValueError(f"invalid type {value!r}")
            elif key == "required" and isinstance(value, list) and all(isinstance(n, str) for n in value):
                continue
            elif key == "enum" and isinstance(value, list) and value:
                continue
            elif key == "minItems" and type(value) is int and value >= 0:
                continue
            elif key == "minimum" and finite_number(value):
                continue
            elif key == "const" or (key in {"$schema", "title", "description"} and isinstance(value, str)):
                continue
            else:
                raise ValueError(f"invalid value for {key!r}")

    def resolve(ref):
        pointer = unquote(ref[1:], errors="strict")
        if not ref.startswith("#") or (pointer and not pointer.startswith("/")):
            raise ValueError(f"unsupported reference {ref!r}")
        target = schema
        for part in pointer.split("/")[1:]:
            if re.search(r"~(?![01])", part):
                raise ValueError(f"invalid JSON Pointer {ref!r}")
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(target, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
                target = target[int(key)]
            else:
                target = target[key]
        if id(target) not in known:
            raise ValueError(f"reference does not point to a subschema: {ref!r}")
        return target

    def check(value, rule, path, active):
        if isinstance(rule, bool):
            return ([] if rule else [f"{path}: forbidden by schema"], set())
        pair = (id(value), id(rule))
        if pair in active:
            raise ValueError(f"{path}: reference cycle without descent")
        active = active | {pair}
        errors, evaluated = [], set()

        def violation(message):
            errors.append(f"{path}: {message}")

        if "$ref" in rule:
            failures, seen = check(value, targets[rule["$ref"]], path, active)
            errors.extend(failures)
            if not failures:
                evaluated.update(seen)
        for keyword, choices in rule.items():
            if keyword not in alternatives:
                continue
            results = [check(value, child, path, active) for child in choices]
            matches = [seen for failures, seen in results if not failures]
            if not matches or (keyword == "oneOf" and len(matches) != 1):
                detail = "; ".join(", ".join(failures) for failures, _ in results) if not matches else ""
                violation(f"{keyword} matched {len(matches)} branches" + (f" ({detail})" if detail else ""))
            else:
                evaluated.update(set().union(*matches))

        if "type" in rule:
            names = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
            if not any(TYPES[name](value) for name in names):
                violation(f"expected type {rule['type']!r}")
        if "const" in rule and not json_equal(value, rule["const"]):
            violation(f"expected const {rule['const']!r}")
        if "enum" in rule and not any(json_equal(value, option) for option in rule["enum"]):
            violation(f"value is not in enum {rule['enum']!r}")
        if finite_number(value) and "minimum" in rule and value < rule["minimum"]:
            violation(f"below minimum {rule['minimum']}")
        if isinstance(value, list):
            if len(value) < rule.get("minItems", 0):
                violation(f"fewer than minItems ({rule['minItems']})")
            if "items" in rule:
                for index, item in enumerate(value):
                    errors.extend(check(item, rule["items"], f"{path}[{index}]", active)[0])
        if isinstance(value, dict):
            for name in rule.get("required", []):
                if name not in value:
                    violation(f"missing required property {name!r}")
            properties = rule.get("properties", {})

            def property_check(name, child, keyword):
                child_path = f"{path}[{name!r}]"
                if child is False:
                    errors.append(f"{child_path}: forbidden by {keyword}")
                else:
                    failures, _ = check(value[name], child, child_path, active)
                    errors.extend(failures)
                    if not failures:
                        evaluated.add(name)

            for name in value.keys() & properties.keys():
                property_check(name, properties[name], "properties")
            if "additionalProperties" in rule:
                for name in sorted(value.keys() - properties.keys()):
                    property_check(name, rule["additionalProperties"], "additionalProperties")
            if "unevaluatedProperties" in rule and not errors:
                for name in sorted(value.keys() - evaluated):
                    property_check(name, rule["unevaluatedProperties"], "unevaluatedProperties")
        return errors, evaluated

    try:
        inspect(schema)
        targets = {ref: resolve(ref) for ref in refs}
        return check(instance, schema, "$", set())[0]
    except (ValueError, KeyError, TypeError, IndexError, RecursionError) as error:
        return [f"invalid or unsupported schema/instance: {error}"]


def validate_cross_field_invariants(record: dict) -> list[str]:
    """Return consistency violations after structural schema validation."""
    errors = []
    if record.get("owner_decision") is not None:
        errors.append("owner_decision must be null")

    kind = record.get("record_kind")
    if kind == "witness_replay":
        witness = record.get("witness_class")
        source = record.get("expected_source") or {}
        if witness == "defect_witness":
            if source.get("kind") in ("characterization", "owner_question"):
                errors.append("defect_witness requires an independent expected_source.kind")
            if not (source.get("ref") or "").strip():
                errors.append("defect_witness requires a non-empty expected_source.ref")
            if len((source.get("quote") or "").strip()) < 8:
                errors.append("defect_witness requires an expected_source.quote of at least 8 characters")
        if witness == "gap_witness" and source.get("kind") == "owner_question":
            errors.append("gap_witness cannot use owner_question as expected_source.kind")
        if witness in ("defect_witness", "gap_witness") and source.get("quote_verified") is False:
            errors.append(f"{witness} cannot have expected_source.quote_verified set to false")
        if witness == "unresolved_policy":
            policy = record.get("policy_question") or {}
            if len(policy.get("options", [])) < 2:
                errors.append("unresolved_policy requires at least two policy_question.options")

    if kind == "stryker_triage":
        usable = record.get("usable_for_pr")
        if usable is True:
            if record.get("stale") is not False:
                errors.append("usable_for_pr requires stale to be false")
            provenance = record.get("provenance") or {}
            for field in ("sources_checked", "test_files_checked"):
                if provenance.get(field, 0) < 1:
                    errors.append(f"usable_for_pr requires provenance.{field} to be at least 1")
        for index, mutant in enumerate(record.get("mutants", [])):
            if mutant.get("actionable") is True:
                if usable is False:
                    errors.append(f"mutants[{index}] cannot be actionable when usable_for_pr is false")
                elif usable is True and mutant.get("stale") is True:
                    errors.append(f"mutants[{index}] cannot be stale and actionable")
    return errors


def load_json(text):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"non-JSON constant {value}")

    return json.loads(text, object_pairs_hook=object_pairs, parse_constant=reject_constant)


# Inline Markdown links: match a label (including bracketed text), then read a
# destination with optional angle brackets, escaped punctuation and balanced parens.
BRACKET = re.compile(r"\\[!-/:-@\[-`{-~]|[\[\]]")
LINK_START = re.compile(r"\(\s*")
LINK_END = re.compile(r"""\s*(?:(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\([^)]*\))\s*)?\)""")
CONDITIONAL = re.compile(r"^(#{1,6})[ \t]+Conditional Reference Loading[ \t]*#*[ \t]*$", re.M)


def markdown_links(text):
    labels = []
    offset = 0
    while bracket := BRACKET.search(text, offset):
        offset = bracket.end()
        if bracket[0] == "[":
            labels.append(bracket.start())
            continue
        if bracket[0] != "]" or not labels:
            continue
        label = labels.pop()
        opening = LINK_START.match(text, offset)
        if not opening:
            continue
        start = end = opening.end()
        if text[start:start + 1] == "<":
            end = text.find(">", start + 1)
            if end < 0 or "\n" in text[start:end]:
                continue
            target = text[start + 1:end]
            end += 1
        else:
            depth = 0
            while end < len(text) and not text[end].isspace():
                char = text[end]
                if char == "\\" and end + 1 < len(text):
                    end += 2
                    continue
                if char == ")" and depth == 0:
                    break
                depth += (char == "(") - (char == ")")
                end += 1
            if depth:
                continue
            target = text[start:end]
        close = LINK_END.match(text, end)
        if close:
            offset = close.end()
            yield label, offset, re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", target)


def audit_links(text, source, root, errors):
    section = CONDITIONAL.search(text) if source.name == "SKILL.md" and source.parent == root else None
    boundary = len(text)
    if section:
        following = re.search(rf"^#{{1,{len(section[1])}}}[ \t]+", text[section.end():], re.M)
        if following:
            boundary = section.end() + following.start()
    seen = set()
    for start, _, target in markdown_links(text):
        if target.lower().startswith(("http://", "https://", "mailto:", "#")):
            continue
        label = f"{source.relative_to(root)}:{text.count(chr(10), 0, start) + 1}"
        try:
            local = unquote(target.split("#", 1)[0], errors="strict").replace("\\", "/")
            if not local or local.startswith("/") or re.match(r"^[\w+.-]+:", local):
                raise ValueError("not a relative file link")
            resolved = (source.parent / local).resolve()
            if not resolved.is_relative_to(root):
                raise ValueError("link escapes the skill directory")
            if not resolved.is_file():
                raise ValueError("linked file does not exist")
            if section and section.end() <= start < boundary:
                if resolved in seen:
                    raise ValueError("duplicate conditional reference")
                seen.add(resolved)
        except (OSError, ValueError, RuntimeError) as error:
            errors.append(f"{label}: {target!r}: {error}")


def inventory(directory, root, errors):
    files = []
    try:
        if directory.resolve() != directory or not directory.is_dir():
            raise ValueError("expected a real, non-symlink directory")
        for entry in sorted(directory.iterdir()):
            if entry.is_symlink():
                errors.append(f"{entry.relative_to(root)}: symlink not permitted in package inventory")
            elif entry.is_dir():
                files.extend(inventory(entry, root, errors))
            elif entry.is_file():
                files.append(entry)
            else:
                errors.append(f"{entry.relative_to(root)}: expected a regular file")
    except (OSError, ValueError, RuntimeError) as error:
        errors.append(f"{directory.relative_to(root)}: {error}")
    return files


def read_package_file(path, root):
    if not path.resolve().is_relative_to(root) or not path.is_file():
        raise ValueError("expected an existing file inside the skill directory")
    return path.read_text(encoding="utf-8")


def validate_package(root):
    errors = []
    files = {name: inventory(root / name, root, errors) for name in
             ("references", "schemas", "examples", "evals/fixtures")}
    shared = {p.name for p in files["examples"]} & {p.name for p in files["evals/fixtures"]}
    if shared:
        errors.append(f"examples/ and evals/fixtures/ share filenames: {', '.join(sorted(shared))}")
    docs = [root / "SKILL.md", root / "README.md", *files["references"],
            *files["schemas"], *files["examples"]]
    for path in docs:
        try:
            text = read_package_file(path, root)
            # URL paths, including explicitly written HTTP request targets, are
            # not host filesystem paths.
            if any(match["local"] for match in ABSOLUTE.finditer(text)):
                errors.append(f"{path.relative_to(root)}: contains an absolute local filesystem path")
            if path.suffix == ".md" and path.parent in {root, root / "references", root / "examples"}:
                audit_links(text, path, root, errors)
            if path == root / "SKILL.md":
                if len(text.splitlines()) >= 500 or math.ceil(len(text) / 4) >= 5000:
                    errors.append("SKILL.md: must be under 500 lines and 5,000 estimated tokens")
                # Check prose, not hyphenated filenames in link destinations.
                prose = re.sub(r"\]\([^\n]*?\)", "]", text)
                for token in VOCABULARY:
                    if not re.search(rf"\b{token}\b", prose):
                        errors.append(f"SKILL.md: missing canonical vocabulary {token!r}")
                    if "_" in token and re.search(rf"\b{token.replace('_', '-')}\b", prose, re.I):
                        errors.append(f"SKILL.md: noncanonical spelling of {token!r}")
                fields = read_frontmatter(text)
                name = fields.get("name", "")
                if name != root.name or not NAME.fullmatch(name) or not 1 <= len(name) <= 64:
                    errors.append("SKILL.md: name must match the directory and be 1–64 lowercase kebab-case characters")
                description = fields.get("description", "")
                if not description.strip() or len(description) > 1024:
                    errors.append("SKILL.md: description must be a non-empty string of at most 1,024 characters")
        except (OSError, ValueError, RuntimeError) as error:
            errors.append(f"{path.relative_to(root)}: {error}")

    schema_path = root / "schemas" / "countergreen-record.schema.json"
    examples = [p for p in files["examples"] if p.parent == root / "examples" and p.suffix == ".json"]
    if not examples:
        errors.append("examples/: expected at least one JSON example")
    try:
        schema = load_json(read_package_file(schema_path, root))
        if not isinstance(schema, dict) or schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
            raise ValueError("expected a Draft 2020-12 schema object")
    except (OSError, ValueError, RuntimeError) as error:
        errors.append(f"{schema_path.relative_to(root)}: {error}")
    else:
        for example in examples:
            try:
                instance = load_json(read_package_file(example, root))
                findings = validate_instance(instance, schema) or validate_cross_field_invariants(instance)
                errors.extend(f"{example.relative_to(root)}: {error}" for error in findings)
            except (OSError, ValueError, RuntimeError) as error:
                errors.append(f"{example.relative_to(root)}: {error}")

    stdlib = sys.stdlib_module_names | {"__future__"}
    for script in SCRIPTS:
        path = root / "scripts" / script
        try:
            tree = ast.parse(read_package_file(path, root), filename=str(path))
            imports = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imports.add("." if node.level else node.module.split(".")[0])
            if imports - stdlib:
                raise ValueError(f"non-stdlib imports: {', '.join(sorted(imports - stdlib))}")
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(path), "--help"], cwd=root,
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
            if result.returncode:
                raise ValueError(f"--help exited {result.returncode}: {result.stderr[:500].decode(errors='replace').strip()}")
        except (OSError, ValueError, RuntimeError, SyntaxError, subprocess.SubprocessError) as error:
            errors.append(f"scripts/{script}: {error}")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    parser.add_argument("--out", type=Path, help="write JSON to a new file instead of stdout")
    args = parser.parse_args(argv)
    try:
        root = args.skill_dir.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("not a directory")
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(f"--skill-dir {args.skill_dir}: {error}")
    errors = validate_package(root)
    report = {"ok": not errors, "error_count": len(errors), "errors": errors,
              "disposition": "generated" if args.out else "ephemeral"}
    if args.out:
        try:
            with args.out.open("x", encoding="utf-8") as output:
                output.write(json.dumps(report, indent=2) + "\n")
        except OSError as error:
            parser.error(f"--out {args.out}: {error}")
    elif args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"COUNTERGREEN package: {len(errors)} error(s)")
        for error in errors:
            print(f"- {error}")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
