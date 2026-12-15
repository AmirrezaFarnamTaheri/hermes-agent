"""Profile-local replay guard for managed Gmail sends with stable dispatch identities."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from hermes_constants import get_hermes_home
from tools.connectors.gateway.errors import ToolGatewayError
from tools.skill_usage import skill_file_lock
from utils import atomic_json_write

_LIMIT = 1024


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _read(path: Path) -> dict:
    try:
        records = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(records, dict):
        raise ValueError("Unreadable connector receipts")
    return records


def _path():
    return get_hermes_home() / "connector-receipts" / "gmail.json"


def reserve(call, planned):
    """Reserve before sending. Never discard unknown effects to admit new work."""
    if not call or not call.turn_id or not call.tool_call_id:
        return None
    ids = {p.position: _digest([call.turn_id, call.tool_call_id, p.position])
           for p in planned if p.connector.lower() == "gmail" and p.tool.upper() in {"GMAIL_SEND_EMAIL", "SEND_EMAIL"}}
    if not ids:
        return None
    path = _path()
    fingerprints = {ids[p.position]: _digest([p.tool, p.arguments]) for p in planned if p.position in ids}
    with skill_file_lock(path.with_suffix(".lock")):
        records = _read(path)
        for key in ids.values():
            if key in records:
                if len(planned) > 1 or records[key]["fingerprint"] != fingerprints[key]:
                    raise ToolGatewayError("Prior send recorded. Batch blocked. Verify each operation in Gmail.",
                                           code="OUTCOME_UNKNOWN")
                if records[key]["state"] == "confirmed":
                    raise ToolGatewayError("This Gmail send already succeeded. Do not send again.", code="ALREADY_SENT")
                raise ToolGatewayError("Check Gmail Sent before taking further action.", code="OUTCOME_UNKNOWN")
        now = time.time()
        records = {k: v for k, v in records.items()
                   if v["state"] != "confirmed" or now - v["at"] < 7 * 86400}
        if len(records) + len(ids) > _LIMIT:
            raise ToolGatewayError("Review outstanding Gmail receipts before sending.", code="RECEIPT_LIMIT")
        for key in ids.values():
            records[key] = {"at": now, "state": "unknown", "fingerprint": fingerprints[key]}
        atomic_json_write(path, records, mode=0o600, fsync_dir=True)
    return path, ids, now


def settle(reservation, planned, results):
    if not reservation:
        return
    path, ids, started = reservation
    with skill_file_lock(path.with_suffix(".lock")):
        records = _read(path)
        for plan, result in zip(planned, results):
            key = ids.get(plan.position)
            if not key:
                continue
            if records.get(key, {}).get("at") != started:
                raise ToolGatewayError("Receipt changed during dispatch. Verify Gmail Sent.", code="OUTCOME_UNKNOWN")
            error = result.get("error")
            if error is None:
                records[key].update(at=time.time(), state="confirmed")
            elif error.get("code") in {"TOOL_NOT_FOUND", "NOT_DISPATCHED", "CONNECTION_REQUIRED", "TOOL_NOT_ALLOWED"}:
                records.pop(key, None)
        atomic_json_write(path, records, mode=0o600, fsync_dir=True)


def reconcile(key: str, outcome: str):
    """Only an operator who checked the mailbox should clear an interrupted send."""
    path = _path()
    with skill_file_lock(path.with_suffix(".lock")):
        records = _read(path)
        row = records.get(key)
        if not row or row["state"] != "unknown" or time.time() - row["at"] < 120:
            raise ValueError("Receipt missing, settled or too recent. Stop the sender and verify Gmail first.")
        if outcome == "sent":
            row.update(at=time.time(), state="confirmed")
        elif outcome == "not-sent":
            del records[key]
        else:
            raise ValueError("Expected sent or not-sent")
        atomic_json_write(path, records, mode=0o600, fsync_dir=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stop the sender and check Gmail Sent before resolving.")
    parser.add_argument("--resolve", nargs=2, metavar=("ID", "sent|not-sent"))
    options = parser.parse_args()
    if options.resolve:
        reconcile(*options.resolve)
    else:
        for receipt, record in _read(_path()).items():
            if record["state"] == "unknown":
                print(receipt, time.ctime(record["at"]))
