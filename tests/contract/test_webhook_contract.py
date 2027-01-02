"""Contract tests over vendored fixtures, schema and golden HMAC vectors."""

import json
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from scripts.check_contract import ContractError, main, run_checks
from src.webhook.schemas import EventKind, parse_webhook_payload
from src.webhook.signature import SIGNATURE_HEADER, compute_signature, verify_signature

CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts"
WEBHOOKS_DIR = CONTRACTS_DIR / "webhooks"
GOLDEN_PATH = WEBHOOKS_DIR / "golden-hmac.json"
SCHEMA_PATH = WEBHOOKS_DIR / "webhook-v2.schema.json"

FIXTURE_EXPECTATIONS = [
    ("payment.confirmed.json", EventKind.PAYMENT_CONFIRMED, "payment.confirmed", None),
    ("payment.refunded.full.json", EventKind.PAYMENT_REFUNDED, "payment.refunded", True),
    ("payment.refunded.partial.json", EventKind.PAYMENT_REFUNDED, "payment.refunded", False),
    ("subscription.cancelled.json", EventKind.SUBSCRIPTION_CANCELLED, "subscription.cancelled", None),
    ("legacy-v1-success.json", EventKind.PAYMENT_CONFIRMED, "legacy", None),
]
V2_FIXTURES = [name for name, *_ in FIXTURE_EXPECTATIONS if not name.startswith("legacy")]
PAYMENT_ID = "c2a93320-9226-4b0d-a2d3-67ed94bc9a6a"


def _load_golden() -> dict:
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


def test_pin_and_version_metadata():
    pin = (CONTRACTS_DIR / "PINNED_COMMIT").read_text(encoding="utf-8").strip()
    version = (CONTRACTS_DIR / "VERSION").read_text(encoding="utf-8").strip()
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert len(pin) == 40
    assert all(char in "0123456789abcdef" for char in pin)
    assert version == "2"
    assert schema["x-contract-version"] == 2
    assert schema["x-contract-date"] == "2026-12-27"
    assert schema["$id"] == "https://aneepay.com/contracts/webhooks/webhook-v2.schema.json"


def test_checksums_and_golden_vectors_pass():
    run_checks(CONTRACTS_DIR)


def test_contract_check_cli_accepts_matching_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    source = tmp_path / "source"
    shutil.copytree(WEBHOOKS_DIR, source)

    assert main(["--source", str(source)]) == 0
    captured = capsys.readouterr()
    assert "contract check passed" in captured.out


@pytest.mark.parametrize("fixture_name", V2_FIXTURES)
def test_v2_fixtures_validate_against_schema(fixture_name: str):
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    fixture = json.loads((WEBHOOKS_DIR / "fixtures" / fixture_name).read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())

    errors = list(validator.iter_errors(fixture))
    assert errors == []


def test_schema_rejects_extra_envelope_property():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    fixture = json.loads((WEBHOOKS_DIR / "fixtures" / "payment.confirmed.json").read_text(encoding="utf-8"))
    fixture["unexpected"] = True
    validator = Draft202012Validator(schema)

    assert list(validator.iter_errors(fixture)) != []


def test_legacy_fixture_has_no_event_type():
    fixture = json.loads((WEBHOOKS_DIR / "fixtures" / "legacy-v1-success.json").read_text(encoding="utf-8"))

    assert "event_type" not in fixture
    assert fixture["status"] == "success"


@pytest.mark.parametrize(
    ("fixture_name", "kind", "event_type", "is_full"),
    FIXTURE_EXPECTATIONS,
)
def test_fixtures_parse_with_bot_rules(
    fixture_name: str,
    kind: EventKind,
    event_type: str,
    is_full: bool | None,
):
    raw_body = (WEBHOOKS_DIR / "fixtures" / fixture_name).read_bytes()

    parsed = parse_webhook_payload(raw_body)

    assert parsed.kind == kind
    assert parsed.event_type == event_type
    assert parsed.payment_id == PAYMENT_ID if event_type != "legacy" else parsed.event_id
    if event_type == "legacy":
        assert parsed.payment_id == PAYMENT_ID
    assert parsed.is_full is is_full


def test_golden_vectors_match_fixture_bytes_and_hmac():
    golden = _load_golden()

    assert golden["header"] == SIGNATURE_HEADER
    assert golden["algorithm"] == "HMAC-SHA256"
    assert golden["encoding"] == "hex"
    assert len(golden["vectors"]) == len(FIXTURE_EXPECTATIONS)

    for vector in golden["vectors"]:
        raw_body = vector["raw_body"].encode("utf-8")
        fixture_bytes = (WEBHOOKS_DIR / vector["fixture"]).read_bytes()
        signature = vector["signature"]

        assert raw_body == fixture_bytes
        assert compute_signature(golden["secret"], raw_body) == signature
        assert verify_signature(golden["secret"], raw_body, signature)


def test_single_byte_change_breaks_golden_signature():
    golden = _load_golden()
    vector = golden["vectors"][0]
    raw_body = vector["raw_body"].encode("utf-8")
    tampered = raw_body[:-1] + (b" " if raw_body[-1:] != b" " else b"\n")

    assert compute_signature(golden["secret"], tampered) != vector["signature"]
    assert not verify_signature(golden["secret"], tampered, vector["signature"])
    assert not verify_signature(golden["secret"], raw_body, vector["signature"][:-1] + "0")


def test_contract_check_detects_tampering(tmp_path: Path):
    contracts_copy = tmp_path / "contracts"
    shutil.copytree(CONTRACTS_DIR, contracts_copy)
    fixture_path = contracts_copy / "webhooks" / "fixtures" / "payment.confirmed.json"
    fixture_path.write_bytes(fixture_path.read_bytes() + b" ")

    with pytest.raises(ContractError):
        run_checks(contracts_copy)


def test_contract_check_detects_source_drift(tmp_path: Path):
    source = tmp_path / "source"
    shutil.copytree(WEBHOOKS_DIR, source)
    schema_path = source / "webhook-v2.schema.json"
    schema_path.write_bytes(schema_path.read_bytes() + b"\n")

    with pytest.raises(ContractError):
        run_checks(CONTRACTS_DIR, source)
