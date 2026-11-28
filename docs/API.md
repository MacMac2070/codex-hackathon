# Ruam: API and page contract

This is the contract every part of the app builds against. Do not rename fields or paths.
Additions must be additive. Errors always return `{ "error": "message" }`.

Conventions: money is whole Thai baht (`amount_thb`, int). Dates are `YYYY-MM-DD`. Timestamps are
ISO 8601 UTC ending in `Z`. Bilingual text is `{ "th": "...", "en": "..." }`. There is one demo
worker, `demo-worker-1` ("Somchai K."), and no login. Types live in `lib/types.py`, tables in
`lib/db.py`. The Passport shape is `fixtures/passport.json`.

## 1. Core API (Income Passport contract)

| Method and path | Purpose | Response |
| --- | --- | --- |
| `POST /api/evidence` (multipart: `file`, optional `source_type`) | Upload evidence. Type is auto-detected when `source_type` is omitted. Processing runs in the background | `202 { evidence_id, status: "processing" }` |
| `GET /api/evidence` | List evidence | `{ items: [{ id, source_type, source_name, filename, status, period_start, period_end, uploaded_at, line_count, error, used_fallback, tamper_score, flags }] }` |
| `GET /api/evidence/{id}/file` | Owner-only download of the original file | the file |
| `POST /api/lines/self-declared` (`{ label, amount_thb, month: "YYYY-MM" }`) | Add a self-declared line (`earned_on` = last day of the month) | the new line (Passport line shape) |
| `PATCH /api/lines/{id}` (`{ label?, amount_thb? }`) | Correct a line; sets `edited_by_worker` | the updated line |
| `GET /api/passport` | The Passport, always current, with an `integrity` block | Passport |
| `POST /api/share` (`{ recipient_name, expires_in_days }`) | Create a share link | `{ token, url, expires_at, id }` |
| `GET /api/share` | List links with access logs | `{ items: [{ id, token_hint, recipient_name, created_at, expires_at, revoked_at, status, access_log: [{ viewed_at }] }] }` |
| `GET /api/share/{token}` | Verifier view; logs the view | Passport without file links, plus `share: { recipient_name, expires_at }`; `404` if missing, `410` if expired or revoked |
| `POST /api/share/{token_or_id}/revoke` | Revoke a link | `{ revoked_at }` |
| `POST /api/dev/reset` | Clear the demo worker's data | `{ ok: true }` |
| `POST /api/line/webhook` (alias `POST /webhook/line`) | LINE bot webhook | `200` |

Notes:
- Only the SHA-256 hash of a share token is stored, so the list returns `id` and `token_hint`
  (last 4 characters), never the token. `status` is `active`, `expired` or `revoked`.
- `url` is `${BASE_URL}/share/<token>`.
- Owner Passport lines carry `source.file_url` (`/api/evidence/{id}/file`) when a file exists.
  The verifier view never includes `file_url`.
- The frontend polls `GET /api/evidence` every 2 seconds until nothing is `processing`, then calls
  `GET /api/passport`.

### Tiers

| Tier | Meaning | Counted | Verified |
| --- | --- | --- | --- |
| `bank_verified` | A bank credit matches the platform line | yes | yes |
| `payment_verified` | Came from payment data with no owner input (simulated PromptPay) | yes | yes |
| `platform_reported` | Platform record, no matching bank credit | yes | no |
| `confirmed_estimate` | Owner tapped once to confirm an estimate | yes | no |
| `self_declared` | Typed, spoken or entered by hand | yes | no |
| `flagged` | Possible issue, not counted. Never an accusation | no | no |

Flags: `possible_edit`, `duplicate`, `date_mismatch`, `total_mismatch` (always listed in this order).

Passport line order: `earned_on` ascending, then `source.name`, then `amount_thb`, then `id`.

Rules worth knowing:
- A platform line's amount must equal the sum of its document's items. If the owner edits it to
  anything else it is flagged `total_mismatch` and not counted; editing it to match clears the flag.
- A flagged line never makes a later upload a `duplicate`, so a clean original can replace it.
- Bank credits from a statement with a possible-edit signal verify nothing. The same deposit seen in
  two uploads of one statement counts once. Exact-amount matches are made before near matches.
- A month with no counted income between two months that have some appears as a zero.

## 2. Chat (the front door)

The simulator at `/chat` and the real LINE webhook share one handler. The client polls
`GET /api/chat/messages?after=<last id>` every 1.5 seconds.

| Method and path | Body | Response |
| --- | --- | --- |
| `GET /api/chat/messages?after=<id>` | | `{ items: [Message], worker: { consented: bool, language } }` |
| `POST /api/chat/send` | `{ text }` | `{ ok: true }` |
| `POST /api/chat/upload` | multipart `file` | `202 { evidence_id, status: "processing" }` |
| `POST /api/chat/action` | `{ action, message_id? }` | `{ ok: true }` |
| `POST /api/actions/{action_id}/decide` | `{ decision: "yes" or "no" or "later" }` | `{ status }` |

`Message` is `{ id: int, sender: "bot" or "user", kind, payload, created_at }`.

| `kind` | `payload` |
| --- | --- |
| `text` | `{ text: Bilingual or string, quick_replies?: [{ label: Bilingual, action }] }` |
| `status` | `{ text: Bilingual, state: "working" or "done" or "warn" }` (small, low-key line) |
| `file` | `{ filename, mime, size, evidence_id? }` (sent by the user) |
| `payment` | `{ amount_thb, source: Bilingual, time, line_id, tier }` (income recorded automatically) |
| `card` | `{ title: Bilingual, subtitle?: Bilingual, rows: [{ label: Bilingual, value: string, tier? }], total?: { label: Bilingual, value: string }, note?: Bilingual, buttons: [{ label: Bilingual, url?, action? }] }` |
| `approval` | `{ action_id, title: Bilingual, rows: [{ label: Bilingual, value: string }], expires_at, status: "pending" or "approved" or "declined" or "expired", buttons: [{ label: Bilingual, decision }] }` |

Quick-reply and button `action` values the client just passes back to `POST /api/chat/action`:
`consent_agree`, `checkin_good`, `checkin_okay`, `checkin_slow`, `checkin_same`, `summary`,
`open_passport`, `share_start`, `nudge_less`, `nudge_more`, `pause`, `resume`, `stop`,
and `nudge:<id>:<action>`. Buttons with a `url` are plain links.

An `approval` is fixed UI: only a tap on its button (`POST /api/actions/{id}/decide`) can run the
action. Typed text never can.

## 3. Automatic capture and demo controls

All of these are simulated integrations and must be labelled "simulated" in the UI.

| Method and path | Body | Response |
| --- | --- | --- |
| `POST /api/dev/simulate-payment` | `{ amount_thb?, payer? }` | `{ line }` (a `payment_verified` line, and a `payment` chat message) |
| `POST /api/checkin` | `{ level: "good" or "okay" or "slow" or "same" }` | `{ line }` (a `confirmed_estimate` line) |
| `POST /api/dev/seed` (alias `GET or POST /admin/seed`) | | `{ ok: true, lines, evidence }` |
| `POST /api/dev/advance-time` | `{ days?, hours? }` | `{ now, now_bkk }` |
| `POST /api/dev/run-job` | `{ job: "morning_brief" or "evening_checkin" or "weekly_brief" or "nudges" }` | `{ ok: true, sent: int }` |
| `GET /api/dev/clock` | | `{ now, now_bkk, quiet_hours: bool }` |
| `GET /api/me` | | `{ worker: { display_name, language, consented_at, contact_consent_at, paused_until, nudge_level }, llm_enabled, line_enabled, clock: { now_bkk } }` |
| `POST /api/consent` | `{ agree: true }` | `{ consented_at }` |

### Taking a payment (payment gateway)

The hands-free route: the customer pays a QR, the gateway tells our app, and the income is recorded
as `payment_verified` with no typing and no statement.

| Method and path | Body | Response |
| --- | --- | --- |
| `POST /api/payments/request` | `{ amount_thb, account_id? }` (default account when left out) | Charge (below). Also posts a `payment_request` message in the chat |
| `POST /webhook/payment` | The gateway's event, raw; header `X-Gateway-Signature` (HMAC-SHA256 of the raw body, hex) | `{ ok: true, line_id }`, or `{ ok: true, duplicate: true, line_id }` if already handled. `401` bad or missing signature, `400` body is not a payment event, `404` unknown charge, `409` not paid or amount differs |
| `GET /api/gateway/charges/{id}` | | Charge. Simulated gateway, demo-only |
| `GET /api/gateway/charges/{id}/qr.svg` | | QR image of the customer's payment page |
| `POST /api/gateway/charges/{id}/pay` | `{ payer_name? }` | `{ status: "successful", charge_id }`. The customer pays (simulated); the gateway then calls the webhook. Paying again only resends the notification |

`Charge` is `{ id, amount_thb, currency: "THB", status: "pending" or "successful" or "expired",
merchant_name, payer_name, created_at, expires_at, paid_at, qr_url, pay_url, simulated: true }`.

The webhook event is `{ id, type: "charge.complete", created_at, data: { charge_id, amount_thb,
currency, status, paid_at, payer_name } }`. The webhook never trusts it alone: the signature is
checked, the charge is confirmed with the gateway, the amounts must match, and a charge is recorded
once however many times the event arrives.

Chat message kind `payment_request`: `{ charge_id, amount_thb, qr_url, pay_url, expires_at,
status: "waiting" or "paid" or "expired", title: Bilingual, note: Bilingual }`. Chat actions:
`charge_start` (asks the amount) and `charge:<amount>`. Typing "เก็บเงิน 350" or "qr 350" works too.

The customer's screen is the page `/pay/{charge_id}`. Everything under `/api/gateway`, `/pay` and
`/stall` is the simulated provider; a real one replaces it and calls the same webhook.

### The stall's standing QR, the step log and the demo stage (all simulated)

The stall has one permanent QR, like the printed sign on a market stall. A customer scans it, keys in
the amount and pays. The gateway opens the charge, takes the payment and sends the same signed
webhook, so the income is recorded as `payment_verified` and the owner does nothing at all. No
`payment_request` message is posted; only the `payment` message appears in the chat.

All of these return `403` when `ALLOW_DEV_ENDPOINTS` is off.

| Method and path | Body or query | Response |
| --- | --- | --- |
| `GET /api/gateway/stall` | | `{ merchant_name, accepting: bool, currency: "THB", presets_thb: [int], max_amount_thb, qr_url, pay_url, simulated: true }`. `accepting` is true once the owner has agreed to the consent message |
| `GET /api/gateway/stall/qr.svg` | | QR image of the page `/stall` |
| `POST /api/gateway/stall/pay` | `{ amount_thb, payer_name?, account_id? }` (the account of the QR scanned; `422` if it is not on the QR) | `{ status: "successful", charge_id, amount_thb, line_id }`. `amount_thb` has the same limits as `POST /api/payments/request` (`422` otherwise). `409` before consent. `502` if the payment went through but the webhook could not be told |
| `GET /api/gateway/events` | `after` (step id), `limit` (1 to 200, default 100) | `{ items: [Step], oldest_id, latest_id, summary: { recorded, recorded_thb, duplicates_ignored, rejected } }`. Steps are oldest first. With `after`, only steps with a greater id; without it, the most recent `limit` steps. `oldest_id` is null when the log is empty |
| `POST /api/gateway/demo/replay` | `{ charge_id? }` (default: the most recently paid charge) | `{ charge_id, amount_thb, duplicate: bool, line_id }`. Sends that charge's notification again; it is ignored as a duplicate. `409` when nothing has been paid yet |
| `POST /api/gateway/demo/forge` | | `{ status_code, charge_id, amount_thb, signature, recorded: bool }`. Sends the webhook a notification for a charge that was never made, signed with the wrong key. `status_code` is what the webhook answered (`401`), and `recorded` is false |
| `POST /api/gateway/demo/busy-lunch` | | `{ ok: true, count: 5, gap_seconds: 2, amounts_thb: [int], total_thb }`. Returns at once; five customers then pay the stall's QR about two seconds apart. `409` before consent or while an earlier one is still under way |

`Step` is `{ id: int, kind, actor: "gateway" or "customer" or "app" or "outsider", charge_id,
amount_thb, detail, created_at }`. Ids only ever increase, also after a demo reset.

| `kind` | Who | `detail` |
| --- | --- | --- |
| `charge_created` | gateway | `{ via: "stall_qr" or "owner_request" }` |
| `charge_paid` | customer | `{ payer_name }` |
| `webhook_sent` | gateway (`outsider` when forged) | `{ event_id, signature, resend?: true, forged?: true }` |
| `signature_verified` | app | `{ signature }` |
| `signature_rejected` | app | `{ signature, status_code: 401 }`. `charge_id` and `amount_thb` are only what the notification claimed |
| `income_recorded` | app | `{ line_id, tier }` |
| `duplicate_ignored` | app | `{ line_id }` |
| `notification_refused` | app | `{ signature, status_code, reason }` (signed correctly, but the charge is unknown, unpaid or the amounts differ) |

`signature` is always shortened for display (`9f3ab2c1…e04d`), never the full value. The log is for
display only: nothing reads it to decide whether a payment counts, and a step that cannot be written
is reported in the server log without changing what happens to the payment.

The customer's screen for the standing QR is the page `/stall`. The page `/gateway` is the demo
stage for a big screen: `/stall` in a frame on the left, the step log with the three demo buttons in
the middle, and `/chat` in a frame on the right.

### Money out, the ledger and AI access

| Method and path | Body or query | Response |
| --- | --- | --- |
| `POST /api/expenses` | `{ amount_thb, note?, label?, date? }` | The expense as a ledger entry. The category comes from `note` when `label` is not given |
| `DELETE /api/expenses/{id}` | | `{ ok: true }` |
| `GET /api/ledger` | `start`, `end`, `direction` (`in` or `out`), `limit` | `{ totals, count, truncated, items: [Entry], snapshot }` |
| `GET /api/ledger/summary` | `by` = `day`, `week` or `month` | `{ by, items: [{ period, in_thb, out_thb, net_thb, verified_in_thb, entries }] }` |
| `GET /api/ledger.jsonl`, `GET /api/ledger.csv` | | The whole ledger, one entry per line |
| `GET /api/ai/context` | | One document for a model: `today`, `last_7_days`, `month_to_date`, `all_time`, `by_month`, `by_week`, `by_day_last_14`, breakdowns, `recent_entries`, `notes`, `full_history` |
| `GET /api/dev/mock-data` | `full` (default true) | `{ file, used_by_app, summary, sections: [{ section, used_by_app, how, rows }], data }` |

`Entry` is `{ id, date, direction: "in" or "out", amount_thb, label, source, tier, counted,
covers_a_period, note, recorded_at }`. Totals count only `counted` income; net is in minus out.
`snapshot` is `{ as_of, today, last_7_days, month_to_date, all_time }`. Entries with
`covers_a_period` (a monthly app statement) are left out of daily and weekly figures.

Chat: "จ่ายค่าของ 300" or "spent 200 on gas" records an expense; action `undo_expense:<id>` removes it.
The ledger page is `/ledger`.

## 4. Signed Passport

`GET /api/passport` includes
`integrity: { passport_id, sha256, signature, public_key, key_id, signed_at, verify_url }`.

| Method and path | Response |
| --- | --- |
| `GET /api/verify/{passport_id}` | `{ passport_id, valid: bool, checks: { hash_matches, signature_valid }, sha256_signed, sha256_recomputed, signed_at, key_id, public_key, tampered_demo: bool, payload: null }`. Public, and it never returns the Passport's contents: those come only from `GET /api/share/{token}`, which enforces expiry and revocation and logs every view |
| `POST /api/dev/tamper/{passport_id}` (`{ field?, value? }`) | Edits one number in the stored copy. `{ ok: true, field, old, new }` |
| `POST /api/dev/tamper/{passport_id}/restore` | `{ ok: true }` |

## 5. Lender view

| Method and path | Response |
| --- | --- |
| `GET /api/lender/{token}/products` | `{ items: [{ id, name: Bilingual, kind, max_amount_thb, rate_ceiling_pct, term_months, requirements: Bilingual, indicative: { status: "likely" or "possible" or "not_yet", indicative_amount_thb, reasons: [Bilingual] } }], disclaimer: Bilingual }` |
| `GET /api/readiness` | `{ percent: int, items: [{ key, label: Bilingual, met: bool, detail: Bilingual, tip: Bilingual }], disclaimer: Bilingual }` |
| `GET /api/apr/default` | same shape as `POST /api/apr`, plus `inputs` |
| `POST /api/apr` (`{ principal_thb, informal: { daily_payment_thb, days }, regulated: { apr_pct, months } }`) | `{ informal: { total_repaid_thb, interest_thb, apr_pct }, regulated: { monthly_payment_thb, total_repaid_thb, interest_thb, apr_pct }, saving_thb, method: Bilingual }` |

## 6. Statements, nudges, activity

| Method and path | Response |
| --- | --- |
| `GET /api/statements` | `{ items: [{ month, counted_thb, url }] }` |
| `GET /api/statement/{YYYY-MM}.pdf` | the monthly income statement PDF |
| `GET /api/nudges` | `{ items: [Nudge] }` |
| `POST /api/nudges/{id}/act` (`{ action }`) | `{ status }` |
| `POST /api/nudges/{id}/dismiss` | `{ status: "dismissed" }` |
| `POST /api/contact` (`{ consent, paused_until? }`) | `{ contact_consent_at, paused_until }` |
| `GET /api/activity` | `{ items: [{ id, kind, text: Bilingual, created_at }] }` |
| `GET /api/memory` | `{ items: [MemoryNote], limits: { notes, corrections, length } }` |
| `POST /api/memory` (`{ text, kind? }`, kind `fact` or `preference`) | `201` and the `MemoryNote` (written by the owner) |
| `DELETE /api/memory/{id}` | `{ ok: true }`, or `404` |
| `DELETE /api/memory` | `{ ok: true, forgotten }`: every note, at the owner's request |
| `GET /api/accounts` | `{ items: [BankAccount], banks: [{ code, short, name }], limits: { accounts, on_qr } }` |
| `POST /api/accounts` (`{ bank, last4, promptpay_kind?, promptpay_last4?, nickname? }`) | `201` and the `BankAccount` (simulated linking; `409` before consent or for a repeat) |
| `PATCH /api/accounts/{id}` (`{ is_default?, on_qr?, nickname? }`) | the listing, as `GET` |
| `DELETE /api/accounts/{id}` | the listing; the next account becomes the default |
| `GET /api/ledger?account={id}`, `GET /api/ledger/summary?account={id}` | the same, for money in that landed in one account (expenses belong to no account, so they are left out); `account=all` or none for everything; `404` if not linked |
| `GET /api/gateway/stall/qr.svg?account={id}` | the standee QR for one account on the QR (`404` otherwise) |

`BankAccount` is `{ id, bank, bank_name: Bilingual, bank_short, last4, label, promptpay_kind, promptpay_last4, nickname, is_default, on_qr, linked_at, simulated }`. Only the last four digits are kept. The first account linked is the default and is on the QR; at most 3 can be on the QR, and the default always is. Charges, payment messages and ledger entries carry the account (`account_id`, `account`), and the chat's QR card offers `charge_switch:<charge_id>:<account_id>` to move a waiting QR to another account. Page: `/accounts`.

`MemoryNote` is `{ id, kind: "fact" \| "preference" \| "correction", text, source: "model" \| "owner", from_text, created_at, updated_at }`. Corrections are written by code when the owner taps Undo or says No; the model can add, rewrite and delete facts and preferences only. Page: `/memory`.

`Nudge` is `{ id, type, item_ref, text: Bilingual, buttons: [{ label, action }], status, created_at }`.

## 7. Pages

| Path | What it is |
| --- | --- |
| `/` | redirects to `/chat` |
| `/chat` | LINE-style chat simulator with a collapsible "Demo controls (simulated)" panel |
| `/upload` | One drop zone, evidence list with status, small self-declared form |
| `/passport` | Metric cards, months, every line with a tier badge, source-trail panel |
| `/review` | Low-confidence and flagged lines; edit amount or label |
| `/consent` | What is shared, create a link, list of links with access log and Revoke |
| `/share/{token}` (alias `/lender/{token}`) | Read-only lender view: Passport, verification status, loan products, APR calculator |
| `/verify/{passport_id}` | Public signature check, with the tamper demo button |
| `/messages` | Nudges with their buttons |
| `/activity` | Log of every automatic action, pause and reset |
| `/admin` | Demo controls: seed, reset, clock, run jobs |
| `/pay/{charge_id}` | Customer's screen for one payment request (simulated banking app) |
| `/stall` | Customer's screen after scanning the stall's standing QR: enter an amount and pay (simulated banking app) |
| `/gateway` | Demo stage for a projector: customer's phone, the gateway's live step log with the replay, forge and busy-lunch buttons, and the owner's phone, side by side (simulated) |

Language: Thai by default, English toggle. The choice is stored in the `lang` cookie (`th` or `en`)
and `?lang=` switches it. Footer on every page: "Prototype, synthetic data, not a credit decision."
