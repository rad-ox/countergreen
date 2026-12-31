#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Honest read-only Countergreen onboarding (`cg init`) — mechanism/policy separated."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PROFILES_DIR = ROOT / "examples" / "profiles"


def _find_line(path: Path, pattern: str) -> int:
    try:
        for idx, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if re.search(pattern, line):
                return idx
    except OSError:
        pass
    return 1


MAVEN_NOTE = ('hermetic runs are offline: mount the dependency cache read-only with --mount-ro '
              '"$HOME/.m2/repository:/m2" --env-set "MAVEN_OPTS=-Dmaven.repo.local=/m2 -Daether.syncContext.named.factory=noop" '
              '(cg check, try and qualify mount it automatically)')
GRADLE_NOTE = ('hermetic runs are offline: mount the dependency cache read-only with --mount-ro '
               '"$HOME/.gradle/caches:/gradle-ro" --env-set GRADLE_RO_DEP_CACHE=/gradle-ro '
               '(cg check, try and qualify mount it, the JDK and Gradle automatically)')
NODE_NOTE = ('node_modules is not part of a commit: hermetic replays need --mount-ro '
             '"$PWD/node_modules:/repo/node_modules" (cg check, try and qualify copy it automatically)')
CARGO_NOTE = "hermetic runs are offline: vendor dependencies or mount $CARGO_HOME read-only"
# Merge one-file-per-class JUnit reports without evaluating any repository text.
JUNIT_START = ': > "$1.start"; '
JUNIT_MERGE = ('; s=$?; find . -path "$2" -name "TEST-*.xml" -type f -newer "$1.start" '
               '! -path "*/build/resources/*" ! -path "*/target/test-classes/*" | LC_ALL=C sort > "$1.list"; '
               'if [ -s "$1.list" ] || [ "$s" = 0 ]; then { echo "<testsuites>"; while IFS= read -r f; do '
               'sed "s/^<?xml[^>]*?>//" "$f"; done < "$1.list"; echo "</testsuites>"; } > "$1"; fi; exit "$s"')


def _regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _runner(repo, name, adapter, argv, manifest, pattern, note=None):
    return {"name": name, "adapter": adapter, "argv": argv,
            "source": f"detected from {manifest}:{_find_line(repo / manifest, pattern)}", "note": note}


def _detect_node(repo: Path) -> dict | None:
    try:
        manifest = json.loads((repo / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None

    def table(key):
        return manifest[key] if isinstance(manifest.get(key), dict) else {}

    script = table("scripts").get("test")
    script = script if isinstance(script, str) else ""
    deps = {**table("dependencies"), **table("devDependencies")}
    words = {token.rsplit("/", 1)[-1] for token in re.split(r'[\s&;|"]+', script)}
    uses_node = "node" in script and "--test" in script
    named = "vitest" in words or "jest" in words or uses_node
    if "vitest" in words or (not named and "vitest" in deps):
        return _runner(repo, "vitest", "vitest_json", ["npx", "--no-install", "vitest", "run"],
                       "package.json", "vitest", NODE_NOTE)
    if "jest" in words or (not named and ("jest" in manifest or "jest" in deps)):
        return _runner(repo, "jest", "vitest_json",
                       ["npx", "--no-install", "jest", "--json", "--outputFile={report}"],
                       "package.json", "jest", NODE_NOTE)
    if uses_node or not script or "no test specified" in script:
        return _runner(repo, "node-test", "pytest_junit",
                       ["node", "--test", "--test-reporter=junit", "--test-reporter-destination={report}"],
                       "package.json", r'"test"|"scripts"')
    return None  # Unrecognized runner (mocha, ava, ...): needs an explicit command and adapter.


def _detect_ecosystems(repo: Path) -> list[dict]:
    found = []
    # 1. Python
    for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", "setup.py", "conftest.py"):
        path = repo / name
        if not _regular(path) or (name in ("setup.cfg", "tox.ini") and
                                  "pytest" not in path.read_text(encoding="utf-8", errors="replace")):
            continue
        found.append(_runner(repo, "pytest", "pytest_junit", ["pytest", "-q"], name, r"pytest|\[project\]"))
        break
    # 2. Vitest / Jest / node:test
    if _regular(repo / "package.json"):
        node = _detect_node(repo)
        if node:
            found.append(node)
    # 3. Go
    if _regular(repo / "go.mod"):
        found.append(_runner(repo, "go-test", "go_json", ["go", "test", "-json", "./..."], "go.mod", "module "))
    # 4. Rust and V through their native adapters
    if _regular(repo / "Cargo.toml"):
        found.append(_runner(repo, "cargo", "cargo", ["cargo", "test"], "Cargo.toml",
                             r"\[package\]|\[workspace\]", CARGO_NOTE))
    if _regular(repo / "v.mod"):
        found.append(_runner(repo, "v-test", "v_test", ["v", "-gc", "none", "test", "."], "v.mod", "Module"))
    # 5. Maven / Gradle (JUnit XML)
    if _regular(repo / "pom.xml"):
        tool = "./mvnw" if _regular(repo / "mvnw") else "mvn"
        found.append(_runner(repo, "maven", "pytest_junit",
                             ["sh", "-c", f"{JUNIT_START}{tool} -B -o test{JUNIT_MERGE}", "sh", "{report}",
                              "*/surefire-reports/*"], "pom.xml", "<artifactId>|<project", MAVEN_NOTE))
    else:
        for name in ("build.gradle.kts", "build.gradle", "settings.gradle.kts", "settings.gradle"):
            if _regular(repo / name):
                tool = "./gradlew" if _regular(repo / "gradlew") else "gradle"
                found.append(_runner(
                    repo, "gradle", "pytest_junit",
                    ["sh", "-c", f"{JUNIT_START}{tool} --offline --no-daemon --no-build-cache --continue cleanTest "
                     f"test{JUNIT_MERGE}", "sh",
                     "{report}", "*/test-results/*"], name, "plugins|include", GRADLE_NOTE))
                break
    # 6. GitHub Actions workflow test hints
    wf_dir = repo / ".github" / "workflows"
    wf_hints = []
    if wf_dir.is_dir() and not wf_dir.is_symlink():
        for wf in sorted(wf_dir.glob("*.y*ml")):
            if not wf.is_file() or wf.is_symlink():
                continue
            for idx, line in enumerate(wf.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(r"\b(pytest|vitest|go test|cargo test|npm test|v .*test)\b", line):
                    wf_hints.append(f"detected from .github/workflows/{wf.name}:{idx}: {line.strip()}")
                    break
    for item in found:
        item["workflow_hints"] = wf_hints
    if not found and wf_hints:
        found.append({
            "name": "custom",
            "adapter": "tap",
            "argv": ["<fill-your-test-command>"],
            "source": wf_hints[0],
            "workflow_hints": wf_hints,
        })
    return found


def _run_doctor(cg_bin: Path | None) -> dict:
    candidates = [cg_bin] if cg_bin else [
        ROOT / "bin" / "cg",
        ROOT / ".build" / "cg",
        Path(shutil.which("cg")) if shutil.which("cg") else None,
    ]
    exe = next((p for p in candidates if p and p.is_file() and os.access(p, os.X_OK)), None)
    if exe is None:
        return {"available": False, "hermetic_qualified": False, "detail": "cg binary not found"}
    res = subprocess.run([str(exe), "doctor", "--json"], capture_output=True, text=True, timeout=15)
    if res.returncode != 0:
        return {"available": True, "hermetic_qualified": False, "detail": res.stderr.strip()}
    try:
        doc = json.loads(res.stdout)
        rt = doc.get("runtime") or {}
        return {
            "available": True,
            "hermetic_qualified": rt.get("hermetic_qualified") is True,
            "bwrap_path": rt.get("bwrap_path"),
            "detail": "cg doctor --json",
        }
    except ValueError:
        return {"available": True, "hermetic_qualified": False, "detail": "invalid doctor JSON"}


def _load_named_profile(name: str) -> tuple[str, str]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise ValueError(f"invalid profile name: {name!r}")
    path = PROFILES_DIR / f"{name}.toml"
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"unknown named profile {name!r}; available: starter")
    raw = path.read_bytes()
    return raw.decode("utf-8"), sha256(raw).hexdigest()


def _render_runner_toml(runner: dict) -> str:
    argv_s = ", ".join(json.dumps(tok) for tok in runner["argv"])
    return (
        f"# {runner['source']}\n"
        f"name = {json.dumps(runner['name'])}\n"
        f"argv = [{argv_s}]\n"
        f"adapter = {json.dumps(runner['adapter'])}\n"
        f"# PROPOSAL (no hidden engine default)\n"
        f"timeout_ms = 60000\n"
    )


def inspect_repo(repo: Path, *, cg_bin: Path | None = None, profile: str | None = None) -> dict:
    repo = repo.resolve(strict=True)
    if not repo.is_dir():
        raise ValueError(f"not a directory: {repo}")
    doctor = _run_doctor(cg_bin)
    runners = _detect_ecosystems(repo)
    sandbox_prof = "hermetic" if doctor.get("hermetic_qualified") else "local_trusted"
    if profile is not None:
        policy_toml, policy_sha = _load_named_profile(profile)
        policy_origin = f"named immutable profile --profile {profile} (sha256:{policy_sha})"
    else:
        policy_toml = (
            "# Generated proposal by cg init (read-only until --write).\n"
            "# Every value below is an explicit PROPOSAL — zero hidden defaults live in the engine.\n"
            "version = 1\n\n"
            "[replay]\n"
            "repeats = 2                     # PROPOSAL (no hidden engine default)\n"
            "timeout_ms = 60000              # PROPOSAL (no hidden engine default)\n"
            'whitespace_policy = "verbatim"  # PROPOSAL (no hidden engine default)\n'
            "require_base_attribution = true # PROPOSAL (no hidden engine default)\n\n"
            "[sandbox]\n"
            f'profile = "{sandbox_prof}"      # detected from cg doctor (hermetic_qualified={str(doctor.get("hermetic_qualified")).lower()})\n'
            f'network_denied = {str(sandbox_prof == "hermetic").lower()}           # PROPOSAL (no hidden engine default)\n'
            "max_output_bytes = 65536        # PROPOSAL (no hidden engine default)\n"
        )
        policy_sha = sha256(policy_toml.encode("utf-8")).hexdigest()
        policy_origin = "PROPOSAL (no hidden engine default)"

    items = [
        {"key": "sandbox.profile", "value": sandbox_prof,
         "origin": f"detected from cg doctor (hermetic_qualified={doctor.get('hermetic_qualified')})"},
        {"key": "replay.repeats", "value": 2, "origin": "PROPOSAL (no hidden engine default)"},
        {"key": "replay.timeout_ms", "value": 60000, "origin": "PROPOSAL (no hidden engine default)"},
        {"key": "replay.whitespace_policy", "value": "verbatim", "origin": "PROPOSAL (no hidden engine default)"},
    ]
    for r in runners:
        items.append({"key": f"runner.{r['name']}.adapter", "value": r["adapter"], "origin": r["source"]})
        items.append({"key": f"runner.{r['name']}.argv", "value": r["argv"], "origin": r["source"]})

    return {
        "ok": True,
        "mode": "read_only_proposal",
        "repo_root": str(repo),
        "profile_name": profile,
        "policy_source_sha256": policy_sha,
        "policy_origin": policy_origin,
        "doctor": doctor,
        "items": items,
        "runners": runners,
        "files": {
            ".countergreen/policy.toml": policy_toml,
            **{f".countergreen/runners/{r['name']}.toml": _render_runner_toml(r) for r in runners},
        },
        "base_policy_rule": (
            "On PR reviews, policy is loaded from BASE commit only; if HEAD touches .countergreen/, "
            "Countergreen abstains fail-closed (symmetric with source_modified_by_head)."
        ),
        "next": {
            "action": "review_and_write_or_use_profile",
            "hint": "Inspect every PROPOSAL above; run `cg init --write` to write .countergreen/ or pass `--profile starter`.",
        },
        "owner_decision": None,
    }


def write_files(repo: Path, files: dict[str, str], *, force: bool = False) -> list[str]:
    written = []
    cg_dir = repo / ".countergreen"
    if cg_dir.is_symlink():
        raise ValueError("refusing symlinked .countergreen directory")
    for rel in files:
        dest = repo / rel
        if dest.is_symlink():
            raise ValueError(f"refusing to overwrite symlink: {dest}")
        if dest.exists() and not force:
            raise ValueError(f"refusing to overwrite existing {dest}; pass --force to replace")
    for rel, content in files.items():
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        written.append(rel)
    return written


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--cg-bin", type=Path)
    parser.add_argument("--profile", help="use named immutable profile (e.g. starter)")
    parser.add_argument("--write", action="store_true", help="explicitly write .countergreen/ files")
    parser.add_argument("--force", action="store_true", help="allow overwriting existing .countergreen/ files with --write")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        plan = inspect_repo(args.repo_root, cg_bin=args.cg_bin, profile=args.profile)
        if args.write:
            written = write_files(args.repo_root.resolve(strict=True), plan["files"], force=args.force)
            plan["mode"] = "written"
            plan["written_files"] = written
            plan["next"] = {
                "action": "commit_policy_on_base",
                "hint": "Review and commit .countergreen/ on your base branch so PR replays read it from BASE.",
            }
    except (OSError, ValueError) as exc:
        err = {
            "ok": False, "error": str(exc), "reason_code": "init_failed",
            "next": {"action": "fix_init_inputs", "hint": str(exc)},
            "owner_decision": None,
        }
        if args.json:
            print(json.dumps(err, sort_keys=True))
        else:
            print(f"cg init: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(plan, sort_keys=True))
        return 0

    print(f"COUNTERGREEN init ({plan['mode']}) · repo={plan['repo_root']}")
    print(f"Policy source: {plan['policy_origin']}")
    print(f"Policy SHA-256: {plan['policy_source_sha256']}\n")
    for item in plan["items"]:
        print(f"  - {item['key']} = {json.dumps(item['value'])}  [{item['origin']}]")
    print(f"\nNote: {plan['base_policy_rule']}")
    if args.write:
        print("Written:", ", ".join(plan["written_files"]))
    else:
        print("\nRead-only mode: zero files written. Run with `--write` to create .countergreen/, "
              "or pass `--profile starter` directly to replay.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
