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
| `POST /v2/contact-form` | live | filed a real case; the listed case differed from the payload, see below |
| `POST /v1/file/upload` | live | multipart part `file`, returns `{file_url}`, readable without authentication |
| `POST /v1/auth/fileproxy-access-token` | open | probably for reading attachments |
| `POST /v1/auth/switch-lease-contract` | live | `{lease_contract_id: int}` returns `{token}` for that tenancy and revokes the calling token |
| `POST /v1/auth/email/auth` | live | `{email}`; mails a 6-digit code, empty response |
| `POST /v1/auth/email/login` | live | `{email, code}` returns `{token, activated}` |
| `GET /v1/lease-contract` | live | `lease_contract_id`, `object_id`, `property_object_type`, `address`, `agreement_no`, termination fields |
| `GET /v1/tenants/apartments` | live | list, one entry per tenancy |
| `GET /v1/chatbot/agent/config` | live | assistant instructions and report template |
| `POST /v1/chatbot/start-conversation` | live | `{entry_point: "dynamic_form_agent", entry_point_id: form_type_id}` returns `conversation_id` and the first question with its options |
| `POST /v1/chatbot/message-v2/{conversation_id}` | live | `{message: str}`, one per answer; replies are server-sent events |
| `GET /v1/chatbot/message/{conversation_id}` | live | after filing it returned only a system message; case detail carries `conversation_id` |
| `GET /v1/contact-form` | live | legacy v1 forms, empty here |

No cancel, edit or close route for a v2 case appears in the binary, so treat a
submitted case as irreversible through this client.

## How the app files a case

For the tested tenancy, "create" opens a chat that asks the form fields in schema
order. A case filed this way on 2026-12-05 (traffic recorded) used:

1. `GET /v2/contact-form/type/{id}`, then `start-conversation`.
2. One `message-v2` call per answer. The message is plain text: the option label
   for a select field (also yes/no), or the written description.
3. Photo: `POST /v1/file/upload`, then a `message-v2` call that apparently carries
   the link (its exact wording is **unverified**; the recording hides values).
4. The chat shows a summary with a Submit button; tapping it sends
   `{"message": "Submit"}` and the reply disables the conversation.

No `POST /v2/contact-form` was made. The listed case appeared at once, with an AI
title, the exact text followed by `Attachment 1: <url>`, an empty file answer and
the chosen options. The app uploaded a resized 768x1024 JPEG. `avy` does not
drive this chat yet.

Vitec-backed calls (case list, form options, start-conversation) can take 30 s
or more. On 2026-12-04 options and start-conversation returned HTTP 500
`failed getting vitec field options ... unable to get AccessToken` for both the
app and the CLI, while profile and the schema without options answered at once.
The CLI's 20 s timeout reports this as "Could not reach the Avy API".

The `config` object of `GET /v1/features` carries the landlord's issue-report
email address (`issue_reporting_email_to_address`).

## First API submission (2026-12-04)

Payload: `form_type_id` and `fields`, with the uploaded `file_url` as the value
of the `file` field. The reply came after 3 s with `status: "created"`,
`form_id: 0`, `external_form_id: ""`, an empty `title`, and `field_data`
echoing every value. The case was not in `GET /v2/contact-form` during the next
11 minutes. Do not treat a missing list entry as a failed submission, and do not
resubmit.

It appeared about 70 minutes later with `status: created`, not matching the
payload: the description had a leading bullet and tab and **no attachment
line**, and the fault type read `Se` (apparently `Se notering`) instead of the
one sent. Who or what changed it is unknown.

Older cases from the app show attachments as `Attachment 1: <url>` lines inside
the description, with an empty file answer. Sending the `file_url` in the file
field alone did not produce such a line. `case-create --attach` now also appends
those lines to the description, the same format the app's chat produced on
2026-12-05 (**unverified** for a case filed with `case-create`).

The case list answered `[]` for this tenancy while the property system was
failing, so an empty list does not prove there are no cases.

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

1. **The schema follows the session's tenancy.** With two leases, a session on a
   parking space offers only that space and its fault types. Run
   `avy lease-switch` first and check the object label.
2. **Switching revokes the old token.** Use `lease-switch`, which saves the new
   one; `raw` refuses the endpoint.
3. **Cases look irreversible.** File once; after a timeout, check `avy cases`.
4. **Uploads are public by link.**
5. **Check the listed case.** Fault type and text can differ from what was sent,
   and the attachment-line method is unverified.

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

`up` opens the Android window on whatever workspace is active. On a shared
desktop, agree where it may open before running it.

### What the person does in the app

Start every free text with `AVYMAP` so it is recorded verbatim.

1. Log in with an email or SMS code. The app's BankID button hands off to a
   BankID app on the same device and shows no QR, so it cannot finish here.
2. Open the case list, then one existing case.
3. Switch to the other lease contract.
4. Start a new case and step through object, space and fault type; go back and
   change the space once.
5. Attach one harmless photo and write `AVYMAP` text.
6. Press submit. The recorder answers `POST .../contact-form` and the chat's
   `{"message": "Submit"}` (in any case) itself with a 503, so the request is
   recorded and no case is filed. Only the English label `Submit` has been observed, so do not
   tap a differently labelled send control without approval to file a real report.
   Use `up --allow-submit` only to file a real report. Confirm that ordinary
   requests are being recorded before pressing submit: without the redirect the
   app talks to Avy directly.
7. If the app offers messages on a case, open them without sending.
