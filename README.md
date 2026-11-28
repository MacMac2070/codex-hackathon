# Ruam (รวม)

A proactive financial assistant that lives in a LINE-style chat. It records a small business's income
as automatically as possible, checks it against bank deposits, and turns it into a signed Financial
Passport the owner can share with a lender.

> Built at the TSIN x OpenAI Codex Hackathon, London, 28 November 2026. Track: Financial Inclusion.
> Note: the underlying idea existed before the event. All code in this repo was written during the event.

**Prototype, synthetic data, not a credit decision.** Every name, amount and account number is
invented. Every external integration is simulated and labelled "simulated" in the app.

## Problem

Market vendors, small shops and riders in Thailand often earn steadily but cannot prove it. They have
no payslips, their income is spread across cash, PromptPay and several apps, and keeping books is
extra work at the end of a long day. Lenders that cannot see the income either decline or price for
the unknown, and informal credit fills the gap at a very high cost.

- **20.9 million** people in Thailand work informally, **52.4%** of everyone employed (National
  Statistical Office, Informal Employment Survey 2025).
- The Bank of Thailand's own example of a loan-shark advert: borrow 10,000 baht and repay 150 baht a
  day for 90 days. That is 13,500 baht back, which the Bank puts at **140% a year**. Regulated
  ceilings are far lower: 25% for personal loans under supervision and 33% for nano finance.

## Target users

- **Owners:** market vendors, small shops and gig riders who already use LINE every day. LINE
  reported 56 million monthly active users in Thailand in late 2025.
- **Lenders:** nano-finance and small-loan providers who are allowed to use alternative data but
  need evidence they can trust and check.

## Solution

- **It records income with almost no effort.** The owner taps **Take payment**, the customer scans
  the QR, and the payment gateway tells the app, which records the income by itself (the gateway is
  simulated). The evening check-in is one tap. A typed message such as "ขายได้ 1,200" works too,
  with no AI key needed.
- **It checks what it records.** The owner drops any file into the chat (bank statement, earnings
  screenshot). The app works out what it is, matches platform payouts to bank deposits, and gives
  every line a tier: bank-verified, payment-verified, platform-reported, confirmed estimate,
  self-declared, or flagged. A flagged line is a possible issue that is not counted. It is never an
  accusation.
- **It produces a Financial Passport a lender can verify.** Every figure has a source trail. The
  Passport is signed (Ed25519), so any changed number fails verification. Sharing uses a link that
  expires, can be revoked with one tap and logs every view.
- **It speaks first, but never acts alone.** It sends a short brief, a weekly summary and nudges
  about what needs the owner. Sharing only happens through a fixed approval button; typed text or a
  model can never trigger it.

With an OpenAI key, a model drives the chat: it reads each message and chooses what the app does.
Plain code still does the work and decides tiers, totals and flags (see "The model behind the chat").

## Demo

Start the app (see below), open <http://127.0.0.1:8000> on a phone-sized window and follow this
90-second script.

1. **Load the demo.** In the chat, open **Demo controls (simulated)** and tap **Load demo data**.
   This loads about three months of income for Somchai K., a grilled-pork stall.
2. **A payment records itself.** Tap **Take payment**, then **฿120**. A QR appears. Tap **Open the
   customer's screen (simulated)** and, on that screen, **Pay ฿120**. Back in the chat the card says
   "Paid" and the income is there, payment-verified. Nothing was typed and no statement was sent.
   (To scan the QR with a real phone, set `BASE_URL` to an address the phone can reach, such as your
   ngrok URL.)
3. **One-tap check-in.** Tap **Evening check-in now**, then **Same as usual**. A confirmed estimate
   for today's cash sales is recorded.
4. **Sunday summary.** Tap **Run Sunday summary now**. The weekly card shows income by source, how
   much is verified, and the next step to make the record more complete.
5. **Passport and statement.** Tap **Open Passport**. Tap any line to see its source trail. The
   courier line is struck through: "Possible issue detected. Not counted." Open a monthly statement
   PDF from the same page.
6. **Share, with consent.** Back in the chat tap **Share with a lender**, then **Yes, share** on the
   approval card. Open the lender view from the card: Passport, signature check, indicative loan
   products and the true-APR calculator.
7. **A tampered number fails.** Open **the signature check** from the lender view. Under **Tamper
   demo (simulated)** tap **Edit one number**. One number in the stored copy is edited and the page
   turns to "Not valid". Tap **Restore**.
8. **The owner is told.** Back in the chat: "Your lender opened your Passport."

To show the evidence flow from an empty state instead: tap **Reset**, agree to the consent message,
and drop the files from `data/synthetic/` into the chat. The app reads them, matches them and posts
the result by itself.

## How to run it

Python 3.11 or newer. No API keys, accounts or build step are needed.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Then open <http://127.0.0.1:8000>. The database, the signing key and the demo owner are created on
first start, inside the git-ignored `instance/` folder.

Run the tests with `pytest`.

**Optional settings.** Copy `.env.example` to `.env` (never commit it).

| Variable | What it adds |
| --- | --- |
| `OPENAI_API_KEY` | An OpenAI model drives the chat (below), reads earnings screenshots and PDFs, and transcribes voice notes. Without it the app answers with its built-in Thai/English rules, reads CSV statements with plain code, and reads the sample files from their expected outputs (shown as "simulated") |
| `OPENAI_MODEL` | Which model to use. Default `gpt-6-luna` |
| `LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN` | A real LINE bot (below) |
| `BASE_URL` | The public address used in share links |

### Connect real LINE

The chat at `/chat` is a simulator and needs nothing. To use a real LINE bot as well:

1. Create a Messaging API channel in the LINE Developers console. Copy its channel secret and a
   channel access token into `.env`.
2. Give the app a public HTTPS address: `ngrok http 8000`. Put that address in `.env` as `BASE_URL`.
3. In the console set the webhook URL to `https://<your-ngrok-address>/webhook/line`, enable "Use
   webhook" and switch off auto-reply messages.
4. Restart the app, add the bot as a friend and send it a message. The first LINE user to message
   the bot becomes the owner of this single-user demo; others are ignored.

The simulator and the LINE webhook share one handler, so they behave the same. The LINE path has unit
tests for signature checking and message conversion but has not been run against a live channel.

## How we used Codex

> **To be completed by the team.** Describe your real use of Codex here: coding, iteration,
> debugging, testing and other build work.
>
> Note for the team: the commits on this branch carry `Co-Authored-By: Claude` lines because this
> build was produced with Claude Code. Please describe tool use as it actually happened and check it
> against the event rules.

## Impact and scalability

- **For owners:** a record of income that builds itself, and evidence they control. They choose who
  sees it, for how long, and can withdraw access at any time.
- **For lenders:** income evidence with a source trail and a signature, instead of screenshots sent
  by chat. It supports a human decision; it does not make one.
- **Beyond the hackathon:** replace the simulated feeds with real ones. Bank merchant apps already
  send payment alerts into LINE, and the Bank of Thailand's "Your Data" programme is designed for
  consent-based sharing of a customer's own financial data. A pilot with one nano-finance lender and
  one market would test whether verified records change approval rates and pricing.

## Limitations and next steps

Assumptions made while building:

- **Expenses are self-declared.** Money out is whatever the owner types ("จ่ายค่าของ 300") or enters
  on the ledger page. Net is money in minus money out: the owner's working figure, not verified
  profit. The Passport stays evidence of income only. Bank statement withdrawals are not read.
- **One demo owner, no login.** Owner pages are open to anyone who can reach the server.
- **The model has not been run against a live OpenAI key.** The tool-calling chat is tested against
  a scripted model (`tests/test_agent.py`) and a local stand-in server. The request shape follows
  OpenAI's Chat Completions function calling, and `gpt-6-luna` and `gpt-transcribe` were taken from
  OpenAI's model list on 28 November 2026. Use "Test the connection" once a key is set. LINE messages
  go through the same model as the web chat, but the bot is untested against a live LINE channel.
- **Simulated integrations.** PromptPay payments, the bank feed and (without a key) the reading of
  images and PDFs are simulated. Real LINE is optional and untested against a live channel.
- **The payment gateway is simulated.** `lib/gateway.py` plays the part of a payment provider: it
  moves no money and is not a payment service, which would need a licence and a sponsoring bank.
  The real part is our side: `POST /webhook/payment` checks the signature on the raw body, confirms
  the charge, and records each payment once. In production that webhook would be called by a
  licensed payment partner, or by a bank's merchant QR service.
- **Illustrative loan products.** They are modelled on regulated product types with no brand names.
  The 25%, 24% and 33% ceilings come from a Bank of Thailand notice; the 36% pico ceiling was not
  confirmed against a primary source. Eligibility is indicative and is not a credit decision.
- **The tamper check supports a judgement.** It raises or lowers confidence from metadata and
  arithmetic. It never proves a file was changed.
- **Signing is a demonstration.** One local Ed25519 key, no rotation or hardware protection. This is
  not bank-grade security.
- **Proactive messages.** At most one nudge a day, none between 21:00 and 08:00 Thailand time, none
  before the owner allows them. The evening check-in and the Sunday summary are routines the owner
  opts into. The demo clock is simulated so a daytime demo outside Thailand is not blocked by quiet
  hours.
- **The share link appears in the chat history**, as it would in LINE. Only its hash is stored for
  checking links.
- **Thai in the PDF statement** is limited to short headings, because the PDF library does not fully
  shape Thai text.

Next: real payment and statement feeds with consent, expenses for a true profit view, accounts and
login, key management, and testing outcomes across age, gender and region before any real use.

## Team

> **To be completed by the team:** names of the three team members.

## The mock data: one file

All of the demo's mock data is in **`mock_data.json`** at the top of this folder, and **the app
reads it**. Every section says `used_by_app` (true or false) and how.

| Section | Used by the app? | What it is |
| --- | --- | --- |
| `owner`, `demo_clock` | Yes | The demo persona and the moment the demo starts |
| `evidence_documents` | Yes (10 of 13) | What each sample file contains. With no AI key the app takes a file's contents from here and says "read from sample data (simulated)". The three CSV copies are read by code instead |
| `self_declared_lines` | Yes | Income entered by hand |
| `daily_income`, `todays_payments` | Yes | About three months of daily income |
| `expenses` | Yes | About three months of money out |
| `loan_products` | Yes | The illustrative products on the lender view |
| `expected_results` | No | The answer the tests check; the app never reads it |

To show it in a demo: open the file, change a number, tap **Load demo data**, and the app shows the
change. The app also serves it at `/api/dev/mock-data` (linked from the More page). The image and
PDF files the evidence refers to are in `data/synthetic/`. Regenerate the file with
`python scripts/build_mock_data.py`.

## Money in and out, for people and for AI

The **ledger** (`/ledger`, or More, then Money in and out) lists every movement in and out with
today's, the week's and the month's net, and the full history by month. It is computed from the
live data on every read, so it is always current.

The same data is available to an AI, current and historical:

| Address | What it is |
| --- | --- |
| `/api/ai/context` | One self-explaining JSON document: today, last 7 days, month to date, history by month and week, breakdowns, recent entries, and notes on what each figure means |
| `/api/ledger.jsonl`, `/api/ledger.csv` | Every entry ever recorded, one per line |
| `/api/ledger`, `/api/ledger/summary?by=day\|week\|month` | Entries and totals for any date range |
| `instance/ledger/` | The same files on disk, refreshed every minute, for tools that read files |

With an `OPENAI_API_KEY`, the model that drives the chat is given that context with every message,
so it can answer free-form questions about the owner's money. Code checks that every number in its
answer appears in the ledger, and withholds the answer if not. Without a key, common questions
("how much today", "วันนี้ได้เท่าไร") get the summary card.

## The model behind the chat

Put `OPENAI_API_KEY=...` in a `.env` file and restart. From then on every typed message goes to an
OpenAI model (`lib/agent.py`), which decides what the app does by calling one of six tools:

| Tool the model can call | What tested code then does |
| --- | --- |
| `record_income` | Adds an income line. If the figure is not written in the owner's message, the owner is asked to tap to confirm it first |
| `record_expense` | Adds an expense. Refused if the figure is not written in the owner's message |
| `check_in` | Records today's cash sales as a confirmed estimate ("it was a quiet day") |
| `take_payment` | Shows a QR code through the payment gateway |
| `show` | Shows the summary, Passport, readiness or statements card |
| `start_share` | Shows the approval card. It shares nothing |

One sentence can do several things: "sold 2,000 by transfer and spent 500 on charcoal" records a
sale and an expense. Each choice appears in the chat as a quiet line ("AI chose: record income ·
฿2,000") and in the activity log with the model's name.

What the model cannot do, whatever it is told:

- **Share.** Only a tap on the approval card shares. The model can only make the card appear.
- **Invent a figure.** An amount must be written in the owner's own message, and a reply that
  contains a number found nowhere in the ledger is withheld.
- **Decide what counts.** Tiers, totals, matching and flags are computed by code.
- **Change consent or contact settings.** Typed commands such as "หยุด" (stop) are handled by fixed
  rules and never reach the model. Nothing reaches the model before the owner has consented.

If the model is unreachable the built-in rules answer instead, and the failure is written to the
activity log. The demo panel in the chat (the sliders button, top right) shows which is answering
and has a "Test the connection" link that makes one real call.

### Several bank accounts, one place

Ruam (รวม) means "to combine". The owner links each of their accounts (**More → My bank
accounts**, `/accounts`; simulated, with only the bank and the last four digits kept) and chooses:

- **a default account** that every QR pays into;
- **which accounts the stall's QR shows**, up to three. The page warns that one is easiest for
  customers, since PromptPay works between all Thai banks.

When the owner taps **Take payment**, the QR card says which account it pays into and offers a
one-tap switch to the others. The model can do it too ("show a QR for 150 into my SCB account").
Every payment remembers where it landed, so the summary card, the ledger and the model's briefing
pack split money in by account, and the **Summary** tab has chips to show **All accounts** or one. Statement deposits are matched to a linked account by its last four
digits. The demo data links three synthetic accounts (KBank, SCB, Krungthai) and files weekend QR
sales under SCB. Bank names are plain text, with no logos.

### It learns from its owner

Three more tools let the model get better with use (`lib/memory.py`):

| Tool | What it does |
| --- | --- |
| `look_up` | Reads any past record by date, money in or out, or a word ("charcoal"), with totals worked out by code. So the whole history is reachable, not just the last 15 lines |
| `remember` | Keeps one short note about the owner: "closed on Mondays", "tan means charcoal for the grill", "prefers short replies in Thai". It can rewrite a note by its id |
| `forget` | Deletes a note that is wrong, or that the owner asks it to drop |

The notes go into the model's instructions with every message. When the owner taps **Undo** or
says **No** to a proposed figure, code (not the model) writes a correction, and the model is told
not to repeat it. This does not train the model: it improves what the model is told each time,
which is instant and can be undone.

The fences: a note is never a source of figures (numbers in a reply still have to come from the
ledger, a look-up or the owner's message); account, ID and phone numbers and e-mail addresses are
masked before saving; notes are capped at 30, corrections at the newest 10; and the owner can read,
add and delete every note on **More → What Ruam remembers** (`/memory`). Reset clears it.

## For developers

- `PLAN.md` is the short build plan. `docs/API.md` is the API and page contract.
- `lib/` holds the logic (matching, metrics, signing, chat, nudges). `app/api/` holds the JSON API,
  `app/pages/` and `app/templates/` the pages. `data/synthetic/` holds the synthetic evidence files
  and the outputs they must produce.
- The synthetic set is a regression target: average monthly income 18,000 baht, range 16,300 to
  20,000, 3 of 3 stable months, 81% verified, one flagged line.

## Sources

- National Statistical Office of Thailand, Informal Employment Survey 2025:
  <https://www.nso.go.th/nsoweb/storage/survey_detail/2026/20251126091907_74347.pdf>
- Bank of Thailand, informal lending explainer with the 150-baht-a-day example:
  <https://www.bot.or.th/th/satang-story/fraud/loan-shark.html>
- Bank of Thailand, interest ceilings for supervised lenders:
  <https://www.bot.or.th/content/dam/bot/documents/th/our-services/bot-license-check/interest.pdf>
- Bank of Thailand, "Your Data" programme:
  <https://www.bot.or.th/th/financial-innovation/digital-finance/open-data/Your_Data_Project.html>
- DataReportal, Digital 2026: Thailand (LINE user figure):
  <https://datareportal.com/reports/digital-2026-thailand>
- Sarabun font, SIL Open Font License (`app/static/fonts/OFL.txt`).
