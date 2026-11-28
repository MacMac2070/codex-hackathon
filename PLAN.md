# TangTua AI: build plan

A proactive financial assistant that lives in a LINE-style chat for Thai micro and small
businesses. It records income as automatically as possible, checks it against bank deposits,
and produces a signed Financial Passport the owner can share with a lender.

Prototype, synthetic data, not a credit decision.

## Principles

- **Frictionless.** Nothing to set up, no typing needed to record income, one drop zone for any
  file, no refresh buttons, one-tap sharing.
- **AI reads and words things. Plain code decides** tiers, totals and flags.
- **The app speaks first but never acts alone.** Sharing or extending needs an explicit Yes on a
  fixed button; typed text or a model can never trigger it.
- **"Flagged" means possible issue, not counted.** It is never an accusation.
- **Bank credits only verify.** They never become income, so nothing is counted twice.

## Shape

The build follows the Income Passport team plan (contracts, tables, pipeline, matching rules,
metrics, tests) written in Python, with the TangTua ideas added on top.

```
app/main.py            FastAPI entry point; mounts every router in app/api and app/pages
app/api/               JSON API (same paths as the Income Passport API table)
app/pages/             HTML pages: /chat /upload /passport /review /share/{token} /consent ...
app/templates, static  Jinja2 templates, mobile-first CSS, vanilla JS
lib/types.py           shared contracts (tiers, flags, Passport shape)
lib/db.py              SQLite tables
lib/matching.py        flags and bank-credit matching
lib/metrics.py         monthly average, stability, verified share
lib/extraction.py      evidence file to structured document (fixture fallback with no key)
lib/tamper.py          consistency and metadata checks on evidence
lib/summary.py         two-sentence summary in Thai and English, no new numbers
data/synthetic/        ten synthetic evidence files and their expected outputs
fixtures/passport.json the Passport the synthetic set should produce
tests/                 pytest
```

## Build order

1. Fixture API: contracts, fixture `GET /api/passport`, stub upload.
2. Synthetic evidence files, expected outputs, tables.
3. Evidence pipeline with type auto-detect and fixture fallback.
4. Flags, matching, metrics; output must equal `data/synthetic/expected/passport.json`.
5. Passport page, source trail, flagged display, summary text.
6. Share links: create, view with logging, expire, revoke, reset.
7. Chat front door and automatic capture (simulated PromptPay, one-tap check-in), LINE webhook.
8. Ed25519-signed Passport, `/verify/{id}`, lender view with loan products and APR calculator.
9. Proactive nudges, scheduler, demo clock, monthly statement PDF.
10. Thai and English toggle, README, three clean demo runs.

## Cut order if time runs short

Voice input, live LINE polish, extra nudge types, review page, APR calculator.
Never cut: matching, the source trail, the flagged-line demo.

## Test targets (synthetic set)

Average monthly counted income 18,000 baht; range 16,300 to 20,000; stable months 3 of 3;
verified share 0.81 (43,800 of 54,000); one flagged line.
