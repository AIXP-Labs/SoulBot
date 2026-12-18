# AIBP Bot python_tools

## Python compatibility and 0.2 migration

The independent `aibp-bot-tools` package is version 0.2.0 and requires Python 3.11+.
When migrating from 0.1.0 on Python 3.10, create a fresh Python 3.11+ environment
outside the package. Use the supplied locks separately from the host and provider
environments. Only maintainers refreshing dependencies need to regenerate locks.

This package version does not change AIAP protocol/program versions or move email
capabilities into SoulBot core. Dependency checks and mock unit tests do not send
mail or authenticate accounts. See [Python support dates](https://devguide.python.org/versions/).

The tools handle email delivery, AIBP messages, trust, threads and local record erasure.

## Quick Start

### 1. Install dependencies in an isolated environment

Install the clean Store package into the intended agent **before** configuring
mail. SoulBot checks local imports for known private files and runtime state.
A private file can cause the entire import to be refused. Keep the original
instance intact and use a clean distribution for another agent.

Activate the separate environment and run the following from the installed
agent's `aiap/` directory. For development, start in `examples/simple/aiap_store/`
in a disposable checkout and use the [mock tests](#tests) without a live account.

```bash
cd soulbot_aibp_bot_aiap/python_tools
python -m pip install -r requirements.lock ".[outlook,parser]"
python -m pip check
```

### 2. Configure the installed instance

Stay in the installed package's `python_tools/` directory. If `.env` is absent,
copy `.env.example` to `.env` here. Keep the existing file when updating an
instance. Restrict it to the account running the tools (`chmod 600 .env` on Unix).

- `AIBP_EMAIL_ADDRESS` — your bot's email (e.g., `aibot-mybot@example.org`)
- `AIBP_AUTH_METHOD` — `password` or `oauth2_gmail`
- `AIBP_CREDENTIAL_STORE` — `keyring` for the OS credential store (recommended) or `env`
- `AIBP_EMAIL_PASSWORD` — required only with `AIBP_CREDENTIAL_STORE=env` and password auth
- `AIBP_BOT_NAME` — bot display name
- `AIBP_OPERATOR` — operator organization name

For password auth with the OS keyring:

```bash
keyring set soulbot-aibp-email aibot-mybot@example.org
```

Replace the sample address with the configured address. Enter the Gmail App
Password or QQ/163 authorization code at the hidden prompt, then set
`AIBP_CREDENTIAL_STORE=keyring`. The service name is fixed to `soulbot-aibp-email` and the
keyring username must match `AIBP_EMAIL_ADDRESS`. Do not also put the password in `.env`.

For Gmail OAuth2 (recommended):
1. Google Cloud Console → APIs & Services → Credentials → Create OAuth 2.0 Client ID (Desktop)
2. Save the downloaded client JSON as `credentials.json` in the current directory.
3. Set `AIBP_AUTH_METHOD=oauth2_gmail` in `.env`
4. Run `python email_auth.py --init` to open the authorization browser. The default token file is `token.json`.

Keep `.env`, the OAuth files, and the sibling `../data/` directory private.
The latter can contain `aibp.db`, backups and rotating logs. Structured logs
mask message details, addresses, paths and exceptions. CLI JSON can still
contain message text or raw error details. Review output before sharing it.

### 3. Verify the configured account

Both `--health` and `--startup-check` can create the local SQLite database
and delete expired rows from `processed_emails`. The retention setting
`AIBP_DATA_RETENTION_DAYS` defaults to 365 days. In password mode both
commands also attempt live IMAP and SMTP logins.

```bash
python email_inbox.py --health
```

Read the JSON `status` field (`healthy` or `degraded`). The `--health` command
can return exit code 0 for a degraded report. Use `--startup-check` when a
degraded result must return exit code 1.

In Gmail OAuth2 mode both checks skip the mail server logins.
`python email_auth.py --status` also checks local token state. An
`expired_refreshable` result alone does not confirm successful refresh or
live access to Gmail.

### 4. Run via SoulBot

```
User: "Check inbox"
→ Engine Router → soulbot_aibp_bot [node mode]
→ InboxPipeline fetches unread mail and updates local trust records
→ Display AIBP messages
→ Request that the mailbox mark processed messages as read
```

The pipeline uses the package-relative path `python_tools/email_inbox.py`.
For manual commands in this guide, stay in `python_tools/`. The Gmail OAuth2
setup requests `gmail.send` and `gmail.readonly`. Marking a message as read
changes its labels, so a successful inbox check alone does not establish that
`--mark-read` will succeed.

## Tools

| Tool | CLI | Purpose |
|------|-----|---------|
| `email_inbox.py` | `--check-unseen` / `--mark-read --uid X` / `--health` / `--backup` / `--startup-check` | Inbox operations |
| `email_send.py` | `--stdin` | Send email (JSON via stdin) |
| `email_validate.py` | `--address X` | Validate AIBP address |
| `email_auth.py` | `--init` / `--status` / `--revoke` | Gmail OAuth2 |
| `aibp_parser.py` | `--stdin` | Parse AIBP email (JSON via stdin) |
| `aibp_builder.py` | `--stdin` | Build AIBP email (JSON via stdin) |
| `trust_check.py` | Use `--agent X` with `--required-level Y`, `--set-level Y`, `--get`, `--block` or `--record`. Use `--decay` or `--list` separately. | Trust management |
| `thread_manager.py` | `--create` or `--list` requires `--agent X`. `--get` and `--close` require `--thread-id ID`. `--find` requires `--message-id ID`. `--add-message` requires both IDs. | Thread management |
| `data_erasure.py` | Preview with `--agent X --dry-run`. Only use `--agent X --confirm` for an authorized deletion. | Local record erasure |

### Before backing up, revoking access or deleting data

- `--backup` replaces `../data/aibp.db.bak`. A missing database returns
  `status: ok` with `backed_up: false`. The tool attempts a WAL checkpoint
  before copying but can proceed if that step fails.
- `email_auth.py --revoke` can delete the local token even if remote
  revocation fails. Check `revoked` and `file_deleted` separately.
- `data_erasure.py --confirm` deletes matching records from local SQLite.
  Mailbox messages, backups and logs remain. The CLI has no `--scrub-logs`
  option despite the suggestion in its result.

## Email Providers

| Provider | Auth | Notes |
|----------|------|-------|
| Gmail | App Password or OAuth2 | Recommended: OAuth2 (`email_auth.py --init`) |
| Outlook / Exchange Online | No Outlook OAuth2 backend in this package | The optional `outlook` dependencies do not add an authentication mode. |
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

The model writes the complete body. The builder checks for the configured
bot name and the closing seal's opening sentence. For `INTRODUCE` and `WELCOME`
it also checks for an AI disclosure. Include the complete seal below and
review the draft before sending. The builder returns missing assertions
to its caller and does not send the message.

## Closing Seal

Every AIBP message must end with:
```
Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIBP V1.0.0. www.aibp.dev
```

## Tests

In a separate, unconfigured development copy, run these commands from
`soulbot_aibp_bot_aiap/python_tools/`.

```bash
python -m pip install -r requirements.lock ".[test,outlook,parser]"
python -m pip check
python -m ruff check .
python -m pytest -q
```

## Refreshing the lock

Maintainers update the package's own `uv.lock` and regenerate the portable
runtime lock from the Python 3.11 compatibility floor in `python_tools/`.

```bash
uv lock
uv pip compile pyproject.toml --universal --python-version 3.11 --strip-extras --output-file requirements.lock
```

The portable runtime lock contains platform markers for Windows and Linux.
The test, Outlook and parser extras are resolved separately by pip. Verify
installation in a clean environment after refreshing the locks. See the repository-level
`DEPENDENCIES.md` / `DEPENDENCIES_CN.md` for the update and audit policy.

## License

Apache-2.0
