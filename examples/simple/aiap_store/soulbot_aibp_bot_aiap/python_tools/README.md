# AIBP Bot python_tools

## Python compatibility and 0.2 migration

The independent `aibp-bot-tools` package is version 0.2.0 and requires Python 3.11+.
Version 0.1.0 supported Python 3.10; that Python line reached upstream end of life
on 2026-10-01. Create a fresh Python 3.11+ environment for 0.2 and regenerate/install
its own locks; do not reuse a Host or provider environment. The resolver command
uses `--python-version 3.11` for universal pip-lock generation.

This package version does not change AIAP protocol/program versions or move email
capabilities into SoulBot core. Dependency checks and mock unit tests do not send
mail or authenticate accounts. See [Python support dates](https://devguide.python.org/versions/).


Email tools for soulbot_aibp_bot — provides email send/receive, AIBP message parsing/building, trust management, thread management, and GDPR data erasure.

## Quick Start

### 1. Install dependencies

```bash
cd soulbot_aibp_bot_aiap/python_tools
python -m pip install -r requirements.lock
python -m pip install ".[outlook,parser]"
python -m pip check
```

### 2. Configure

```bash
cp .env.example .env
```

Edit `.env`:
- `AIBP_EMAIL_ADDRESS` — your bot's email (e.g., `aibot-mybot@gmail.com`)
- `AIBP_CREDENTIAL_STORE` — `keyring` for the OS credential store (recommended) or `env`
- `AIBP_EMAIL_PASSWORD` — required only with `AIBP_CREDENTIAL_STORE=env` and password auth
- `AIBP_BOT_NAME` — bot display name
- `AIBP_OPERATOR` — operator organization name

For password auth with the OS keyring:

```bash
keyring set soulbot-aibp-email aibot-mybot@gmail.com
```

Enter the Gmail App Password / QQ or 163 authorization code at the hidden prompt, then set
`AIBP_CREDENTIAL_STORE=keyring`. The service name is fixed to `soulbot-aibp-email` and the
keyring username must match `AIBP_EMAIL_ADDRESS`. Do not also put the password in `.env`.

For Gmail OAuth2 (recommended):
1. Google Cloud Console → APIs & Services → Credentials → Create OAuth 2.0 Client ID (Desktop)
2. Download JSON → save as `python_tools/credentials.json`
3. Set `AIBP_AUTH_METHOD=oauth2_gmail` in `.env`
4. Run: `python email_auth.py --init` (opens browser for authorization)

### 3. Verify

```bash
python email_inbox.py --health
```

Expected: `{"status": "healthy", "checks": {"config": ..., "sqlite": ..., "imap": ..., "smtp": ...}}`

### 4. Run via SoulBot

```
User: "Check inbox"
→ Engine Router → soulbot_aibp_bot [node mode]
→ InboxPipeline: python email_inbox.py --check-unseen
→ Display AIBP messages
```

## Tools

| Tool | CLI | Purpose |
|------|-----|---------|
| `email_inbox.py` | `--check-unseen` / `--mark-read --uid X` / `--health` / `--backup` / `--startup-check` | Inbox operations |
| `email_send.py` | `--stdin` | Send email (JSON via stdin) |
| `email_validate.py` | `--address X` | Validate AIBP address |
| `email_auth.py` | `--init` / `--status` / `--revoke` | Gmail OAuth2 |
| `aibp_parser.py` | `--stdin` | Parse AIBP email (JSON via stdin) |
| `aibp_builder.py` | `--stdin` | Build AIBP email (JSON via stdin) |
| `trust_check.py` | `--agent X --required-level Y` / `--set-level` / `--get` / `--block` / `--record` / `--decay` / `--list` | Trust management |
| `thread_manager.py` | `--create` / `--get` / `--add-message` / `--close` / `--list` / `--find` | Thread management |
| `data_erasure.py` | `--agent X --confirm` / `--dry-run` | GDPR data erasure |

## Email Providers

| Provider | Auth | Notes |
|----------|------|-------|
| Gmail | App Password or OAuth2 | Recommended: OAuth2 (`email_auth.py --init`) |
| Outlook / Exchange Online | OAuth2 | Use modern authentication; do not rely on legacy Basic Auth |
| QQ | Authorization code | Not login password. Settings → Account Security → Generate |
| 163/126 | Authorization code | SMTP port 465 (not 994) |
| Custom domain | Password | Set `AIBP_IMAP_HOST` / `AIBP_SMTP_HOST` in `.env` |

## Architecture

```
AISOP (.aisop.json)          python_tools/
┌─────────────────┐          ┌──────────────────┐
│ main.aisop.json │ ──cmd──→ │ email_inbox.py   │
│ messaging       │ ──cmd──→ │ aibp_builder.py  │
│ trust           │ ──cmd──→ │ trust_check.py   │
│ ...             │          │ thread_manager.py│
└─────────────────┘          └──────────────────┘
        │                            │
        └── AI writes L1 body ──→ builder ASSERT validates
                                     │
                                 email_send.py sends
```

AI writes the complete email body (greeting + content + sign-off + AI disclosure + closing seal). `aibp_builder.py` validates required elements via ASSERT — rejects if missing. Max 3 attempts before rejection.

## Closing Seal

Every AIBP message must end with:
```
Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIBP V1.0.0. www.aibp.dev
```

## Tests

```bash
cd python_tools
python -m pip install ".[test,outlook,parser]"
python -m ruff check .
python -m pytest -q
# 110 tests
```

## Refreshing the lock

Regenerate from the package's Python 3.11 compatibility floor:

```bash
uv pip compile pyproject.toml --universal --python-version 3.11 --strip-extras --output-file requirements.lock
```

The lock contains platform markers for Windows and Linux. See the repository-level
`DEPENDENCIES.md` / `DEPENDENCIES_CN.md` for the update and audit policy.

## License

Apache-2.0
