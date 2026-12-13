#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Plan an opt-in Cargo test scope for Countergreen; write no profiles or test artifacts.

Use captured metadata for an offline plan, or run Cargo metadata only in a
trusted checkout. The plan describes the checkout's graph, not BASE's graph.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import subprocess
import sys


ENV_DEFAULTS = {
    "TERM": "dumb", "COLUMNS": "80", "LC_ALL": "C.UTF-8", "CARGO_TERM_COLOR": "never",
}
SECRET_MARKERS = (
    "TOKEN", "SECRET", "PASSWORD", "PASSWD", "_KEY", "_URL", "_URI", "DSN", "KUBECONFIG",
    "PASSFILE", "AUTH", "CREDENTIAL", "COOKIE", "AWS_", "OPENAI_", "ANTHROPIC_", "AZURE_",
)
LOADER_KEYS = {
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "PYTHONSTARTUP", "PYTHONHOME",
    "NODE_OPTIONS", "NODE_PATH", "BASH_ENV", "ENV", "JAVA_TOOL_OPTIONS", "RUBYOPT",
    "PERL5OPT", "GOFLAGS",
}


def checked_env(env):
    # Keep the generated assignments aligned with the native hermetic sandbox.
    for key, value in env.items():
        upper = key.upper()
        if (not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key) or upper in LOADER_KEYS
                or upper.endswith("_PAT") or "_PAT_" in upper
                or any(marker in upper for marker in SECRET_MARKERS)):
            raise ValueError(f"forbidden hermetic environment key: {key!r}")
        if "\0" in value:
            raise ValueError(f"NUL in environment value for {key!r}")
    return env


def single_line(value, label):
    if not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"{label} must be nonempty and contain no control characters")
    return value


def command_output(repo, argv):
    result = subprocess.run(argv, cwd=repo, capture_output=True, check=False, timeout=60)
    if result.returncode:
        detail = os.fsdecode(result.stderr).strip()
        raise ValueError(f"{argv[0]} {argv[1]} failed (exit {result.returncode}): {detail}")
    return result.stdout


def changed_paths(repo, args):
    if args.changed is not None:
        paths = args.changed
    else:
        base, head = (
            command_output(repo, ["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"])
            .decode("ascii").strip() for ref in (args.base_ref, args.head_ref)
        )
        raw = command_output(repo, ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}..{head}", "--"])
        paths = os.fsdecode(raw).split("\0")[:-1]
    normalized = set()
    for raw_path in paths:
        path = PurePosixPath(raw_path)
        if not path.parts or path.is_absolute() or ".." in path.parts or "\0" in raw_path:
            raise ValueError(f"expected a repo-relative changed path: {raw_path!r}")
        normalized.add(path)
    return normalized


def load_metadata(repo, metadata_json):
    if metadata_json is not None:
        return json.loads(metadata_json.read_bytes())
    return json.loads(command_output(repo, [
        "cargo", "metadata", "--format-version", "1", "--offline", "--locked",
        "--manifest-path", str(repo / "Cargo.toml"),
    ]))


def is_string(value):
    return isinstance(value, str) and bool(value)


def strings(value):
    return isinstance(value, list) and all(is_string(item) for item in value)


@dataclass(frozen=True)
class Member:
    name: str
    prefix: PurePosixPath
    special_target: bool


def workspace_members(repo, metadata):
    if (not isinstance(metadata, dict) or not strings(metadata.get("workspace_members"))
            or not isinstance(metadata.get("packages"), list)):
        raise ValueError("invalid Cargo metadata: expected workspace_members and packages arrays")
    workspace = set(metadata["workspace_members"])
    members = {}
    seen_names, seen_prefixes = set(), set()
    for package in metadata["packages"]:
        if not isinstance(package, dict) or not is_string(package.get("id")):
            raise ValueError("invalid Cargo metadata package ID")
        package_id = package["id"]
        if package_id not in workspace:
            continue
        name, manifest, targets = (package.get(key) for key in ("name", "manifest_path", "targets"))
        if (not is_string(name) or not re.fullmatch(r"\w[\w-]*", name)
                or not is_string(manifest) or not isinstance(targets, list)):
            raise ValueError("invalid Cargo metadata workspace package name, manifest_path or targets")
        manifest_path = Path(manifest)
        if manifest_path.name != "Cargo.toml" or ".." in manifest_path.parts or "\0" in manifest:
            raise ValueError(f"invalid manifest_path for workspace package {name!r}")
        if not manifest_path.is_relative_to(repo):
            raise ValueError(f"workspace package {name!r} is outside --repo-root")
        prefix = PurePosixPath(manifest_path.parent.relative_to(repo).as_posix())
        if (package_id in members or name in seen_names or prefix in seen_prefixes
                or any(part == ".git" or ":" in part or "\\" in part for part in prefix.parts)):
            raise ValueError(f"ambiguous or unsupported workspace package path for {name!r}")
        special_target = False
        for target in targets:
            if not isinstance(target, dict):
                raise ValueError(f"invalid Cargo metadata target for {name!r}")
            for key in ("kind", "crate_types"):
                kinds = target.get(key, [])
                if not strings(kinds):
                    raise ValueError(f"invalid Cargo metadata target {key} for {name!r}")
                special_target |= "proc-macro" in kinds or "custom-build" in kinds
        members[package_id] = Member(name, prefix, special_target)
        seen_names.add(name)
        seen_prefixes.add(prefix)
    if workspace != members.keys():
        raise ValueError("invalid Cargo metadata: workspace member missing from packages")
    return members


def reverse_graph(metadata, members):
    resolve = metadata.get("resolve")
    if resolve is not None and not isinstance(resolve, dict):
        raise ValueError("invalid Cargo metadata: expected a resolve object")
    nodes = resolve.get("nodes") if resolve else None
    if nodes is None or nodes == []:
        return None
    if not isinstance(nodes, list):
        raise ValueError("invalid Cargo metadata: expected a resolve.nodes array")
    seen = set()
    reverse = defaultdict(set)
    for node in nodes:
        if not isinstance(node, dict) or not is_string(node.get("id")) or node["id"] in seen:
            raise ValueError("invalid or duplicate Cargo metadata resolve node ID")
        owner = node["id"]
        seen.add(owner)
        dependencies = node.get("dependencies", [])
        deps = node.get("deps", [])
        if (not ("dependencies" in node or "deps" in node) or not strings(dependencies)
                or not isinstance(deps, list)
                or any(not isinstance(dep, dict) or not is_string(dep.get("pkg")) for dep in deps)):
            raise ValueError("invalid Cargo metadata resolve dependencies")
        for dependency in set(dependencies) | {dep["pkg"] for dep in deps}:
            reverse[dependency].add(owner)
    if members.keys() - seen or reverse.keys() - seen:
        return None
    return reverse


def scope(repo, paths, metadata):
    members = workspace_members(repo, metadata)
    prefixes = sorted(members, key=lambda member: -len(members[member].prefix.parts))
    changed, reasons = set(), set()
    rust_changes = False
    for path in paths:
        config = path.parts[-2:] in ((".cargo", "config"), (".cargo", "config.toml"))
        toolchain = path.name.startswith("rust-toolchain")
        cargo_file = path.name in ("Cargo.toml", "Cargo.lock")
        if not (config or toolchain or cargo_file or path.suffix == ".rs"):
            continue
        rust_changes = True
        if path.name == "Cargo.lock":
            reasons.add("cargo_lock_changed")
        elif path == PurePosixPath("Cargo.toml"):
            reasons.add("workspace_manifest_changed")
        if config or toolchain:
            reasons.add("toolchain_or_cargo_config_changed")
        if path.name == "build.rs":
            reasons.add("build_script_or_proc_macro_changed")
        owner = next((key for key in prefixes if path.is_relative_to(members[key].prefix)), None)
        if owner is not None:
            changed.add(owner)
            if path.name == "Cargo.toml" and path != PurePosixPath("Cargo.toml"):
                reasons.add("member_manifest_changed")
        elif not (config or toolchain or path.as_posix() in ("Cargo.toml", "Cargo.lock")):
            reasons.add("unmapped_rust_path")

    impacted = changed.copy()
    if rust_changes:
        reverse = reverse_graph(metadata, members)
        if reverse is None:
            reasons.add("missing_resolve_graph")
        else:
            # Walk external nodes too: a non-member can bridge two workspace members.
            visited = changed.copy()
            pending = list(changed)
            while pending:
                dependents = reverse.get(pending.pop(), set()) - visited
                visited.update(dependents)
                pending.extend(dependents)
            impacted = visited & members.keys()
        if any(members[key].special_target for key in impacted):
            reasons.add("build_script_or_proc_macro_changed")
    if reasons:
        impacted = set(members)
    return (
        sorted(members[key].name for key in changed),
        sorted(members[key].name for key in impacted),
        sorted("" if members[key].prefix == PurePosixPath(".") else members[key].prefix.as_posix()
               for key in impacted) if not reasons else [],
        sorted(reasons),
    )


def cargo_home_mount(path):
    path = path.expanduser().absolute()
    if path == Path(path.anchor) or ".." in path.parts:
        raise ValueError("--cargo-home must name a non-root directory without '..'")
    for component in (*reversed(path.parents), path):
        if not stat.S_ISDIR(component.lstat().st_mode):
            raise ValueError("--cargo-home must be a directory without symlink components")
    for name in ("credentials", "credentials.toml"):
        try:
            (path / name).lstat()
        except FileNotFoundError:
            continue
        raise ValueError(f"--cargo-home contains {name}; refusing to mount Cargo credentials")
    location = single_line(str(path), "--cargo-home")
    if ":" in location:
        raise ValueError("--cargo-home must not contain ':' in a mount source")
    return location + ":/cargo-home"


def replay_settings(repo, args):
    shared = args.target_mode == "shared"
    if shared != (args.shared_target_dir is not None):
        raise ValueError("--shared-target-dir is required in shared mode and only valid in that mode")
    env = {"CARGO_TARGET_DIR": "target"}
    mounts = []
    warning = ""
    if shared:
        if args.cargo_home is not None:
            raise ValueError("shared targets require local_trusted replay, which does not support --cargo-home mounts")
        target = args.shared_target_dir.expanduser().resolve()
        if target.is_relative_to(repo):
            raise ValueError("--shared-target-dir must be outside --repo-root")
        if target.exists() and not target.is_dir():
            raise ValueError("--shared-target-dir must name a directory")
        env["CARGO_TARGET_DIR"] = single_line(str(target), "--shared-target-dir")
        warning = "Shared target artifacts cross replay phases; use only with trusted local code and toolchains."
    elif args.cargo_home is not None:
        mounts = ["--mount-ro", cargo_home_mount(args.cargo_home)]
        env["CARGO_HOME"] = "/cargo-home"
    flags = mounts + [word for key, value in checked_env(env).items() for word in ("--env-set", f"{key}={value}")]
    return env, flags, warning


def plan_scope(repo, args, env_flags, warning):
    reporter = single_line(args.reporter, "--reporter")
    paths = changed_paths(repo, args)
    metadata = load_metadata(repo, args.metadata_json)
    changed, impacted, prefixes, reasons = scope(repo, paths, metadata)
    mode = "workspace" if reasons else "packages" if impacted else "none"
    cargo = []
    if mode != "none":
        cargo = ["cargo", "test", "--offline"]
        cargo += ["--workspace"] if reasons else [word for name in impacted for word in ("-p", name)]
    return {
        "schema": "countergreen.rust-scope/1", "mode": mode, "widened": bool(reasons),
        "widen_reasons": reasons, "changed_packages": changed, "impacted_packages": impacted,
        "scope_prefixes": prefixes, "cargo_test_argv": cargo,
        "tap_argv": ["python3", "-B", reporter, "--", *cargo] if cargo else [],
        # Native intake accepts one prefix per invocation.
        "intake_args": [["--scope", prefix] for prefix in prefixes if prefix],
        "replay_flags": env_flags if cargo else [], "target_mode": args.target_mode,
        "local_trusted_only": args.target_mode == "shared", "hermetic_warning": warning,
    }


def runner_toml(plan, env, timeout_ms):
    packages = json.dumps(plan["impacted_packages"])
    defaults = checked_env({**ENV_DEFAULTS, **env})
    env_line = ", ".join(f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in defaults.items())
    comments = [f"# widened = {str(plan['widened']).lower()}; packages = {packages}"]
    if plan["mode"] == "none":
        comments.append("# No Rust scope; this profile fails closed rather than running Cargo.")
    if "--mount-ro" in plan["replay_flags"]:
        comments.append("# Supply the companion read-only Cargo home mount to replay.")
    if plan["hermetic_warning"]:
        comments.append("# local_trusted_only = true; " + plan["hermetic_warning"])
    return "\n".join([
        *comments, 'name = "cargo-rust-scope"', 'adapter = "tap"',
        "argv = " + json.dumps(plan["tap_argv"] or ["false"], ensure_ascii=False),
        f"timeout_ms = {timeout_ms}", f"env_defaults = {{ {env_line} }}",
    ])


def replay_args(plan, timeout_ms):
    if not plan["tap_argv"]:
        return ""
    profile = "local_trusted" if plan["local_trusted_only"] else "hermetic"
    seconds, ms = divmod(timeout_ms, 1000)
    flags = [
        "--test-cmd", shlex.join(plan["tap_argv"]), "--adapter", "tap",
        "--sandbox-profile", profile, "--timeout", f"{seconds}.{ms:03}",
        *plan["replay_flags"],
    ]
    return "\n".join(map(shlex.quote, flags))


def positive_int(raw):
    number = int(raw)
    if not 0 < number <= 9_000_000_000_000_000:
        raise argparse.ArgumentTypeError("must be positive and within native replay limits")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--base-ref", default="HEAD", help="base revision for Git diff (default: HEAD)")
    parser.add_argument("--head-ref", default="HEAD", help="head revision for Git diff (default: HEAD)")
    parser.add_argument("--changed", action="append", metavar="PATH", help="override Git diff; repeat for each path")
    parser.add_argument("--metadata-json", type=Path, metavar="FILE", help="use captured Cargo metadata")
    parser.add_argument("--cargo-home", type=Path, metavar="DIR",
                        help="read-only mount for hermetic replay; recheck for credentials before reuse")
    parser.add_argument("--reporter", default="scripts/reporters/cargo_tap.py", metavar="PATH")
    parser.add_argument("--target-mode", choices=("private", "shared"), default="private")
    parser.add_argument("--shared-target-dir", type=Path, metavar="DIR")
    parser.add_argument("--timeout-ms", type=positive_int, default=180000)
    parser.add_argument("--as", dest="output", choices=("json", "runner-toml", "replay-args"), default="json")
    args = parser.parse_args(argv)
    try:
        repo = args.repo_root.expanduser().resolve(strict=True)
        if not repo.is_dir():
            raise ValueError("--repo-root must be a directory")
        env, flags, warning = replay_settings(repo, args)
        plan = plan_scope(repo, args, flags, warning)
        if args.output == "json":
            output = json.dumps(plan, sort_keys=True)
        elif args.output == "runner-toml":
            output = runner_toml(plan, env, args.timeout_ms)
        else:
            output = replay_args(plan, args.timeout_ms)
        if output:
            print(output)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(2, f"{parser.prog}: error: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
