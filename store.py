"""JSON persistence for SIPs, executions and the audit log.

Stdlib only. Writes are atomic (temp file + os.replace) so a crash
mid-save cannot corrupt the ledger. No personal data is stored beyond
what the user typed in conversation (audit log) — keep the store file
out of git (see .gitignore).
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from gold_service import GoldAssistant, MockGoldAPI, Receipt, SIP


def save_state(assistant: GoldAssistant, path: str | Path) -> None:
    data = {
        "version": 1,
        "executions": [r.to_dict() for r in assistant.api.executions],
        "sips": [s.to_dict() for s in assistant.sips.values()],
        "audit_log": assistant.audit_log,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_state(path: str | Path,
               api: MockGoldAPI | None = None) -> GoldAssistant:
    """Load saved state, or return a fresh assistant if no file exists."""
    assistant = GoldAssistant(api=api)
    path = Path(path)
    if not path.exists():
        return assistant
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    assistant.api.executions = [Receipt.from_dict(r)
                                for r in data.get("executions", [])]
    assistant.sips = {s.id: s for s in
                      (SIP.from_dict(d) for d in data.get("sips", []))}
    assistant.audit_log = list(data.get("audit_log", []))
    if assistant.api.executions:
        assistant.last_receipt = assistant.api.executions[-1]
    return assistant
