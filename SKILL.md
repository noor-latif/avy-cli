---
name: avy-cli
description: Report housing faults, list invoices, cases and tenancy details through the unofficial Avy resident API from the terminal instead of the mobile app. Use when a tenant wants to automate Avy errands or avoid the app UI.
---

# avy-cli

Python 3.9+. Install with `pip install git+https://github.com/noor-latif/avy-cli.git`.
From a checkout, `python3 avy.py` and `python3 avy-login.py` are equivalent
once the package dependencies are installed.

Without a browser: `avy email-login EMAIL --confirm` mails a code, then
`avy email-login EMAIL --code CODE --confirm` stores the session (only where the
landlord enables email login).

Otherwise run `avy-login`, open the printed localhost URL, and have the user scan the
live QR and approve in their own BankID app. Check that BankID names Avy as
the relying party. The token is stored at `~/.avy/token.json` (mode `0600`).

When the CLI runs on a machine the phone is not on, tunnel the printed port
(`npx devhop <port> --no-qr`) and open the tunnel URL on the phone; the page
hands off to the BankID app. A fresh tunnel takes about a minute before its
name resolves, and the page arms its BankID order on load, so open the link
only once it loads and reload if the page says the order expired.

```bash
avy profile
avy tenants
avy invoices
avy cases
avy case-types
avy capabilities
avy form --options
avy leases
avy lease-switch apartment            # dry run; --confirm replaces the session
avy case-options --search "text"      # labels that fit your --set choices
avy case-create "Description" --set FIELD=LABEL --attach photo.jpg
avy case EXTERNAL_FORM_ID
avy raw GET /v1/message/list
```

## Filing a case

1. `avy leases`, then `avy lease-switch <id or type> --confirm` for the right
   tenancy. The form follows the session's tenancy. Switching revokes the old
   token and saves the new one; never call the switch endpoint any other way.
2. `avy cases` and make sure the fault is not already reported.
3. `avy case-options`, narrowing with `--set FIELD=LABEL` and `--search`, until
   object, space and fault type are chosen from real labels.
4. Dry run `avy case-create` with the text in the landlord's language, every
   `--set`, and `--attach` for photos. Show the user the resolved labels, the
   text, the files and the key answer.
5. Only after approval add `--confirm`, once. A case cannot be edited or
   cancelled here. After a timeout, check `avy cases` before retrying.
6. The create reply can say `status: created` with `form_id` 0 and no external
   id, and the case may not be listed for a long time. Never resubmit; check
   `avy cases` later, then `avy case ID` for the text and the attachment.

Uploaded files are readable by anyone who has their link. `--attach` also adds
`Attachment N: <link>` lines to the description, as the app's own cases have.
That is not yet confirmed against a filed case; check step 6, including the
fault type, which can differ from what was sent.

If Avy answers `unable to get AccessToken`, the landlord's property system is
unreachable from Avy; wait and retry later.

- Preview a case without `--confirm`. Show the user the resolved fields
  privately and add `--confirm` only after explicit approval.
- Repeat `--set FIELD=VALUE` to choose fields; FIELD is a UUID, source or label.
  Selects accept a label, external ID or option UUID under the chosen parent.
  A select with more than one fitting option must be set; the CLI never guesses.
  Optional fields are only sent if overridden or needed as a parent; a
  required attachment needs an explicit value. Invalid fields or options abort.
- `--key` defaults to `Nej` and fails if no negative option matches. Never
  select a positive access answer without the user's approval.
- `raw` sends `GET`, `HEAD` and `OPTIONS` immediately. Other methods send
  nothing without explicit approval and `--confirm`.
- `capabilities` reads `~/.avy/capabilities.json` offline; `--refresh`
  rebuilds it. Read commands print JSON. On HTTP 401, ask the user to log in
  again; `403 feature not available` means the feature is disabled.
- Never print, log or commit the token. Keep account output and live form
  schemas out of shared channels and issue reports.

Configuration: `AVY_TOKEN_FILE`, `AVY_CAPABILITIES_FILE`, `AVY_API_BASE`,
`AVY_LOGIN_PORT`, `AVY_LOGIN_TIMEOUT`.
