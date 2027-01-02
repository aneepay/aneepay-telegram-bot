"""Validate vendored AneePay webhook contract, checksums and golden HMAC vectors."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import sys
from pathlib import Path
from typing import Any

PIN_RE = re.compile(r"^[0-9a-f]{40}$")
HEX_SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")
CHECKSUMS_FILE = "SHA256SUMS"
WEBHOOKS_DIR = "webhooks"
EXPECTED_HEADER = "X-AneePay-Signature"
EXPECTED_ALGORITHM = "HMAC-SHA256"
EXPECTED_ENCODING = "hex"
CHECKSUM_FIELD_COUNT = 2


class ContractError(ValueError):
    """Vendored contract failed an integrity or content check."""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"cannot read {path}: {exc}") from exc


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(_read_text(path))
    except json.JSONDecodeError as exc:
        raise ContractError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ContractError(f"{path} must contain a JSON object")
    return payload


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _files_under(root: Path) -> list[Path]:
    if not root.is_dir():
        raise ContractError(f"directory does not exist: {root}")
    return sorted(path.relative_to(root) for path in root.rglob("*") if path.is_file())


def _validate_pin_and_version(contracts_dir: Path) -> str:
    pin = _read_text(contracts_dir / "PINNED_COMMIT").strip()
    if not PIN_RE.fullmatch(pin):
        raise ContractError(f"PINNED_COMMIT must be a full lowercase commit SHA, got {pin!r}")
    version = _read_text(contracts_dir / "VERSION").strip()
    if not version.isdigit():
        raise ContractError(f"VERSION must be a positive integer, got {version!r}")
    schema_path = contracts_dir / WEBHOOKS_DIR / "webhook-v2.schema.json"
    schema = _load_json_object(schema_path)
    schema_version = str(schema.get("x-contract-version"))
    if schema_version != version:
        raise ContractError(f"schema x-contract-version {schema_version!r} does not match VERSION {version!r}")
    if not str(schema.get("$id", "")).endswith(f"/webhook-v{version}.schema.json"):
        raise ContractError("schema $id does not reference the pinned schema version")
    return version


def _validate_checksums(contracts_dir: Path) -> None:
    checksums_path = contracts_dir / CHECKSUMS_FILE
    lines = [line for line in _read_text(checksums_path).splitlines() if line.strip()]
    recorded: dict[str, str] = {}
    for line in lines:
        parts = line.split(maxsplit=1)
        if len(parts) != CHECKSUM_FIELD_COUNT or not HEX_SIGNATURE_RE.fullmatch(parts[0]):
            raise ContractError(f"malformed checksum line: {line!r}")
        relative = parts[1].strip()
        if relative in recorded:
            raise ContractError(f"duplicate checksum entry: {relative}")
        recorded[relative] = parts[0]
    webhooks_dir = contracts_dir / WEBHOOKS_DIR
    actual_files = _files_under(webhooks_dir)
    actual = {f"{WEBHOOKS_DIR}/{path.as_posix()}" for path in actual_files}
    if set(recorded) != actual:
        missing = sorted(actual - set(recorded))
        extra = sorted(set(recorded) - actual)
        raise ContractError(f"checksum file set mismatch (missing={missing}, extra={extra})")
    for relative in sorted(actual):
        expected = _sha256(contracts_dir / relative)
        if recorded[relative] != expected:
            raise ContractError(f"checksum mismatch for {relative}")


def _extract_golden_secret(golden: dict[str, Any]) -> str:
    expected_metadata = (
        ("header", EXPECTED_HEADER),
        ("algorithm", EXPECTED_ALGORITHM),
        ("encoding", EXPECTED_ENCODING),
    )
    for key, expected in expected_metadata:
        if golden.get(key) != expected:
            raise ContractError(f"golden vector metadata mismatch: {key}")
    secret = golden.get("secret")
    if not isinstance(secret, str) or not secret:
        raise ContractError("golden vector secret must be a non-empty string")
    return secret


def _validate_golden_vectors(contracts_dir: Path) -> None:
    webhooks_dir = contracts_dir / WEBHOOKS_DIR
    golden = _load_json_object(webhooks_dir / "golden-hmac.json")
    secret = _extract_golden_secret(golden)
    vectors = golden.get("vectors")
    if not isinstance(vectors, list) or not vectors:
        raise ContractError("golden vectors must be a non-empty list")
    covered = {_validate_vector(webhooks_dir, secret, vector) for vector in vectors}
    fixtures = {f"fixtures/{path.name}" for path in _files_under(webhooks_dir / "fixtures")}
    if covered != fixtures:
        raise ContractError(f"golden fixtures mismatch: expected {sorted(fixtures)}, covered {sorted(covered)}")


def _validate_vector(webhooks_dir: Path, secret: str, vector: object) -> str:
    if not isinstance(vector, dict):
        raise ContractError("golden vector must be an object")
    fixture = vector.get("fixture")
    raw_body = vector.get("raw_body")
    signature = vector.get("signature")
    if not isinstance(fixture, str) or not isinstance(raw_body, str) or not isinstance(signature, str):
        raise ContractError("golden vector requires string fixture, raw_body and signature")
    if not HEX_SIGNATURE_RE.fullmatch(signature):
        raise ContractError(f"golden signature for {fixture} must be lowercase hex SHA-256")
    fixture_path = webhooks_dir / fixture
    raw_bytes = raw_body.encode("utf-8")
    if fixture_path.read_bytes() != raw_bytes:
        raise ContractError(f"golden raw_body differs from fixture bytes: {fixture}")
    expected = hmac.new(secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise ContractError(f"golden signature mismatch for {fixture}")
    return fixture


def _compare_with_source(contracts_dir: Path, source_dir: Path) -> None:
    vendored_dir = contracts_dir / WEBHOOKS_DIR
    vendored = _files_under(vendored_dir)
    source = _files_under(source_dir)
    if vendored != source:
        raise ContractError(
            f"vendored file set differs from source: vendored={list(map(str, vendored))}, "
            f"source={list(map(str, source))}"
        )
    for relative in vendored:
        if (vendored_dir / relative).read_bytes() != (source_dir / relative).read_bytes():
            raise ContractError(f"vendored file differs from source: webhooks/{relative.as_posix()}")


def run_checks(contracts_dir: Path, source_dir: Path | None = None) -> None:
    """Run all contract integrity checks, optionally comparing with a source copy."""
    _validate_pin_and_version(contracts_dir)
    _validate_checksums(contracts_dir)
    _validate_golden_vectors(contracts_dir)
    if source_dir is not None:
        _compare_with_source(contracts_dir, source_dir)


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run contract checks."""
    default_contracts = Path(__file__).resolve().parents[1] / "contracts"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contracts-dir", type=Path, default=default_contracts)
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Monorepo contracts/webhooks directory to compare with",
    )
    args = parser.parse_args(argv)
    try:
        run_checks(args.contracts_dir, args.source)
    except ContractError as exc:
        sys.stderr.write(f"contract check failed: {exc}\n")
        return 1
    sys.stdout.write("contract check passed\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
