# Webhook v2 contract

Single source of truth for the AneePay webhook v2 payload, fixtures and HMAC
golden vectors. The self-hosted merchant bot (`aneepay-telegram-bot`) vendors
this directory and pins its version.

- **Contract version:** `2` (`x-contract-version`)
- **Contract date:** `2026-12-27`
- **Schema:** [`webhook-v2.schema.json`](webhook-v2.schema.json), JSON Schema
  Draft 2020-12
- **Signature header:** `X-AneePay-Signature`
- **Algorithm:** HMAC-SHA256 over the raw request body bytes, lowercase hex
- **Secret:** the account `webhook_secret` from the AneePay dashboard

## Status and relation to v1

| Schema | Location | Status | Consumer |
| --- | --- | --- | --- |
| v1 | `docs/schemas/webhook-v1.schema.json` (served at `/schemas/webhook-v1.json`) | Legacy, frozen | Current Django outbox and legacy consumers |
| v2 | `contracts/webhooks/webhook-v2.schema.json` | Target contract for E4 | Self-hosted bot, future E2/E3/E9 events |

The current Django producer still sends v1 (`version: 1`, `status: "success"`).
The v1 schema does not allow `event_type`, so v1 stays unchanged as legacy and
v2 is the target contract. Consumers must accept both during the migration:

- a payload with `event_type` is parsed by the v2 schema;
- a v1 payload without `event_type` and with `status: "success"` is treated as
  `payment.confirmed`;
- a partial refund (`payment.refunded` with `is_full: false`) is acknowledged
  but must not revoke access.

After Django switches its outbox to v2 (E2/E3/E9), v1 is deprecated and
removed in a separate breaking change.

## Envelope v2

Every event is a JSON object with `additionalProperties: false` at the envelope
level and in every event variant. Common required fields:

| Field | Type | Description |
| --- | --- | --- |
| `version` | integer, `const: 2` | Contract version |
| `event_id` | string | Unique event id, never equal to `payment_id` |
| `event_type` | enum | `payment.confirmed`, `payment.refunded`, `subscription.cancelled` |
| `payment_id` | string UUID | AneePay payment id |
| `operation_id` | string uint128 | On-chain operation id (decimal string) |
| `timestamp` | string ISO-8601 UTC | Event time, `Z` suffix |

### Event-specific fields

- **`payment.confirmed`**: `tx_hash`, `chain_id` (integer), `network`
  (`polygon` | `amoy`), `is_sandbox` (boolean), `fee` (decimal string),
  `net_amount` (decimal string), optional `payouts` array of
  `{address, amount}` for split/batch payments.
- **`payment.refunded`**: `refund_id`, `refund_amount`, `payment_amount`,
  `is_full` (boolean).
- **`subscription.cancelled`**: `subscription_id`, `status`, optional `reason`.

Decimal amounts are strings matching `^\d+(?:\.\d+)?$`; `operation_id` is a
string matching `^(?:0|[1-9][0-9]*)$`.

### Bot state rules

- Unknown `payment_id`: persist the event, return `200`, do not grant access.
- `payment.refunded` before `payment.confirmed`: mark the payment refunded; a
  late confirmation must not grant access.
- `payment.refunded` with `is_full: true` and `subscription.cancelled` revoke
  access (`banChatMember`, then `unbanChatMember`).
- `payment.refunded` with `is_full: false` only records the event.
- Duplicate `event_id` is idempotent: `200` without reprocessing.

## Signature, delivery and response codes

1. The body is signed with HMAC-SHA256 over the exact raw bytes:
   `hexdigest(hmac(webhook_secret, raw_body))`.
2. Verify `X-AneePay-Signature` before parsing JSON, using a constant-time
   comparison.
3. Missing or invalid signature: `401`, the event is not stored.
4. Valid body: insert into `webhook_events` and return `200`; processing is
   asynchronous. Duplicate `event_id` returns `200` without a second write.
5. Malformed JSON: `400`. Unsupported `event_type`: `400`, or `200` with an
   `ignored` event record (consumers should prefer `200` + log for forward
   compatibility and `400` only for broken JSON).
6. Oversized body (over 1 MiB by default): `413`.

## Fixtures and golden HMAC vectors

`fixtures/` contains one file per event shape:

| Fixture | Meaning |
| --- | --- |
| `fixtures/payment.confirmed.json` | Confirmed payment v2 |
| `fixtures/payment.refunded.full.json` | Full refund (`is_full: true`) |
| `fixtures/payment.refunded.partial.json` | Partial refund (`is_full: false`) |
| `fixtures/subscription.cancelled.json` | Subscription cancellation/expiry |
| `fixtures/legacy-v1-success.json` | Current v1 webhook without `event_type` |

`golden-hmac.json` fixes a test-only secret, the exact raw body string of every
fixture (byte-for-byte equal to the fixture file) and the expected lowercase hex
signature. Changing one byte of the body must change the signature. Contract
tests live in `django/payment/tests/test_webhook_contract_v2.py`.

## Changing the contract

- Additive optional fields are allowed only within the same event type and must
  be reflected in the schema, fixtures and golden vectors; bump the contract
  date.
- Breaking changes (removing or renaming fields, changing types, adding
  required fields, new event types that consumers must handle) require a new
  contract version (`webhook-v3.schema.json`) and a transition period.
- Keep `additionalProperties: false`; do not silently widen existing variants.
- Update `contracts/webhooks/` in the main repository first, then sync the
  directory into the bot repository.

## Syncing to the bot repository

The bot repository keeps a vendored copy of this directory under
`contracts/webhooks/` plus a pin file (`contracts/PINNED_COMMIT` with the main
repository commit or release tag). Its CI compares the vendored copy with the
pinned main commit and runs contract tests over the fixtures and golden
vectors. Schema `$id` stays `https://aneepay.com/contracts/webhooks/webhook-v2.schema.json`;
no public HTTP endpoint is served for v2 in E4.
