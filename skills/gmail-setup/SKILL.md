---
name: gmail-setup
description: Send and read Gmail through agentkit (SMTP app password for sending, OAuth token for reading), including the KUBS mailbox chaehanso@korea.ac.kr, which "check my kubs email" means, and the company mailbox chaehan.so@virtualfriend.chat, where every Search Console, Google Ads or virtualfriend.chat email arrives and which the Gmail connector cannot reach. Use when wiring up, sending with, debugging, or re-consenting Gmail access, or to confirm credentials work before running a script that reads or sends mail.
---

# agentkit Gmail

Two credentials, two jobs:

| Credential | Job | Where it lives |
|------------|-----|----------------|
| OAuth token | Read via Gmail API (`search`, `fetch`, `attachments`) | `/Users/chaehan/.google/oauth_token.json` (default; override with `GOOGLE_OAUTH_TOKEN`) |
| OAuth token, Korea University | Read the KUBS mailbox `chaehanso@korea.ac.kr` | `/Users/chaehan/.google/oauth_token_korea.json` (pass as `GOOGLE_OAUTH_TOKEN`; never the default) |
| OAuth token, Virtual Friend | Read the company mailbox `chaehan.so@virtualfriend.chat` | `/Users/chaehan/.google/oauth_token_virtualfriend.json` (pass as `GOOGLE_OAUTH_TOKEN`; never the default) |
| OAuth token, Search Console | Query Search Console for `sc-domain:virtualfriend.chat` (URL Inspection, search analytics), read-only | `/Users/chaehan/.google/oauth_token_searchconsole.json` |
| SMTP app password | Send via Gmail SMTP | `/Users/chaehan/.gmail/gmail-smtp-app-password` (first line) or `GOOGLEADS_GMAIL_SMTP_APP_PASSWORD` |

Project-neutral aliases for the SMTP names: `AGENTKIT_GMAIL_SMTP_USER`,
`AGENTKIT_GMAIL_SMTP_APP_PASSWORD`, `AGENTKIT_GMAIL_SMTP_APP_PASSWORD_FILE`. The
`GOOGLEADS_*` names win when both are set. Secrets stay in files, never in a
repo; `chmod 600` both.

## Send

```
python -m agentkit.gmail.cli send --to you@example.com \
    --subject "Hello" --body "Hi there"
python -m agentkit.gmail.cli send --to you@example.com --subject "Invoice" \
    --body-file body.txt --attachment invoice.pdf
python -m agentkit.gmail.cli send --to you@example.com --subject "Hello" \
    --body "Hi there" --dry-run
```

`--dry-run` prints the message as JSON and opens no connection. The From address
must equal the SMTP login user, or the send is refused.

## Read

1. Confirm the token exists at `~/.google/oauth_token.json` (or set `GOOGLE_OAUTH_TOKEN`).
2. `python -m agentkit.gmail.cli search "is:unread" --max 5`
3. One message: `python -m agentkit.gmail.cli fetch <message_id>`

## Which mailbox

Three addresses, so the request decides the token:

- `chaehan.so@gmail.com` is the primary. "check my email", "my inbox", or a
  request that names no address reads here, through the default token.
- `chaehanso@korea.ac.kr` is the KUBS mailbox. "check my kubs email", "the KUBS
  address", "korea.ac.kr" reads here, and the call passes
  `GOOGLE_OAUTH_TOKEN=/Users/chaehan/.google/oauth_token_korea.json`.
- `chaehan.so@virtualfriend.chat` is the company mailbox. It receives all mail
  about the company's Google services: Search Console, Google Ads, Google
  Workspace, and anything about virtualfriend.chat, Dorik or the app. A request
  that names any of these reads here, with
  `GOOGLE_OAUTH_TOKEN=/Users/chaehan/.google/oauth_token_virtualfriend.json`,
  even when it names no address. The Gmail connector (MCP) reaches only
  `chaehan.so@gmail.com`, so an empty connector search never means the mail
  does not exist. The token refresh writes to `~/.google`, which the Claude
  Code sandbox blocks, so the call runs outside the sandbox.

The default token is the primary, so an unnamed request needs no override. When
the named mailbox's token is dead, report `invalid_grant` for that address and
stop: never read the other mailbox in its place.

- **The connector's `reply` re-attaches the images of the quoted mail.** The
  recipient's own logo and spacer went back to Booking.com as two PNG files on
  2026-12-23, although the call named no attachment. After a reply, read the
  sent message's parts; the report to Chaehan names any file it carries.

## Re-consent the OAuth token

Run when the read path reports `invalid_grant`.

```
pip install -e ".[gmail]"
python scripts/gmail_oauth_consent.py
```

Log in as `chaehan.so@gmail.com` and click Allow. The script writes
`~/.google/oauth_token.json` with the Gmail read, Gmail send, and Google Ads
scopes. A "Testing" OAuth client expires refresh tokens after 7 days; publish
the app to keep it alive.

For the KUBS mailbox:

```
python scripts/gmail_oauth_consent.py --login-hint chaehanso@korea.ac.kr \
    --token-out ~/.google/oauth_token_korea.json \
    --scope https://www.googleapis.com/auth/gmail.readonly \
    --scope https://www.googleapis.com/auth/gmail.send
```

The client is in Testing, so the address must also be on its test-user list,
otherwise the consent screen answers `403 access_denied`.

## The two failure modes

- `invalid_grant: Token has been expired or revoked.` Dead refresh token.
  Re-consent with `python scripts/gmail_oauth_consent.py`.
- `Connection refused` or a timeout. The host is blocked. Turn off the VPN or add
  a bypass; Surfshark must bypass `https://smtp.gmail.com` or sends fail.
