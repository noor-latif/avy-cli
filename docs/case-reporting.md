# Case reporting: API map and capture guide

Status of each item, as of 2026-12-04:

- **live**: observed against a real tenancy (read-only call, or the recorded app)
- **binary**: route or name found in app 3.0.62 (`libapp.so`), not exercised
- **open**: needs a capture of the app doing it

## Endpoints

| Request | Status | Notes |
| --- | --- | --- |
| `GET /v2/contact-form/type` | live | `form_type_id`, `name`, `description`, `icon_url`, `llm_info_text`, `show_in_ui` |
| `GET /v2/contact-form/type/{id}?include_options=true` | live | form schema, see below |
| `GET /v2/contact-form` | live | array of `form_id`, `form_type_id`, `external_form_id`, `external_form_display_id`, `reported_date`, `title`, `status`, `status_text`, `output` |
| `GET /v2/contact-form/type/{id}/external/{external_form_id}` | live | case detail, for cases with `form_id` 0. Send `:` literally; `%3A` returns 500 |
| `GET /v2/contact-form/{form_id}` | binary | detail for cases with a non-zero `form_id` |
| `GET /v2/contact-form/show-open-cases` | live | `{show_open_cases}` |
| `GET /v2/contact-form/unread-badge` | live | `{show_unread_badge}` |
| `POST /v2/contact-form` | open | payload accepted by validation; a real submission was never sent |
| `POST /v1/file/upload` | open | attachments; multipart part names and response unknown (`FileUploadResponse`) |
| `POST /v1/auth/fileproxy-access-token` | open | probably for reading attachments |
| `POST /v1/auth/switch-lease-contract` | live | `{lease_contract_id: int}` returns `{token}`, a new session for that tenancy |
| `POST /v1/auth/email/auth` | live | `{email}`; mails a 6-digit code, empty response |
| `POST /v1/auth/email/login` | live | `{email, code}` returns `{token, activated}` |
| `GET /v1/lease-contract` | live | `lease_contract_id`, `object_id`, `property_object_type`, `address`, `agreement_no`, termination fields |
| `GET /v1/tenants/apartments` | live | list, one entry per tenancy |
| `GET /v1/chatbot/agent/config` | live | assistant instructions and report template |
| `POST /v1/chatbot/start-conversation` | live (failed) | `{entry_point: str, entry_point_id: form_type_id}`; success response not yet seen |
| `/v1/chatbot/message-v2/`, `GET /v1/chatbot/message/{conversation_id}` | binary | streamed replies; case detail carries `conversation_id` and `messaging_enabled` |
| `GET /v1/contact-form` | live | legacy v1 forms, empty here |

No cancel, edit or close route for a v2 case appears in the binary, so treat a
submitted case as irreversible through this client.

## How the app files a case

For the tested tenancy, "create" opens a chat assistant, not the native form:
`GET /v2/contact-form/type/{id}` (no options), then
`POST /v1/chatbot/start-conversation`. The binary has dispatch messages, a
confirm-details modal and a chat form state. Which request finally files the
case is **unverified**.

Vitec-backed calls (case list, form options, start-conversation) can take 30 s
or more. On 2026-12-04 options and start-conversation returned HTTP 500
`failed getting vitec field options ... unable to get AccessToken` for both the
app and the CLI, while profile and the schema without options answered at once.
The CLI's 20 s timeout reports this as "Could not reach the Avy API".

The `config` object of `GET /v1/features` carries the landlord's issue-report
email address (`issue_reporting_email_to_address`).

## Form schema

Top level: `form_type_id`, `name`, `description`, `fields`, `metadata_fields`,
`messaging_enabled`, `contact_details_editable`, `signing_mode`,
`use_ai_title`, `send_email`, `email`, `show_in_ui`, `external_id`,
`integration_connector_id`, `access_group_id`, `icon_url`, `llm_info_text`.

Field: `uuid`, `name`, `source`, `label`, `type`, `required`,
`parent_field_uuid`, `options[]` of `uuid`, `external_id`, `option`,
`parent_option_uuid`.

The tested Vitec form is a chain `object -> space -> fault type`, plus a
required description, a required master-key yes/no question (options with an
empty `uuid`) and an optional `file` field. One option `uuid` can repeat under
different parents, so resolve labels together with the parent.

Case detail returns `fields_with_answers[]` (`uuid`, `name`, `label`, `type`,
`required`, `answer[]`, `options`), `status`, `status_text`, `title`, `output`,
`conversation_id`, `messaging_enabled`, contact fields and timestamps.

## Hazards for agent use

1. **The schema follows the session's tenancy.** With two leases, a session
   scoped to a parking space offers only that space and its fault types. An
   agent must check the object and space before filing.
2. **`case-create` guesses the fault type.** Without `--set`, every select takes
   the first compatible option, whatever the description says. Until that is
   fixed, always pass `--set` for object, space and fault type, and show the
   resolved labels to the user.
3. **No attachments, case detail or lease switching** in the CLI yet.

## Capture session

`scripts/capture/capture.sh` runs the app in Waydroid (ARM translation, with
the mitmproxy CA already in the Android system store) and records through
`redact.py`, which keeps structure and discards values. Flutter ignores the
Android proxy setting, so port 443 from the Android bridge is redirected to
mitmproxy; only Avy and Google Storage hosts are decrypted. A default-deny host
firewall also needs UDP 53 and 67 open on the bridge, which `up` adds for the
session. The Android address comes from DHCP.

```bash
scripts/capture/capture.sh up           # uses sudo; case submission blocked
scripts/capture/capture.sh install DIR  # base APK and splits, first time only
scripts/capture/capture.sh down         # always run when finished
```

Captures go to `~/.avy/captures/` (mode `0600`), outside the repository. The CA
setup is a one-off: copy `~/.mitmproxy/mitmproxy-ca-cert.pem` to
`/var/lib/waydroid/overlay/system/etc/security/cacerts/<subject_hash_old>.0`.

### What the person does in the app

Start every free text with `AVYMAP` so it is recorded verbatim.

1. Log in with an email or SMS code. The app's BankID button hands off to a
   BankID app on the same device and shows no QR, so it cannot finish here.
2. Open the case list, then one existing case.
3. Switch to the other lease contract.
4. Start a new case and step through object, space and fault type; go back and
   change the space once.
5. Attach one harmless photo and write `AVYMAP` text.
6. Press submit. The recorder answers `POST .../contact-form` itself with a
   503, so the request is recorded and no case is filed; the app shows an error.
   This block does **not** cover the chat assistant: until its filing request is
   known, do not tap any confirm or send-case control there without approval to
   file a real report.
   Use `up --allow-submit` only to file a real report. Confirm that ordinary
   requests are being recorded before pressing submit: without the redirect the
   app talks to Avy directly.
7. If the app offers messages on a case, open them without sending.
