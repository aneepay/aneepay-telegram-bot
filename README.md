# aneepay-telegram-bot

Self-hosted Telegram bot for AneePay merchants: a user follows the `/start <slug>`
deep link, pays on the AneePay hosted checkout page, receives a one-time invite
link to the channel, and loses access on a full refund or subscription
cancellation.

The bot runs in a single container: aiogram 3 long polling, an aiohttp HTTP server
for webhooks and `/health`, and a local SQLite database on the `/data` volume.
AneePay does not store buyers' Telegram identifiers.

## Features

- `/start <slug>` — verifies link ownership via `GET /links` (scope
  `payments:read`), reads `GET /links/{slug}`, prepares a payment via
  `POST /links/{slug}/prepare`, and shows an inline payment button pointing to
  `${CHECKOUT_BASE_URL}/pay/?payment_id=<id>`.
- A repeated `/start` or `/status` returns the same button for `pending` or the
  already issued invite for `paid`/`granted`; it does not create a new invite.
- `POST /webhooks/aneepay` — receives v2 webhooks (`event_type`) and legacy v1
  webhooks (`status: "success"`), verifying `X-AneePay-Signature` against the raw
  request body.
- Asynchronous event processing with deduplication by `event_id`, retries, and
  recovery after restarts.
- Automatic access granting (`createChatInviteLink`, `member_limit=1`, TTL
  `INVITE_TTL_HOURS`) and revocation (`banChatMember` → `unbanChatMember`) on a
  full refund and subscription cancellation. A partial refund does not revoke
  access.
- Manual revocation with a CLI command in the container:
  `python -m src.cli revoke <payment_id>`.

## Compatibility

The image/bot version and the webhook contract version are versioned independently.

| Bot / image | Webhook contract | Legacy v1 | Notes |
| --- | --- | --- | --- |
| `0.1.x` | v2 (`2026-12-27`, `contracts/VERSION=2`) | Yes | Target E4 version; contract pin `69ffeb6566e95780efdaf3cd7f3c31db8a640c57` |
| `< 0.1.0` | Not supported | — | Early development phases |

The contract pin is stored in `contracts/PINNED_COMMIT`, the version in
`contracts/VERSION`, and vendor file checksums in `contracts/SHA256SUMS`. The
vendored copy of `contracts/webhooks/` must be byte-for-byte identical to
`contracts/webhooks/` in the `aneepay-monorepo` main repository at the pinned
commit; CI verifies this.

## Quick start (Docker Compose)

1. Copy the template and fill in the required variables:

   ```bash
   cp .env.example .env
   # edit .env: BOT_TOKEN, CHANNEL_ID, ANEEPAY_API_KEY, WEBHOOK_SECRET,
   # PUBLIC_BASE_URL, CHECKOUT_BASE_URL, ANEEPAY_API_BASE_URL
   ```

2. Start the bot:

   ```bash
   docker compose up -d --build
   docker compose logs -f bot
   ```

3. Check the healthcheck:

   ```bash
   curl -fsS http://127.0.0.1:9000/health
   # {"status":"ok","polling":true,"db":true}
   ```

Use a specific semver image tag to update:

```bash
ANEEPAY_BOT_IMAGE=ghcr.io/aneepay/aneepay-telegram-bot:0.1.0 docker compose pull bot
docker compose up -d bot
```

## Setup checklist

- [ ] Create a bot via [@BotFather](https://t.me/botfather) and get `BOT_TOKEN`.
- [ ] Add the bot to the merchant's Telegram channel and grant administrator
      rights: **Invite users** and **Ban users**. Without these rights, invite
      and access revocation do not work.
- [ ] Set `CHANNEL_ID`: a numeric id like `-100...` or the channel's `@username`.
- [ ] Create an AneePay account API key with at least the `payments:read` scope
      and set it as `ANEEPAY_API_KEY`.
- [ ] Set `ANEEPAY_API_BASE_URL` (AneePay FastAPI) and `CHECKOUT_BASE_URL`
      (AneePay Django for `/pay/?payment_id=<id>`), without a trailing `/`.
- [ ] Set `PUBLIC_BASE_URL` — the bot's public HTTPS address, without a trailing `/`.
- [ ] In the AneePay dashboard, manually configure the account:
      - `status_url = <PUBLIC_BASE_URL>/webhooks/aneepay`;
      - `webhook_secret` — the same value as the bot's `WEBHOOK_SECRET`.
- [ ] Expose `PORT` (default `9000`) through an HTTPS reverse proxy
      (Caddy, nginx, Traefik, Cloudflare Tunnel). Telegram long polling does not
      require an inbound port, but the webhook receiver and `/health` must be
      accessible over HTTPS.
- [ ] Make sure the SQLite `/data` path is mounted on a persistent volume.

Minimal reverse proxy example (Caddy):

```caddyfile
bot.example.com {
    reverse_proxy 127.0.0.1:9000
}
```

Verify that the public webhook path is reachable from outside (expects `401`
without a signature):

```bash
curl -i -X POST https://bot.example.com/webhooks/aneepay \
  -H 'Content-Type: application/json' --data '{}'
```

## Environment variables

The template is [`.env.example`](.env.example). Secrets (`BOT_TOKEN`,
`ANEEPAY_API_KEY`, `WEBHOOK_SECRET`) are never logged and must not be committed.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `BOT_TOKEN` | Yes | — | Bot token from @BotFather |
| `CHANNEL_ID` | Yes | — | `-100...` or the channel's `@username` with admin rights |
| `ANEEPAY_API_BASE_URL` | Yes | — | AneePay FastAPI base URL |
| `ANEEPAY_API_KEY` | Yes | — | Account bearer key, at least `payments:read` scope |
| `WEBHOOK_SECRET` | Yes | — | HMAC secret, matches `Account.webhook_secret` |
| `PUBLIC_BASE_URL` | Yes | — | Bot's public HTTPS address (documentation and `/health`) |
| `CHECKOUT_BASE_URL` | Yes | — | AneePay Django base URL for payment |
| `DB_PATH` | No | `/data/bot.db` | SQLite file path |
| `PORT` | No | `9000` | Webhook/health HTTP server port |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` |
| `INVITE_TTL_HOURS` | No | `24` | One-time invite link lifetime, hours |
| `POLL_TIMEOUT_SECONDS` | No | `25` | Telegram long polling timeout |
| `HTTP_TIMEOUT_SECONDS` | No | `10` | AneePay API request timeout |
| `EVENT_RETRY_MAX` | No | `5` | Maximum attempts to process a webhook event |
| `EVENT_RETRY_BACKOFF` | No | `1.5` | Retry delay multiplier, seconds |
| `WEBHOOK_MAX_BODY_BYTES` | No | `1048576` | Maximum webhook body size (1 MiB) |

On startup, the bot validates URLs (`http(s)`, no trailing `/`), `CHANNEL_ID`,
`PORT`, `DB_PATH`, and `INVITE_TTL_HOURS`; on error, it exits with a clear message
without revealing secrets.

## Commands and CLI

| Command / action | Purpose |
| --- | --- |
| `/start` | Brief instruction to open the merchant link |
| `/start <slug>` | Pay for the link or return an existing invite |
| `/status` | The user's latest active or latest attempt |
| `docker compose exec bot python -m src.cli revoke <payment_id>` | Manual access revocation; marks the payment `revoked` for `pending`/`paid` |

There are no admin commands in the Telegram chat.

## Webhook contract and vendoring

The source of truth is the `contracts/webhooks/` directory in `aneepay-monorepo`.
This repository contains a vendored copy and pinning files:

```
contracts/
├── PINNED_COMMIT        # aneepay-monorepo commit the copy was taken from
├── VERSION              # webhook contract version (2)
├── SHA256SUMS           # sha256 of all contracts/webhooks/ files
└── webhooks/            # vendored copy of contracts/webhooks/ from the monorepo
```

Check locally:

```bash
uv run python scripts/check_contract.py
uv run pytest tests/contract -v
```

The script checks the pin format, that `VERSION` matches the schema, checksums,
byte-for-byte equality of fixture `raw_body`, and golden HMAC signatures. In CI,
the `Contract check` job additionally clones `aneepay-monorepo` at the commit from
`contracts/PINNED_COMMIT` and compares `contracts/webhooks/` with the source.

### Updating the contract

1. Update `contracts/webhooks/` in the main repository and commit the change.
2. Copy the directory into the bot repository unchanged:
   `rm -rf contracts/webhooks && cp -a ../aneepay-monorepo/contracts/webhooks contracts/webhooks`.
3. Update `contracts/PINNED_COMMIT` (full commit SHA), and on a version change,
   `contracts/VERSION` and `SHA256SUMS`:

   ```bash
   (cd contracts && find webhooks -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
   ```

4. Run `uv run python scripts/check_contract.py` and the contract tests.
5. For a private `aneepay-monorepo`, add the `ANEEPAY_MONOREPO_TOKEN` secret with
   read access to GitHub Actions (for a public repository, `GITHUB_TOKEN` is
   enough).

### Webhook server responses

| Situation | Code |
| --- | --- |
| Valid signature, new event stored | `200 {"status":"accepted"}` |
| Duplicate `event_id` | `200 {"status":"duplicate"}` without reprocessing |
| Missing/invalid `X-AneePay-Signature` | `401` |
| Malformed JSON or unknown `event_type` | `400` |
| Body larger than `WEBHOOK_MAX_BODY_BYTES` | `413` |

## Development and tests

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
uv run python scripts/check_contract.py
```

Tests make no network calls and do not need a real `.env`: AneePay and Telegram
clients are replaced in tests, and SQLite is created in a temporary directory. The
CI workflow `.github/workflows/ci.yml` runs ruff, pytest, and contract-check for
every PR and push to `main`.

When a git tag `vX.Y.Z` is published, the `.github/workflows/publish.yml` workflow
builds the production stage of `Dockerfile` and publishes the image to
`ghcr.io/aneepay/aneepay-telegram-bot` with semver tags (`X.Y.Z`, `X.Y`, `X`, `latest`).

## Operations

- **Healthcheck.** `GET /health` returns `200 {"status":"ok","polling":true,"db":true}`
  or `503` on a polling/DB problem; the Docker HEALTHCHECK runs
  `python -m src.core.healthcheck`.
- **Logs.** structlog JSON (or console when `LOG_LEVEL=DEBUG`); startup/shutdown
  events, webhooks, payment statuses, invites, and errors. Secrets and signatures
  are masked.
- **SQLite backup.** Stop the container or use the `sqlite3` backup API and copy
  the file from the `/data` volume:

  ```bash
  docker compose stop bot
  docker run --rm -v aneepay-telegram-bot_bot-data:/data -v "$PWD:/backup" \
    alpine cp /data/bot.db /backup/bot-$(date +%F).db
  docker compose start bot
  ```

  To restore, stop the bot, replace `bot.db` on the volume, and start it again.
- **Update/rollback.** Change `ANEEPAY_BOT_IMAGE` to a specific semver, then run
  `docker compose pull bot && docker compose up -d bot`. To roll back, switch back
  to the previous tag.
- **Bot permissions.** If the bot is not a channel administrator or lacks Invite
  users/Ban users rights, check the logs (`invite_ensure_failed`, Telegram errors)
  and fix the permissions in the channel settings.

## Manual e2e scenario

Run on a local `aneepay-monorepo` environment (requires local anvil, Django,
FastAPI, and listener; see the monorepo's `bdd`/`docker compose`).

1. Start the local monorepo stack (`docker compose up -d`, one-shot `init`), apply
   migrations, and run `seed_bdd_data --clean`. Create/use a test Telegram account
   with `status_url` pointing to an address reachable by the bot (for example, a
   tunnel) and a matching `webhook_secret`.
2. Fill in the bot's `.env` with test values: a test `BOT_TOKEN`, a test channel
   with administrator rights, local `ANEEPAY_API_BASE_URL`/`CHECKOUT_BASE_URL`,
   a public `PUBLIC_BASE_URL` (tunnel), and the `WEBHOOK_SECRET` from step 1.
3. Start the bot (`docker compose up -d --build`) and check `/health`.
4. In Telegram, send the bot `/start <slug>`. The "Pay" button should lead to
   `${CHECKOUT_BASE_URL}/pay/?payment_id=<id>`. Pay the payment on the local anvil,
   wait for listener confirmation (accounting for `PAYMENT_CONFIRMATIONS`) — the bot
   should send an invite link; verify joining the channel.
5. Repeat `/start <slug>`: the same link should be returned, and no new invite is
   created.
6. Emulate `payment.refunded` with `is_full: true` (or run the refund scenario
   after E3) with a valid HMAC signature — verify ban/unban and the `revoked`
   status. For a partial refund (`is_full: false`), access should remain. Check the
   CLI:

   ```bash
   docker compose exec bot python -m src.cli revoke <payment_id>
   ```

7. Verify that an invalid signature is rejected:

   ```bash
   curl -i -X POST http://127.0.0.1:9000/webhooks/aneepay \
     -H 'X-AneePay-Signature: deadbeef' -H 'Content-Type: application/json' \
     --data '{}'
   # expect 401
   ```

Successful e2e: access is granted no later than 10 seconds after confirmation, a
repeated `/start` does not create a second invite, a full refund/subscription
cancellation revokes access, a partial refund keeps access, and an invalid
signature is rejected with `401`.

## Limitations

- A single bot instance with a local SQLite volume is supported; horizontal
  scaling is not supported.
- E2/E3 (subscriptions and refunds) are fixed in the contract, but their
  generation in Django is delivered separately; until then, events can be tested
  with fixtures and manual requests with a valid signature.
- Legacy webhook v1 is supported during the transition period and will be removed
  in a separate breaking change after the Django outbox moves to v2.
