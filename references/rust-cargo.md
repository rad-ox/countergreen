# Rust and Cargo workflow (native adapters & MIT open surface)

Countergreen supports Rust/Cargo repositories both via **native structured adapters** (`--adapter cargo` and `--adapter cargo-nextest`) and via two standalone MIT helpers:

- **Native `--adapter cargo`:** parses merged `cargo test` stdout+stderr directly into canonical `package/target/test` IDs (unit tests `pkg/lib/<test>`, bin targets `pkg/main/<test>` or `pkg/bin:<name>/<test>`, integration tests `pkg/tests:<name>/<test>`, and doctests `pkg/doctest/<test>`). Classifies `ignored` tests as skipped (outside `executed_ids`; all-ignored yields `SKIP`), Rust assertion panics as `ASSERT_FAIL`, runtime panics (e.g. divide-by-zero, index out of bounds, `unwrap()` on `None`/`Err`) as `EXCEPTION_FAIL`, and crate compile/link errors as fail-closed `ERROR`.
- **Native `--adapter cargo-nextest`:** parses merged `cargo nextest run` output into canonical `package/target/test` IDs (`pkg/lib/<test>`, `pkg/<target>/<test>`, `pkg/doctest/<test>`). Preserves `SKIP` / ignored tests, deduplicates repeated `TRY N FAIL` retries to one deterministic `ASSERT_FAIL`/`EXCEPTION_FAIL`, fails closed (`ERROR`) on `FLAKY` retries that pass only on retry, and treats compile/build errors as `ERROR`.
- `scripts/cg_rust_scope.py`: plans an opt-in Cargo test scope from Git diff paths (or repeatable `--changed PATH`) and Cargo workspace metadata without writing profiles or test artifacts. The plan reflects the checkout's dependency graph, not BASE's graph.
- `scripts/reporters/cargo_tap.py`: standalone MIT fallback that converts an explicitly authorized `cargo test` invocation into flat TAP 14 for `--adapter tap`.

See also the minimal hermetic runner template in [cargo-hermetic.toml](../examples/runners/cargo-hermetic.toml).

## Native replay examples (`--adapter cargo` / `--adapter cargo-nextest`)

```sh
# Direct cargo test (merged stdout+stderr captured natively; canonical package/target/test IDs)
cg replay --repo-root checkout --base-ref "$BASE" --head-ref "$HEAD" \
  --test-cmd 'cargo test --offline' --adapter cargo \
  --sandbox-profile hermetic --repeats 2 --timeout 120 --max-output-bytes 2097152 ...

# Direct cargo-nextest (deduplicated retries, flaky-retry fail-closed ERROR, canonical IDs)
cg replay --repo-root checkout --base-ref "$BASE" --head-ref "$HEAD" \
  --test-cmd 'cargo nextest run --offline' --adapter cargo-nextest \
  --sandbox-profile hermetic --repeats 2 --timeout 120 --max-output-bytes 2097152 ...
```

## Scope planning (`scripts/cg_rust_scope.py`)

```sh
python3 -B scripts/cg_rust_scope.py \
  --repo-root checkout --base-ref "$BASE" --head-ref "$HEAD" \
  --cargo-home "$CARGO_CACHE_DIR" --as replay-args
```

- **Offline by default (`--offline`):** live discovery runs `cargo metadata --format-version 1 --offline --locked` (or reads pre-captured `--metadata-json FILE`), and every generated test command includes `cargo test --offline`. Supply pre-populated/vendored crates so replays stay reproducible without network access.
- **Reverse-dependent selection and fail-closed widening:** changes inside workspace members select those members and their transitive reverse dependents (`-p <pkg>`). Changes to `Cargo.lock`, root or member `Cargo.toml`, `.cargo/config[.toml]`, `rust-toolchain*`, `build.rs`, proc-macro or `custom-build` targets, unmapped `.rs` paths, or a missing/incomplete `resolve` graph widen to `--workspace`. Non-Rust diffs emit `mode: "none"` (empty `replay-args`; fail-closed `["false"]` in `runner-toml`).
- **Output formats (`--as`):** `json` (`countergreen.rust-scope/1`, including `intake_args` with one `--scope <prefix>` per impacted member because `cg intake` accepts one prefix per call), `runner-toml` (external runner profile with `adapter = "tap"`), or `replay-args` (shell-quoted flags for `cg replay` / `scripts/review_replay.py`).
- **Read-only `--cargo-home DIR`:** in `private` mode, emits `--mount-ro` into the sandbox and sets `CARGO_HOME` to the mounted path. Refuses symlink components, root or `..` segments, `:` in the source path, or any `credentials` / `credentials.toml` entry (recheck before reuse). Not allowed with `--target-mode shared`.

## Target-directory trade-off (`--target-mode`)

| Mode | Isolation & sandbox | Trade-off |
|---|---|---|
| `private` (default) | Sets `CARGO_TARGET_DIR=target` inside each ephemeral scratch worktree; works with `--sandbox-profile hermetic` and `--cargo-home`. | Clean phase isolation for untrusted or hermetic reviews; pays per-worktree compilation cost. |
| `shared` | Requires `--shared-target-dir DIR` outside `--repo-root`; forces `--sandbox-profile local_trusted` (`local_trusted_only: true`) and forbids `--cargo-home`. | Reuses build artifacts across phases for faster incremental compiles, but target artifacts cross replay phases—use only with trusted local code and toolchains. |

## TAP bridge (`scripts/reporters/cargo_tap.py`)

Invoke only with an explicit `--` separator and a `cargo` (optional `+toolchain` or leading `env`) `test` command:

```sh
python3 -B scripts/reporters/cargo_tap.py -- cargo test --offline -p my-crate
```

- **Only standard `libtest` output is supported; `cargo-nextest` is NOT supported.** `cargo_tap.py` rejects non-`cargo test` commands (such as `cargo nextest run`, exit 2) and parses only standard `libtest` blocks (`running N test(s)`, `test <name> ... ok|FAILED|ignored`, `test result: ...`). Non-`libtest` output (including `cargo-nextest` progress/summary lines), build/link errors, launch failures, zero executed tests, truncated blocks, or exit-code/report mismatches emit `Bail out!` so native replay classifies them as `ERROR` rather than fabricating a pass or assertion failure.
- **No fabricated target attribution:** across multiple test binaries or crates, each `libtest` block resets its failure diagnostics and emits verbatim test names as flat TAP points without inventing crate/target prefixes when two targets share a test name. Native `--adapter tap` preserves duplicate test-ID multiplicities as a multiset.
