# ReconcileHub - in-memory reconciliation service.
#
# One lock guards everything. Simple, and it keeps matches, settles and
# batches atomic without having to think about lock ordering.

import copy
import re
import threading
from datetime import date

from models import ServiceError


AMOUNT_RE = re.compile(r"[0-9]+")
DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")

# "paying for:" / "paying off:" in the memo. The i also matches the Turkish
# dotted capital I and dotless i, so those go in the class explicitly and
# IGNORECASE takes care of the rest. We do NOT fold the whole memo first,
# the invoice id after the marker is case sensitive.
MARKER_RE = re.compile(r"pay[iIİı]ng for:|pay[iIİı]ng off:", re.IGNORECASE)

BATCH_KEYS = {"payment", "forgiveness", "key"}


def _amount(text):
    # int() alone would accept "1_0" and signs, isdigit() accepts unicode
    # digits, so check the characters first.
    if not AMOUNT_RE.fullmatch(text):
        raise ServiceError(400, "invalid_input")
    value = int(text)
    if value <= 0:
        raise ServiceError(400, "invalid_input")
    return value


def _check_date(text):
    m = DATE_RE.fullmatch(text)
    if m is None:
        raise ServiceError(400, "invalid_input")
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise ServiceError(400, "invalid_input")


class ReconciliationService:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._invoices = {}
        self._cache = {}  # key -> ((payment, forgiveness), response)

    def register_invoices(self, invoices: list[str]) -> tuple[int, dict]:
        with self._lock:
            rows = self._validate_batch(invoices)
            # only check the ledger once every row is valid
            for inv_id, _, _ in rows:
                if inv_id in self._invoices:
                    raise ServiceError(409, "duplicate_invoice")
            for inv_id, due, cents in rows:
                self._invoices[inv_id] = {
                    "invoice_id": inv_id,
                    "due_date": due,
                    "amount_cents": cents,
                    "status": "UNPAID",
                    "settled_by_payment_id": None,
                }
            return 201, {"registered_count": len(rows)}

    def _validate_batch(self, invoices):
        if not isinstance(invoices, list) or not invoices:
            raise ServiceError(400, "invalid_input")
        rows = []
        seen = set()
        for entry in invoices:
            if not isinstance(entry, str):
                raise ServiceError(400, "invalid_input")
            parts = entry.split(", ")
            if len(parts) != 3:
                raise ServiceError(400, "invalid_input")
            inv_id = parts[0].strip()
            due = parts[1].strip()
            amount = parts[2].strip()
            if not 1 <= len(inv_id) <= 64:
                raise ServiceError(400, "invalid_input")
            _check_date(due)
            cents = _amount(amount)
            if inv_id in seen:
                raise ServiceError(409, "duplicate_invoice")
            seen.add(inv_id)
            rows.append((inv_id, due, cents))
        return rows

    def reconcile_payment(
        self, payment: str, forgiveness: int = 0, key: str | None = None
    ) -> tuple[int, dict]:
        with self._lock:
            return self._reconcile(payment, forgiveness, key)

    def _parse_payment(self, payment, forgiveness, key):
        if type(forgiveness) is not int or forgiveness < 0:
            raise ServiceError(400, "invalid_input")
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 64):
            raise ServiceError(400, "invalid_input")
        if not isinstance(payment, str):
            raise ServiceError(400, "invalid_input")
        parts = payment.split(", ")
        if len(parts) < 2:
            raise ServiceError(400, "invalid_input")
        pay_id = parts[0].strip()
        if not 1 <= len(pay_id) <= 64:
            raise ServiceError(400, "invalid_input")
        amount = _amount(parts[1].strip())
        memo = ", ".join(parts[2:]) if len(parts) > 2 else ""
        return pay_id, amount, memo

    def _reconcile(self, payment, forgiveness, key):
        # validate first: a bad request is a 400 even if the key is known
        pay_id, amount, memo = self._parse_payment(payment, forgiveness, key)
        if key is not None:
            cached = self._cache.get(key)
            if cached is not None:
                if cached[0] != (payment.strip(), forgiveness):
                    raise ServiceError(409, "idempotency_conflict")
                return 200, copy.deepcopy(cached[1])

        inv, tier = self._match(amount, memo, forgiveness)
        if inv is not None:
            status, payload = self._settle(inv, pay_id, amount, tier)
        else:
            status, payload = 200, {
                "status": "UNMATCHED",
                "payment_id": pay_id,
                "settled_invoice_id": None,
                "tier_used": None,
                "message": f"Payment {pay_id} could not be matched to any invoice",
            }
        if key is not None:
            self._cache[key] = ((payment.strip(), forgiveness), copy.deepcopy(payload))
        return status, copy.deepcopy(payload)

    def _match(self, amount, memo, forgiveness):
        unpaid = [i for i in self._invoices.values() if i["status"] == "UNPAID"]

        # tier 1: explicit id in the memo, first one naming an unpaid invoice wins
        for m in MARKER_RE.finditer(memo):
            cand = memo[m.end():].split(",", 1)[0].strip()
            if not cand:
                continue
            inv = self._invoices.get(cand)
            if inv is not None and inv["status"] == "UNPAID":
                return inv, "id"

        # tier 2: exact amount
        exact = [i for i in unpaid if i["amount_cents"] == amount]
        if exact:
            return min(exact, key=lambda i: self._rank(i, amount)), "exact"

        # tier 3: fuzzy, only when forgiveness > 0
        if forgiveness > 0:
            fuzzy = [i for i in unpaid if abs(i["amount_cents"] - amount) <= forgiveness]
            if fuzzy:
                return min(fuzzy, key=lambda i: self._rank(i, amount)), "fuzzy"

        return None, None

    def _rank(self, inv, amount):
        # earliest due date, then closest amount, then smallest id.
        # YYYY-MM-DD strings sort in date order.
        return (inv["due_date"], abs(inv["amount_cents"] - amount), inv["invoice_id"])

    def _settle(self, inv, pay_id, amount, tier):
        inv["status"] = "PAID"
        inv["settled_by_payment_id"] = pay_id
        return 201, {
            "status": "MATCHED",
            "payment_id": pay_id,
            "settled_invoice_id": inv["invoice_id"],
            "tier_used": tier,
            "message": f"Payment {pay_id} paid {amount} for invoice {inv['invoice_id']} due on {inv['due_date']}",
        }

    def list_invoices(self) -> tuple[int, list[dict]]:
        with self._lock:
            rows = sorted(self._invoices.values(),
                          key=lambda i: (i["due_date"], i["invoice_id"]))
            return 200, copy.deepcopy(rows)

    def reconcile_batch(self, payments: list[dict]) -> tuple[int, dict]:
        with self._lock:
            if not isinstance(payments, list) or not payments:
                raise ServiceError(400, "invalid_input")
            # snapshot both stores so a failed batch rolls back cleanly
            old_invoices = copy.deepcopy(self._invoices)
            old_cache = copy.deepcopy(self._cache)
            results = []
            try:
                for row in payments:
                    if not isinstance(row, dict):
                        raise ServiceError(400, "invalid_input")
                    if "payment" not in row or not set(row) <= BATCH_KEYS:
                        raise ServiceError(400, "invalid_input")
                    status, payload = self._reconcile(
                        row["payment"], row.get("forgiveness", 0), row.get("key")
                    )
                    results.append({"status": status, "body": copy.deepcopy(payload)})
            except ServiceError:
                self._invoices = old_invoices
                self._cache = old_cache
                raise
            return 200, {"results": results}
