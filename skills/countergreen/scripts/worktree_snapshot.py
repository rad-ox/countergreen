#!/usr/bin/env python3
"""Create a deterministic unreachable Git commit snapshot of a dirty working tree.

Writes no refs, leaves the real Git index and working tree untouched, honors
.gitignore (skipping ignored build outputs unless already tracked), and returns
the same commit SHA for identical tree bytes so Countergreen phase caching stays
warm across retries. Label snapshot reviews explicitly as local snapshots, not
committed PR HEADs.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def git(repo: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess:
    base_env = {
        **os.environ,
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
    }
    if env:
        base_env.update(env)
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo),
         "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
        env=base_env, text=True, capture_output=True, check=check, timeout=60,
    )


def snapshot(repo_root: Path, *, tracked_only: bool = False) -> dict:
    repo = repo_root.resolve(strict=True)
    top = Path(git(repo, "rev-parse", "--show-toplevel").stdout.strip()).resolve(strict=True)
    if top != repo:
        raise ValueError("--repo-root must be the Git checkout top-level directory")

    head_proc = git(repo, "rev-parse", "--verify", "--end-of-options", "HEAD^{commit}", check=False)
    if head_proc.returncode != 0:
        sym = git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False)
        branch = sym.stdout.strip() if sym.returncode == 0 else ""
        location = f" (branch {branch!r} has an unborn HEAD)" if branch else ""
        raise ValueError(
            f"worktree snapshot requires an existing HEAD commit{location}: "
            "Countergreen refuses an empty-tree BASE because an empty tree contains no unchanged "
            "specification or interface (violating source_modified_by_head: false). "
            "Remedy: create at least one local BASE commit with the pinned specification/interface "
            "(no push required) before taking a worktree snapshot."
        )
    parent = head_proc.stdout.strip()
    head_tree = git(repo, "rev-parse", "--verify", f"{parent}^{{tree}}").stdout.strip()

    sparse = git(repo, "config", "--bool", "--get", "core.sparseCheckout", check=False)
    if sparse.returncode == 0 and sparse.stdout.strip().lower() == "true":
        raise ValueError("sparse checkouts are not supported for worktree snapshots")

    unmerged = git(repo, "ls-files", "-u").stdout.strip()
    if unmerged:
        raise ValueError("refusing snapshot while the index has unmerged conflict entries")

    submodules = git(repo, "submodule", "status", "--recursive", check=False)
    if submodules.returncode == 0:
        for line in submodules.stdout.splitlines():
            if line and line[0] in ("+", "-", "U"):
                raise ValueError(f"refusing snapshot with dirty or uninitialized submodule: {line.strip()}")

    index_rel = git(repo, "rev-parse", "--git-path", "index").stdout.strip()
    real_index = Path(index_rel) if os.path.isabs(index_rel) else (repo / index_rel)
    head_date = git(repo, "show", "-s", "--format=%cI", parent).stdout.strip()

    with tempfile.TemporaryDirectory(prefix=".cg-wt-index-") as tmp:
        temp_index = Path(tmp) / "index"
        idx_env = {"GIT_INDEX_FILE": str(temp_index)}
        if real_index.is_file():
            shutil.copy2(real_index, temp_index)
        else:
            git(repo, "read-tree", parent, env=idx_env)
        if tracked_only:
            git(repo, "add", "-u", "--", ".", env=idx_env)
        else:
            git(repo, "add", "-A", "--", ".", env=idx_env)
        tree = git(repo, "write-tree", env=idx_env).stdout.strip()

    if tree == head_tree:
        return {
            "head": parent,
            "tree": head_tree,
            "parent": parent,
            "origin": "committed_head",
            "reachable": True,
        }

    commit_env = {
        "GIT_AUTHOR_NAME": "Countergreen Snapshot",
        "GIT_AUTHOR_EMAIL": "snapshot@countergreen.invalid",
        "GIT_COMMITTER_NAME": "Countergreen Snapshot",
        "GIT_COMMITTER_EMAIL": "snapshot@countergreen.invalid",
        "GIT_AUTHOR_DATE": head_date,
        "GIT_COMMITTER_DATE": head_date,
    }
    sha = git(
        repo, "commit-tree", tree, "-p", parent, "-m", "countergreen worktree snapshot",
        env=commit_env,
    ).stdout.strip()
    return {
        "head": sha,
        "tree": tree,
        "parent": parent,
        "origin": "worktree_snapshot",
        "reachable": False,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo-root", type=Path, required=True, help="Git checkout top-level directory")
    parser.add_argument("--tracked-only", action="store_true",
                        help="snapshot tracked edits and deletions only (omit untracked files)")
    parser.add_argument("--sha-only", action="store_true", help="print only the resolved commit SHA")
    args = parser.parse_args(argv)
    try:
        result = snapshot(args.repo_root, tracked_only=args.tracked_only)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"worktree-snapshot: {error}", file=sys.stderr)
        return 1
    if args.sha_only:
        print(result["head"])
    else:
        print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
