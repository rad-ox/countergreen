#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Export an offline evidence/1 envelope from a native replay and trusted runner manifest."""

import argparse
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas" / "evidence" / "1"
PINS = {
    "envelope.schema.json": "cac6c97fcb2129542e375431cea4b2765c0aa57f8524b5be29be7ca9da614a08",
    "countergreen.replay@1.schema.json": "f232478ee36e0b4d7db01e5e781fac5afc34d901e8cb1e8cd74fbdd64c98a45a",
    "countergreen.replay@2.schema.json": "7b0a48e9429d7838a40a05566019a03c0ff6b77daa4fa5b6d483f3b9c304bc72",
    "registry.json": "d5759fc3dfe49dc86075728afc545287e8df1c16b07b89502b969fec968e05fe",
}
SCHEMA = "evidence/1"
PROFILE = "countergreen.replay@2"
MAX_INPUT = 16 * 1024 * 1024
MAX_ENVELOPE = 1024 * 1024  # DRIFT evidence input limit, including the newline.
HEX = r"[0-9a-f]{64}"
REV = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
UTC = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
RELS = ("derived_from", "supports", "qualifies", "contradicts", "revokes", "supersedes")
PROTECTED = (".drift", ".drift-work")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


@contextmanager
def parent_fd(path, *, protected=()):
    # Walk without normalization (even a symlink followed by ".." is unsafe).
    parts = os.path.join(os.getcwd(), path).split("/")
    if parts[-1] in ("", ".", "..") or any(p in protected for p in parts):
        raise OSError(f"{path}: unsafe path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open("/", flags)
    try:
        for part in filter(None, parts[:-1]):
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory, parts[-1]
    finally:
        os.close(directory)


def read_once(path, *, protected=()):
    with parent_fd(path, protected=protected) as (directory, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"{path}: expected a regular file")
        require(info.st_size <= MAX_INPUT, f"{path}: exceeds 16 MiB")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_INPUT + 1)
    finally:
        os.close(fd)
    require(len(data) <= MAX_INPUT, f"{path}: exceeds 16 MiB")
    return data


def check_pins():
    for name, digest in PINS.items():
        try:
            data = read_once(SCHEMAS / name)
        except OSError as exc:
            raise ValueError(f"cannot read pinned schema {name}: {exc}") from exc
        require(sha256(data).hexdigest() == digest, f"schema pin mismatch: {name}")


def unique_pairs(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def invalid_constant(token):
    raise ValueError(f"invalid JSON constant {token}")


def decode(raw, label):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs,
                           parse_constant=invalid_constant)
        require(isinstance(value, dict), "expected a JSON object")
        return value
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label}: {exc}") from exc


def nonempty(value):
    return isinstance(value, str) and bool(value)


def strings(manifest, key, *, optional=False):
    value = manifest.get(key, [] if optional else None)
    require(isinstance(value, list) and all(map(nonempty, value)),
            f"manifest.{key}: expected a list of non-empty strings")
    return value


def timestamp(value, field):
    require(matches(UTC, value), f"manifest.{field}: expected UTC YYYY-MM-DDThh:mm:ssZ")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"manifest.{field}: invalid UTC timestamp") from exc


def utf16(value):
    return value.encode("utf-16-be")


def canonical_manifest(manifest, witness_digest):
    # Canonical experimental manifest for univocal context.execution across exporters & adapters.
    return {
        "base_rev": manifest["base_rev"],
        "head_rev": manifest["head_rev"],
        "issuer": manifest["issuer"],
        "observed_at": manifest["observed_at"],
        "origins": sorted(set(manifest["origins"]), key=utf16),
        "policy_sha256": manifest["policy_sha256"],
        "scope": manifest["scope"],
        "subject_id": manifest["subject_id"],
        "valid_until": manifest["valid_until"],
        "witness_sha256": witness_digest,
    }


def envelope(witness, manifest, witness_digest):
    issuer, subject, scope = (manifest.get(k) for k in ("issuer", "subject_id", "scope"))
    require(nonempty(issuer), "manifest.issuer: expected a non-empty string")
    require(nonempty(subject), "manifest.subject_id: expected a non-empty string")
    require(isinstance(scope, dict) and scope.keys() == {"domain", "environment", "quantifier"}
            and nonempty(scope["domain"]) and nonempty(scope["environment"])
            and scope["quantifier"] in ("single", "tested_cases", "bounded"),
            "manifest.scope: expected domain, environment and a bounded quantifier")
    observed = timestamp(manifest.get("observed_at"), "observed_at")
    require("valid_until" in manifest, "manifest.valid_until is required (may be null)")
    until = manifest["valid_until"]
    if until is not None:
        require(timestamp(until, "valid_until") > observed, "manifest.valid_until must follow observed_at")

    base, head = manifest.get("base_rev"), manifest.get("head_rev")
    require(matches(REV, base) and matches(REV, head) and len(base) == len(head),
            "manifest revisions must be full lowercase Git IDs using the same hash algorithm")
    subj = witness["subject"]
    require(subj.get("base_rev") == base and subj.get("head_rev") == head,
            "manifest revisions do not match witness.subject revisions")
    git_prefix = "git:sha1:" if len(head) == 40 else "git:sha256:"
    policy = witness["policy"]["policy_sha256"]
    require(manifest.get("policy_sha256") == policy, "manifest.policy_sha256 does not match witness")
    require("witness_sha256" not in manifest or manifest["witness_sha256"] == witness_digest,
            "manifest.witness_sha256 mismatch")

    origins = strings(manifest, "origins")
    deps = manifest.get("deps", [])
    require(isinstance(deps, list), "manifest.deps: expected a list")
    edges = set()
    for dep in deps:
        require(isinstance(dep, dict) and dep.keys() == {"rel", "ref"}
                and dep["rel"] in RELS and matches(f"sha256:{HEX}", dep["ref"]),
                "manifest.deps: expected a valid relation and evidence ID")
        edges.add((dep["rel"], dep["ref"]))
    exec_digest = sha256(canonical(canonical_manifest(manifest, witness_digest)).encode("utf-8")).hexdigest()
    conc = witness["conclusion"]
    return {
        "schema": SCHEMA, "profile": PROFILE, "issuer": issuer,
        "subject": {"id": subject, "snapshot": git_prefix + head, "scope": scope},
        "context": {"policy": f"sha256:{policy}", "execution": f"sha256:{exec_digest}"},
        "observed_at": manifest["observed_at"], "valid_until": until,
        "origins": sorted(set(origins), key=utf16),
        "deps": [{"rel": rel, "ref": ref} for rel, ref in sorted(edges)],
        "native": [{"role": "witness", "digest": f"sha256:{witness_digest}", "media_type": "application/json"}],
        "result": {
            "base": git_prefix + base,
            "replay_status": conc["replay_status"],
            "semantic_status": conc["semantic_status"],
            "head_result": conc["head_result"],
            "base_relation": conc["base_relation"],
            "positive_control": conc["positive_control"],
            "completion_state": conc["completion_state"],
        },
        "assumptions": strings(manifest, "assumptions", optional=True),
        "limitations": strings(manifest, "limitations", optional=True),
    }


def canonical(value):
    # This profile has only objects, arrays, strings and null; no number conversion is needed.
    if isinstance(value, dict):
        return "{" + ",".join(canonical(k) + ":" + canonical(value[k]) for k in sorted(value, key=utf16)) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(canonical, value)) + "]"
    if value is None or isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    raise ValueError("unexpected type in evidence envelope")


def immutable_copy(work, name, data):
    path = Path(work) / name
    path.write_bytes(data)
    path.chmod(0o400)
    return path


def verify_signature(args, work, issuer, external_id):
    require(issuer == args.expected_issuer, "manifest.issuer does not match --expected-issuer")
    try:
        trust = read_once(args.trust_root, protected=(*PROTECTED, "config.toml"))
        signature = read_once(args.sig_file)
        # Like DRIFT without --verify-time, do not use wall clock for temporal signer bounds.
        require(not any(not line.startswith("#") and ('valid-before="' in line or 'valid-after="' in line)
                        for line in map(str.strip, trust.decode("utf-8").splitlines())),
                "temporal allowed_signers entries require a pinned verification time")
        trust_path = immutable_copy(work, "allowed_signers", trust)
        sig_path = immutable_copy(work, "receipt.sshsig", signature)
        checked = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-q", "-n", SCHEMA, "-s", str(sig_path),
             "-f", str(trust_path), "-I", issuer],
            input=f"{SCHEMA}:{external_id}".encode("ascii"), capture_output=True, timeout=15,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"cannot verify detached sshsig: {exc}") from exc
    require(checked.returncode == 0, "detached sshsig invalid or signer unauthorized")


def safe_rel_path(rel):
    parts = rel.split("/") if isinstance(rel, str) else []
    return bool(parts) and all(p and p not in (".", "..") and "\\" not in p and "\x00" not in p for p in parts)


def export(args):
    check_pins()
    bundle_dir = getattr(args, "dir", None)
    witness_arg = getattr(args, "witness", None)
    require(bool(bundle_dir) != bool(witness_arg), "supply exactly one of --witness or --dir")
    witness_path = os.path.join(bundle_dir, "witness.json") if bundle_dir else witness_arg
    raw = {}
    for label, path in (("witness", witness_path), ("manifest", args.manifest), ("blob", args.blob)):
        if path is not None:
            try:
                raw[label] = read_once(path)
            except FileNotFoundError as exc:
                raise ValueError(f"missing {label}: {path}") from exc
    witness, manifest = (decode(raw[k], k) for k in ("witness", "manifest"))
    require(witness.get("schema") == "countergreen.witness/2", "witness: expected countergreen.witness/2")
    require("owner_decision" in witness and witness["owner_decision"] is None,
            "witness: owner_decision must be null")
    pol = witness.get("policy")
    require(isinstance(pol, dict) and matches(HEX, pol.get("policy_sha256")),
            "witness.policy.policy_sha256: strict replay policy digest required")
    witness_digest = sha256(raw["witness"]).hexdigest()
    attachments_raw = {}
    if bundle_dir is not None:
        for att in witness.get("attachments") or []:
            if isinstance(att, dict) and safe_rel_path(att.get("rel_path")):
                rel = att["rel_path"]
                try:
                    attachments_raw[rel] = read_once(os.path.join(bundle_dir, rel))
                except FileNotFoundError as exc:
                    raise ValueError(f"missing bundle attachment {rel}") from exc
    verify_files = runpy.run_path(str(ROOT / "verifier" / "cg_verify.py"))["verify_files"]
    if any(part in PROTECTED for part in Path.cwd().parts):
        raise OSError("private verification copies cannot be staged in a protected directory")
    with TemporaryDirectory(prefix=".evidence-export-", dir=os.curdir) as work:
        wpath = immutable_copy(work, "witness.json", raw["witness"])
        immutable_copy(work, "manifest.json", raw["manifest"])
        bpath = immutable_copy(work, "oracle.blob", raw["blob"]) if "blob" in raw else None
        staged_bundle = None
        if bundle_dir is not None:
            staged_bundle = Path(work)
            for rel, data in attachments_raw.items():
                dest = staged_bundle / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                dest.chmod(0o400)
        checked = verify_files(None if staged_bundle is not None else wpath, staged_bundle, bpath)
        require(checked["ok"] is True, "native verification failed: " + "; ".join(checked["errors"]))
        oracle_obj = witness.get("oracle") or {}
        cites_blob = any(oracle_obj.get(k) is not None for k in ("blob_rev", "blob_path", "blob_sha256"))
        has_bundle_blob = any(
            isinstance(a, dict) and a.get("role") == "oracle_blob" and a.get("rel_path") in attachments_raw
            for a in (witness.get("attachments") or [])
        )
        if cites_blob:
            require("blob" in raw or has_bundle_blob, "witness cites a blob source: supply --blob or --dir")
        document = envelope(witness, manifest, witness_digest)
        encoded = canonical(document).encode("utf-8")
        require(len(encoded) + 1 <= MAX_ENVELOPE, "envelope exceeds DRIFT's 1 MiB evidence input limit")
        external_id = "sha256:" + sha256(b"evidence/1\x00" + encoded).hexdigest()
        if args.sig_file is not None:
            verify_signature(args, work, document["issuer"], external_id)
    return encoded + b"\n", external_id


def write_new(path, data):
    with parent_fd(path, protected=PROTECTED) as (directory, name):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            created = os.fstat(fd)
            try:
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(data)
            except OSError:
                try:
                    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if os.path.samestat(created, current):
                        os.unlink(name, dir_fd=directory)
                except FileNotFoundError:
                    pass
                raise
        finally:
            os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Supply a manifest from the trusted runner. An unsigned export does not authenticate it.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--witness", help="path to countergreen.witness/2 JSON")
    source.add_argument("--dir", help="path to countergreen.witness/2 CAS bundle directory")
    for name in ("manifest", "blob", "out", "sig-file", "trust-root", "expected-issuer"):
        parser.add_argument(f"--{name}", required=name == "manifest")
    parser.add_argument("--print-id", action="store_true", help="print the external ID on stderr after export")
    args = parser.parse_args(argv)
    signature_args = (args.sig_file, args.trust_root, args.expected_issuer)
    if any(v is not None for v in signature_args) and not all(signature_args):
        parser.error("--sig-file, --trust-root and --expected-issuer must be supplied together")
    try:
        data, external_id = export(args)
        if args.out is None:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        else:
            write_new(args.out, data)
    except OSError as exc:
        print(f"export_evidence.py: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"export_evidence.py: {exc}", file=sys.stderr)
        return 1
    if args.print_id:
        print(external_id, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
