# Digital Gold Assistant — Simplify Money Take-Home (Task 2)

**Aditya Raj Singh** · Software Engineering Intern (Gen AI Python) assignment

A conversational Python service for digital gold that can:

- **A. Answer questions** about gold (price, charges, purity, safety, SIPs)
  in English/Hinglish — without pushing a purchase and without giving
  personalised investment advice.
- **B. Execute a one-time purchase** conversationally: parse the amount
  (English + Hinglish), ask if it's missing, accept mid-flow changes,
  show an exact quote (gold value + fee + GST = total), and execute only
  after explicit confirmation.
- **C. Run gold SIPs**: create (daily/weekly/monthly), execute
  installments when due (including catch-up), pause, resume, cancel,
  with a full ledger per SIP.

## Run it (fresh clone, nothing to install)

Requires Python 3.10+. **Zero third-party dependencies** — standard
library only, so there is no install step and nothing to pin.

```bash
python3 cli.py --demo        # scripted walkthrough, no input needed
python3 cli.py               # interactive chat
python3 cli.py --store state.json                 # persist SIPs/ledger
python3 cli.py --store state.json --run-due 2027-01-19   # simulated clock:
                                  # execute SIP installments due by that date
python3 -m unittest discover -t . -s tests -v     # 55 tests
```

Try in the chat: `gold ka bhav kitna hai?` · `kya mujhe gold lena
chahiye?` · `5000 ka gold lena hai` → `actually make it do hazaar` →
`confirm` · `har mahine 1000 ka SIP start karo` · `my sips`.

Configuration is via environment variables (see `.env.example`); no
secrets are needed because the gold API is mocked. If a real price/API
key were introduced, it would be read from an env var the same way and
never committed.

## Architecture

```
cli.py            Interactive chat, --demo walkthrough, --run-due scheduler
gold_service.py   All domain logic:
                    parse_amount()   English/Hinglish/Indian-format amounts
                    MockGoldAPI      quote() + execute() with failure injection
                    Quote / Receipt  Decimal money, price-lock expiry
                    SIP              calendar logic + ledger
                    GoldAssistant    conversation state machine + audit log
store.py          Atomic JSON persistence (SIPs, executions, audit log)
tests/            55 unit tests (parsing, conversation, purchase, SIP, CLI/store)
docs/             Task 0 one-pager and Task 1 teardown templates
```

The conversation is a small explicit state machine
(`idle → awaiting_amount → awaiting_confirm → done`) rather than an LLM
call, deliberately: money movement must be deterministic and testable.
An LLM layer, if added, belongs in intent *understanding* only, behind
the same quote → confirm → execute boundary — it would never be able to
execute a purchase itself.

## Money, idempotency and failure semantics

- **Exact money:** all amounts are `Decimal`. A quote breaks the total
  payable into gold value + fee + GST that sum to the total exactly (to
  the paisa); grams are rounded *down* to 4 decimal places so the user
  is never credited gold they didn't pay for. The charged amount is
  always the confirmed quote total.
- **Price lock:** quotes expire after 120 seconds (configurable).
  Confirming an expired quote never executes at the stale price; it
  re-quotes and asks again.
- **Idempotency:** every execution carries a key. Replaying the same
  key returns the original receipt and charges nothing. Reusing a key
  for a *different* quote raises a conflict instead of silently
  charging. SIP installments derive keys from `sip_id + due_date`, so
  re-running the scheduler can never double-charge.
- **Graceful failure:** if quoting or executing fails, nothing is
  charged, the user is told so plainly, and the pending quote is kept
  so the same confirmation can be retried safely. A failed SIP
  installment is recorded in the ledger as `failed`, its due date does
  not advance (it retries next run), and other SIPs still process.
- **Traceable logs:** every message and state change is appended to a
  structured audit log with timestamp + per-turn trace id (and emitted
  via the stdlib `logging` logger; `--verbose` shows it).

## Assumptions (mock values — documented, configurable)

| Assumption | Value | Why |
|---|---|---|
| Gold price | Rs 6,500/gram (`GOLD_PRICE_PER_GRAM`) | Mock; no live feed in scope |
| Platform fee | 0.5% of total (`GOLD_FEE_RATE`) | Typical digital-gold spread/fee range |
| GST | 3% on gold value (`GOLD_GST_RATE`) | India's GST rate on gold |
| Min / max order | Rs 10 / Rs 10,00,000 | Rs 10 matches the Task 1 purchase |
| Quote TTL | 120 s | Long enough to read, short enough to be honest |
| SIP "when due" | `run_due_sips(today)` + `--run-due` simulated clock | No always-on scheduler in a take-home; the function is what a cron would call |
| Monthly SIP dates | Same day-of-month, clamped to month end (31 Jan → 28 Feb) | Standard calendar behaviour |

If Simplify Money specifies different mock rates, they are one env var
or one constant each — no logic changes.

## Decision log

1. **CLI + library, not a web API.** The assignment allows either; a CLI
   makes the conversation (the actual product surface being tested)
   directly demonstrable, and `GoldAssistant.handle()` is the same entry
   point an HTTP handler would call.
2. **Deterministic state machine over an LLM for money movement.**
   Unseen-input robustness for amounts/confirmations is easier to prove
   with tests; an LLM would add nondeterminism exactly where exactness
   matters. Hinglish is handled by a real parser (word numbers like
   `do hazaar paanch sau` = 2500), not a lookup of example phrases.
3. **Advice boundary is a feature, not a refusal.** "Kya gold lena
   chahiye?" gets educational factors + a pointer to a registered
   adviser, and is detected *before* purchase intent so "lena chahiye"
   is never misread as an order. Q&A answers never end in a buy push.
4. **Non-amount numbers are stripped before parsing** ("24 karat",
   "10 gram", "5 percent"), and number words only count with a scale
   word — so "do you sell gold?" is not read as Rs 2.
5. **Failed SIP installments don't advance the due date.** Skipping a
   missed installment silently would break the user's averaging plan;
   retrying with an idempotent key is safe. Catch-up executes each
   missed installment at the current mock price (a real system would
   need a policy here — noted as unfinished).
6. **JSON file persistence, atomic writes.** Enough for a take-home;
   the store interface (`save_state`/`load_state`) is where a database
   would slot in.

## AI-assistance disclosure

As the assignment explicitly encourages: I used AI tools (Muse) while
building this — for scaffolding, code generation, test expansion and
documentation drafting. The design decisions above, the assumptions,
and the final review of behaviour (especially money/idempotency
semantics) are mine, and I can explain every part of the code.
[FILL: adjust this paragraph in your own words before submitting —
what you personally wrote/changed/tested.]

## Unfinished / known limitations (honest list)

- Gold price, fee and GST are **mock assumptions** (table above), not a
  live feed or Simplify Money's real rates.
- No real payment/KYC integration; execution is against `MockGoldAPI`.
- SIP catch-up prices all missed installments at today's mock price; a
  production policy (skip vs. catch up, price date) is undecided.
- No sell/redeem flow, no portfolio/holdings view beyond SIP ledgers,
  no user accounts/auth — single-user local state.
- Conversation understanding is rule-based: it covers English/Hinglish
  gold intents and amounts, but not arbitrary phrasing, typos beyond
  common variants, or multi-intent messages.
- Persistence is a local JSON file, not a database; no concurrency
  control beyond atomic file replacement.
- Bonus items not attempted: voice input, second specialist + router,
  reconciliation anomaly detection.

## Tests

55 tests, all passing (`python3 -m unittest discover -t . -s tests`):
amount parsing (Indian grouping, ₹, 1.5k, Hinglish words, purity/weight
numbers ignored), advice boundary and off-topic handling, quote
breakdown summing exactly, zero/negative/below-min/above-max amounts,
mid-flow changes, cancellation, quote expiry, price-fetch and execute
failures with safe retry, idempotency (replay + conflict), SIP calendar
(month-end/leap year), catch-up, pause/resume/cancel, failed-installment
retry, persistence round-trip, and CLI demo/`--run-due`.
