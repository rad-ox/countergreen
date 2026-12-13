#!/usr/bin/env python3
"""Self-contained 5-second false-green demo for COUNTERGREEN (MIT, stdlib only).

Creates an ephemeral Git repository with a green test suite that misses a real
truthiness regression (`rate = rate or 10` breaking `rate=0`), runs `cg intake
--as md`, replays a minimal candidate test via `scripts/review_replay.py`, and
verifies V <-> MIT parity offline. Leaves zero files in the working directory.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import review_card

SPEC_DOC = (
    "# Pricing Rules\n\n"
    "Zero discounts must preserve the original subtotal without falling back to the default rate.\n\n"
    "Contract accounts may apply custom schedules unless overridden by campaign caps.\n"
)

BASE_CODE = (
    "def apply_discount(subtotal: int, rate: int | None = None) -> int:\n"
    "    pct = 10 if rate is None else rate\n"
    "    return subtotal - (subtotal * pct // 100)\n"
)

HEAD_CODE = (
    "def apply_discount(subtotal: int, rate: int | None = None) -> int:\n"
    "    pct = rate or 10\n"
    "    return subtotal - (subtotal * pct // 100)\n"
)

SUITE_CODE = (
    "from pricing import apply_discount\n"
    "assert apply_discount(100) == 90\n"
    "assert apply_discount(100, 25) == 75\n"
    'print("TAP version 14")\n'
    'print("1..2")\n'
    'print("ok 1 - default discount applies 10 percent")\n'
    'print("ok 2 - explicit 25 percent discount applies")\n'
)

CANDIDATE_CODE = (
    "from pricing import apply_discount\n"
    "ctrl = apply_discount(100, 25)\n"
    "got = apply_discount(100, 0)\n"
    'print("TAP version 14")\n'
    'print("1..2")\n'
    "if ctrl == 75:\n"
    '    print("ok 1 - control_rate25")\n'
    "else:\n"
    '    print("not ok 1 - control_rate25")\n'
    '    print(f"# expected 75, got {ctrl}")\n'
    "if got != 100:\n"
    '    print("not ok 2 - zero_discount_keeps_subtotal")\n'
    '    print("  ---")\n'
    '    print(f"  message: AssertionError: apply_discount(100, 0) == {got}, expected 100")\n'
    '    print("  ...")\n'
    "    raise SystemExit(1)\n"
    'print("ok 2 - zero_discount_keeps_subtotal")\n'
    "if ctrl != 75:\n"
    "    raise SystemExit(1)\n"
)


def git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Countergreen Demo",
        "GIT_AUTHOR_EMAIL": "demo@example.invalid",
        "GIT_COMMITTER_NAME": "Countergreen Demo",
        "GIT_COMMITTER_EMAIL": "demo@example.invalid",
    }
    res = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        env=env, text=True, capture_output=True, check=True, timeout=30,
    )
    return res.stdout.strip()


def resolve_cg(explicit: Path | None) -> Path:
    candidates = [explicit] if explicit else [
        ROOT / "bin/cg",
        ROOT / ".build/cg",
        Path(shutil.which("cg")) if shutil.which("cg") else None,
    ]
    for path in candidates:
        if path and path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    raise FileNotFoundError(
        "could not find executable `cg`; run `./install.sh` or pass `--cg-bin PATH`"
    )


def resolve_sandbox_and_python(cg: Path, requested: str | None) -> tuple[str, str, str | None]:
    """Never silently fall back to local_trusted; fail closed unless explicitly chosen or qualified."""
    res = subprocess.run([str(cg), "doctor", "--json"], text=True, capture_output=True, timeout=15)
    hermetic_ok = False
    if res.returncode == 0:
        try:
            hermetic_ok = (json.loads(res.stdout).get("runtime") or {}).get("hermetic_qualified") is True
        except ValueError:
            hermetic_ok = False
    py = Path(sys.executable).resolve()
    home = Path.home().resolve()
    if requested == "local_trusted":
        return "local_trusted", str(py), "Explicit --sandbox-profile local_trusted selected."
    if hermetic_ok:
        if not py.is_relative_to(home):
            return "hermetic", str(py), None
        sys_py = Path("/usr/bin/python3")
        if sys_py.is_file() and os.access(sys_py, os.X_OK) and not sys_py.resolve().is_relative_to(home):
            return (
                "hermetic",
                str(sys_py.resolve()),
                f"Active Python ({py}) lives under $HOME; using {sys_py.resolve()} for hermetic bwrap "
                f"(for your venv, pass --mount-ro {py.parent}:/opt/venv).",
            )
        raise RuntimeError(
            f"hermetic bwrap is qualified but active Python ({py}) lives under $HOME, which bwrap hides. "
            f"Pass --mount-ro {py.parent}:/opt/venv or explicitly opt in with --sandbox-profile local_trusted."
        )
    if requested == "hermetic":
        raise RuntimeError("hermetic bwrap is not qualified on this host (`cg doctor --json`).")
    raise RuntimeError(
        "hermetic bwrap is not qualified on this host (`cg doctor --json`); refusing silent fallback to "
        "local_trusted. Re-run with `--sandbox-profile local_trusted` on an owner-authorized host or "
        "use the decoupled CI prover (`templates/workflows/countergreen-shadow.yml`)."
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--cg-bin", type=Path, help="path to cg binary (default: bin/cg, .build/cg, or PATH)")
    parser.add_argument("--sandbox-profile", choices=("hermetic", "local_trusted"),
                        help="replay sandbox profile (hermetic required by default; no silent fallback)")
    parser.add_argument("--verbose", action="store_true", help="also print raw CI TAP and cg intake brief after L0 card")
    parser.add_argument("--json", action="store_true", help="print only the verified replay JSON summary")
    args = parser.parse_args(argv)

    cg = resolve_cg(args.cg_bin)
    try:
        profile, py_exe, sandbox_note = resolve_sandbox_and_python(cg, args.sandbox_profile)
    except RuntimeError as exc:
        print(f"cg-demo: {exc}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="cg-demo-") as tmp:
        work = Path(tmp).resolve()
        repo = work / "demo-repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main", "--template=")
        (repo / "docs").mkdir()
        (repo / "tests").mkdir()
        (repo / "docs/pricing.md").write_text(SPEC_DOC, encoding="utf-8")
        (repo / "pricing.py").write_text(BASE_CODE, encoding="utf-8")
        (repo / "tests/test_pricing.py").write_text(SUITE_CODE, encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "Initial pricing module")
        base_sha = git(repo, "rev-parse", "HEAD")

        # Introduce the false-green PR: `rate = rate or 10` silently breaks rate=0 while CI stays green.
        (repo / "pricing.py").write_text(HEAD_CODE, encoding="utf-8")
        git(repo, "commit", "-qam", "Refactor apply_discount default")
        head_sha = git(repo, "rev-parse", "HEAD")

        # 1. Confirm ordinary CI passes on HEAD (false green!).
        suite_run = subprocess.run(
            [py_exe, "-B", "tests/test_pricing.py"],
            cwd=repo, env={**os.environ, "PYTHONPATH": str(repo)},
            text=True, capture_output=True, timeout=30,
        )
        if suite_run.returncode != 0:
            raise RuntimeError(f"demo baseline unexpectedly failed: {suite_run.stderr}")

        # 2. Run deterministic pre-hypothesis intake (--as md).
        intake = subprocess.run(
            [str(cg), "intake", "--repo-root", str(repo), "--base-ref", base_sha,
             "--head-ref", head_sha, "--as", "md"],
            text=True, capture_output=True, check=True, timeout=30,
        )

        # 3. Replay candidate test against unchanged BASE oracle docs/pricing.md:3 with V <-> MIT parity.
        cand_src = work / "test_zero_discount.py"
        cand_src.write_text(CANDIDATE_CODE, encoding="utf-8")
        out_dir = work / "replay-out"
        replay_env = {**os.environ, "PYTHONPATH": "."}
        replay = subprocess.run(
            [
                py_exe, "-B", str(ROOT / "scripts/review_replay.py"),
                "--cg-bin", str(cg),
                "--verifier-bin", str(ROOT / "verifier/cg_verify.py"),
                "--repo-root", str(repo),
                "--base-ref", base_sha,
                "--head-ref", head_sha,
                "--test-cmd", f"{py_exe} -B tests/test_pricing.py",
                "--adapter", "tap",
                "--sandbox-profile", profile,
                "--env-set", "PYTHONPATH=.",
                "--candidate-file", f"tests/test_zero_discount.py={cand_src}",
                "--candidate-cmd", f"{py_exe} -B tests/test_zero_discount.py",
                "--candidate-summary", "apply_discount(100, 0) returns 90 instead of 100 while CI stays green.",
                "--control-test-id", "control_rate25",
                "--expected-source-kind", "doc",
                "--oracle", "docs/pricing.md:3",
                "--repeats", "2",
                "--out-dir", str(out_dir),
            ],
            env=replay_env, text=True, capture_output=True, timeout=60,
        )
        if replay.returncode != 0:
            sys.stderr.write(replay.stderr)
            return replay.returncode
        summary = json.loads(replay.stdout)
        card = (out_dir / "card.md").read_text(encoding="utf-8")

        if args.json:
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0

        if sandbox_note:
            print(f"[sandbox] {sandbox_note}\n")
        # L0-first: lead directly with the 15-second Review Card punchline!
        print(review_card.render_terminal_l0(card))
        print(
            f"\n[verified V == MIT · sandbox={profile} · wall={summary['wall_s']}s · "
            "re-run with --verbose for raw CI TAP and cg intake brief]"
        )
        if args.verbose:
            print("\n=== Ordinary CI on PR HEAD (False Green) ===")
            print(suite_run.stdout.strip())
            print("\n=== Deterministic Intake (`cg intake --as md`) ===")
            print(intake.stdout.strip())
            print("\n=== Full Review Card (L0 + L1 + L2) ===")
            print(card.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
