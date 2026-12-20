"""Command-line interface for the digital-gold assistant.

Usage:
    python3 cli.py                  # interactive chat
    python3 cli.py --demo           # scripted walkthrough (no input needed)
    python3 cli.py --run-due 2027-01-15   # run SIP installments due by a date
                                          # (simulated clock for the demo)
    python3 cli.py --store state.json     # persist SIPs/ledger to a file

Environment (see .env.example): GOLD_PRICE_PER_GRAM, GOLD_GST_RATE,
GOLD_FEE_RATE, GOLD_MIN_AMOUNT, GOLD_MAX_AMOUNT, GOLD_QUOTE_TTL_SECONDS.
No secrets are required; the gold API is mocked.
"""
from __future__ import annotations

import argparse
import logging
import sys
import uuid
from datetime import date

from gold_service import GoldAssistant
from store import load_state, save_state

DEMO_SCRIPT = [
    "gold ka price kitna hai?",
    "kya mujhe gold lena chahiye?",          # advice boundary
    "5000 ka gold lena hai",
    "actually make it do hazaar",            # mid-flow change, Hinglish
    "confirm",
    "har mahine 1000 ka SIP start karo",
    "my sips",
    "what is the weather today?",            # off-topic
]


def run_demo(assistant: GoldAssistant) -> None:
    print("=== Demo conversation (mock price, nothing real is bought) ===")
    for line in DEMO_SCRIPT:
        print(f"\nYou: {line}")
        print(f"Bot: {assistant.handle(line, idempotency_key='demo-1')}")
    print("\n--- Running SIP installments due today ---")
    for entry in assistant.run_due_sips(date.today()):
        print(entry)
    print("\n" + assistant.describe_sips())


def run_interactive(assistant: GoldAssistant, store_path: str | None) -> None:
    print("Digital gold assistant (mock). Type 'help' or 'quit'.")
    print("Try: 'gold ka bhav kitna hai?', '1000 ka gold lena hai', "
          "'har mahine 500 ka SIP', 'my sips'.")
    session_key = str(uuid.uuid4())
    while True:
        try:
            line = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if line.lower() in ("quit", "exit", "bye"):
            break
        if line.lower() == "run due":
            entries = assistant.run_due_sips(date.today())
            print(f"Bot: ran {len(entries)} due installment(s).")
            for entry in entries:
                print(" ", entry)
        else:
            # One idempotency key per confirm intent: a fresh key is
            # minted after each executed purchase by rotating on 'done'.
            reply = assistant.handle(line, idempotency_key=session_key)
            print(f"Bot: {reply}")
            if reply.startswith("Done."):
                session_key = str(uuid.uuid4())
        if store_path:
            save_state(assistant, store_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true",
                        help="run the scripted demo conversation")
    parser.add_argument("--store", metavar="PATH",
                        help="JSON file to persist SIPs/ledger")
    parser.add_argument("--run-due", metavar="YYYY-MM-DD",
                        help="execute SIP installments due on/before "
                             "this date (simulated clock), then exit")
    parser.add_argument("--verbose", action="store_true",
                        help="show structured audit logs on stderr")
    args = parser.parse_args(argv)

    if args.verbose:
        logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                            format="%(levelname)s %(name)s %(message)s")

    assistant = (load_state(args.store) if args.store
                 else GoldAssistant())

    if args.run_due:
        try:
            today = date.fromisoformat(args.run_due)
        except ValueError:
            parser.error("--run-due must be YYYY-MM-DD")
        entries = assistant.run_due_sips(today)
        print(f"Ran {len(entries)} installment(s) due on/before {today}:")
        for entry in entries:
            print(" ", entry)
        print(assistant.describe_sips())
    elif args.demo:
        run_demo(assistant)
    else:
        run_interactive(assistant, args.store)

    if args.store:
        save_state(assistant, args.store)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
