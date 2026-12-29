# Countergreen Free on GitHub Actions

Add one step to a pull request job that can already run your tests:

```yaml
name: Tests
on: pull_request
permissions: { contents: read }

jobs:
  test:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          fetch-depth: 2 # the merge commit and its base
          persist-credentials: false
      # ... set up your language and install dependencies ...
      - uses: rad-ox/countergreen@<40-char-sha> # v0.5.0
```

The default `mode: check` runs the base branch's test files against the pull request's
code. If they fail there but pass on the base, and the pull request's own suite is green,
the step reports a **possible false green**. It writes a warning annotation and a job
summary, and it does not fail the job for a finding: an edited test can be an intended
contract change, and only the owner can tell. To gate on it, read the outputs in a later step.

| Output (`check`) | Meaning |
|---|---|
| `check-verdict` | `base_tests_pass`, `preexisting_failure`, `inconclusive`, `base_tests_incompatible`, or `base_tests_fail`. |
| `false-green-candidate` | `'true'` when BASE tests fail on HEAD while HEAD's own suite passes. |
| `verified` | `'true'` once the MIT verifier re-derived the same verdict. |

**This mode executes repository tests**, exactly like your normal test job. It passes no
tokens or runner command files to them, uses private copies, and calls no GitHub API. It uses
`hermetic` isolation when `bwrap` is available and can see your tools, otherwise
`local_trusted`, which is not a security boundary; the summary names the profile used. Keep
`persist-credentials: false` and give the job no secrets or write permissions.
Python, Node, Go, Cargo, V, Maven and Gradle projects are detected at the workspace root.

Published releases pin the matching tarball by SHA-256 inside `action.yml`. Pin the action
itself by commit, because a release tag can be moved.

## Advisory mode

`mode: advisory` runs intake on a checked-out diff and no repository code. Replace `<40-char-sha>`
with a reviewed commit in the public action repository and `<64-hex-tarball-sha256>`
with the digest of the independently verified release tarball. Review and pin both:
a release tag and its `SHA256SUMS` can be republished together. The action also
requires the downloaded tarball and its release checksum to match your pin.

```yaml
name: Countergreen advisory
on: pull_request
permissions: { contents: read }

jobs:
  advisory:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    continue-on-error: true # Do not make advisory findings a required check.
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: rad-ox/countergreen@<40-char-sha>
        id: countergreen
        with:
          mode: advisory
          version: '0.5.0'
          sha256: '<64-hex-tarball-sha256>'
          # Optional: triage an existing report; this action does not generate it.
          # triage-report: reports/mutation.json
          # triage-format: stryker
```

| Input | Default / contract |
|---|---|
| `mode` | `check`; or `advisory`, `verifier`. |
| `version`, `sha256` | Pinned by published releases; override both together. SemVer without `v` and a 64-hex release tarball pin. |
| `repository` | `rad-ox/countergreen`; public `owner/name` using ASCII letters, digits, `.`, `_`, or `-`. |
| `base-ref`, `head-ref` | PR base SHA or `HEAD~1` (`check` prefers the merge commit's first parent); `HEAD`. Refs must resolve to commits in the local checkout. |
| `scope`, `max-spans` | Whole diff; `6`. Optional clean relative path prefix and integer in `1..200`. |
| `triage-report`, `triage-format` | Unset. Supply both: a regular file inside the workspace and `stryker`, `pit`, `mutmut`, or `cargo-mutants`. |
| `sandbox-profile` | Leave empty, or `hermetic` / `local_trusted` in `check` mode. `untrusted_pr` requires Enterprise OCI on a qualified runner and is refused by Free. |
| `byo-cg-path`, `byo-cg-sha256` | Unset. For offline use, supply a trusted, absolute, non-symlink Free binary and its separate 64-hex SHA-256. No download in this mode. |
| `write-summary` | `'true'`; set `'false'` to keep diff text out of the job summary. |

Use a checkout at the workspace root on a trusted runner with Bash, Python 3.8+,
and Git on a trusted `PATH`. Release downloads also need `curl` and Linux x86_64.
On a PR, `HEAD` is whichever commit checkout selected (usually the PR merge commit);
set `head-ref` to the PR head SHA if that is the diff you intend to review.

Every mode refuses `pull_request_target`. Advisory mode does not run repository tests, replay
commands, or mutate the checkout (including `.drift/` or `.drift-work/`). Do not
give the job write permissions or secrets. The action does not forward the ambient
GitHub tokens to `cg` or post PR comments. Only supply BYO binaries from trusted
runner storage, never from a PR checkout. For triage, supply a report for the
checked-out files; triage reads the working tree, not the `head-ref` snapshot.

On success in advisory mode, `intake-ok` and `advisory-only` are `'true'`; `doctor-json` reports
the edition and hermetic qualification. That qualification is informational,
not replay evidence. Input and command failures still fail the action. The summary
is **Advisory Only · `owner_decision: null`**; temporary files are removed. For
trusted manual `workflow_dispatch` replay, use the
[shadow review workflow](../../templates/workflows/countergreen-shadow.yml).
