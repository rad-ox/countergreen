# Security

## Trust boundaries

- **A Git worktree is not a sandbox.** `local_trusted` replay runs repository
  commands as the local user. Use it only with trusted code and inputs.
- `hermetic` requires qualified Bubblewrap. It and Enterprise `untrusted_pr`
  use explicit guest environment allowlists rather than inheriting the host
  environment or `PATH`. Secret-like keys such as `GITHUB_TOKEN` and loader or
  startup keys such as `LD_PRELOAD` and `NODE_OPTIONS` are rejected, even when
  explicitly requested. Do not put credentials in command arguments, checked-in
  files, images, or read-only mounts.
- Enterprise `untrusted_pr` requires a qualified rootless OCI runtime, a locally
  available tagged or digest-pinned image, and explicit memory, CPU and PID
  limits. There is no host or Bubblewrap fallback and no implicit image pull.
  The container has no network, a read-only root filesystem, dropped
  capabilities, no new privileges, scratch mounts, and explicitly requested
  read-only mounts. Use operator-controlled images, runtime configuration, and
  Git metadata. Rootless OCI shares the host kernel; it is not VM isolation.
  Treat an unverified cleanup as an infrastructure failure.
- OpenSSH signatures authenticate the bytes bound by a policy bundle or
  attestation against a separately trusted key. They do not prove semantic
  correctness, validate an oracle, or imply owner approval. When enforcing signed
  policy, supply the trust root and expected signer explicitly; if the runner
  is bound, the exact runner bytes are required too.

## Reporting

Review records and diagnostics locally before sharing; output from tests can
contain sensitive data even when the environment blocklist is enforced. Report
suspected security issues privately to the maintainers with a redacted local
description. Do not post secrets, private repositories, or raw receipts in a
public issue.
