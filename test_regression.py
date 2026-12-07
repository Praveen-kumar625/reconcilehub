"""Regression tests for ReconcileHub edge cases (beyond the visible tests)."""

import threading
import unittest

from models import ServiceError
from service import ReconciliationService


class Cases(unittest.TestCase):
    def error(self, status, code, fn, *args, **kwargs):
        with self.assertRaises(ServiceError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (status, code))

    def svc(self, *rows):
        s = ReconciliationService()
        if rows:
            s.register_invoices(list(rows))
        return s

    # ---- invoice validation -------------------------------------------

    def test_empty_invoice_list(self):
        self.error(400, "invalid_input", ReconciliationService().register_invoices, [])

    def test_invoice_non_list(self):
        self.error(
            400, "invalid_input", ReconciliationService().register_invoices, "x"
        )

    def test_invoice_wrong_part_count(self):
        s = ReconciliationService()
        self.error(400, "invalid_input", s.register_invoices, ["INV-1, 2026-03-01"])
        self.error(
            400, "invalid_input", s.register_invoices, ["INV-1, 2026-03-01, 100, x"]
        )
        self.error(400, "invalid_input", s.register_invoices, ["INV-1,2026-03-01,100"])
        self.assertEqual(s.list_invoices()[1], [])

    def test_invoice_bad_dates(self):
        s = ReconciliationService()
        for bad in ["2026-02-30", "2026-13-01", "2026-3-01", "26-03-01",
                    "2026/03/01", "٢٠٢٦-03-01", "0000-01-01", "2026-00-10"]:
            self.error(
                400, "invalid_input", s.register_invoices, [f"I, {bad}, 100"]
            )
        self.assertEqual(s.list_invoices()[1], [])

    def test_invoice_leap_day(self):
        s = ReconciliationService()
        self.assertEqual(
            s.register_invoices(["I, 2024-02-29, 100"])[0], 201
        )
        self.error(
            400, "invalid_input", s.register_invoices, ["J, 2025-02-29, 100"]
        )

    def test_invoice_bad_amounts(self):
        s = ReconciliationService()
        for bad in ["0", "-5", "+5", "1_0", "10.5", "١٠٠", "", "  ", "1e3"]:
            self.error(
                400, "invalid_input", s.register_invoices, [f"I, 2026-03-01, {bad}"]
            )
        self.assertEqual(s.list_invoices()[1], [])

    def test_invoice_leading_zero_amount(self):
        s = ReconciliationService()
        s.register_invoices(["I, 2026-03-01, 007"])
        self.assertEqual(s.list_invoices()[1][0]["amount_cents"], 7)

    def test_invoice_id_bounds(self):
        s = ReconciliationService()
        self.error(400, "invalid_input", s.register_invoices, [", 2026-03-01, 100"])
        self.error(
            400, "invalid_input", s.register_invoices, ["   , 2026-03-01, 100"]
        )
        self.error(
            400, "invalid_input", s.register_invoices, [f"{'x' * 65}, 2026-03-01, 100"]
        )
        self.assertEqual(
            s.register_invoices([f"{'x' * 64}, 2026-03-01, 100"])[0], 201
        )

    def test_invoice_whitespace_trimmed(self):
        s = ReconciliationService()
        s.register_invoices(["  INV-1  ,  2026-03-01  ,  100  "])
        self.assertEqual(s.list_invoices()[1][0]["invoice_id"], "INV-1")

    def test_duplicate_within_batch(self):
        s = ReconciliationService()
        self.error(
            409,
            "duplicate_invoice",
            s.register_invoices,
            ["A, 2026-03-01, 100", "B, 2026-03-02, 100", "A, 2026-03-03, 100"],
        )
        self.assertEqual(s.list_invoices()[1], [])  # atomic: nothing stored

    def test_duplicate_against_ledger(self):
        s = self.svc("A, 2026-03-01, 100")
        self.error(
            409, "duplicate_invoice", s.register_invoices, ["B, 2026-03-02, 100", "A, 2026-03-03, 100"]
        )
        self.assertEqual(len(s.list_invoices()[1]), 1)  # B not stored either

    def test_first_error_wins_ledger_dup_vs_malformed(self):
        # Ledger duplicates are checked only after ALL rows are valid, so the
        # malformed row (encountered during validation) wins over the dup.
        s = self.svc("A, 2026-03-01, 100")
        self.error(
            400,
            "invalid_input",
            s.register_invoices,
            ["A, 2026-03-02, 100", "not a row"],
        )

    def test_first_error_wins_batch_dup_vs_malformed(self):
        # Within-batch duplicates are checked in input order, so the dup at
        # row 2 wins over the malformed row 3.
        s = ReconciliationService()
        self.error(
            409,
            "duplicate_invoice",
            s.register_invoices,
            ["A, 2026-03-01, 100", "A, 2026-03-02, 100", "not a row"],
        )

    def test_successive_registrations_append(self):
        s = self.svc("A, 2026-03-01, 100")
        s.register_invoices(["B, 2026-03-02, 200"])
        self.assertEqual(
            [i["invoice_id"] for i in s.list_invoices()[1]], ["A", "B"]
        )

    # ---- payment parsing ----------------------------------------------

    def test_payment_bad_shapes(self):
        s = self.svc("A, 2026-03-01, 100")
        for bad in ["", "p", "p, ", ", 100", "p, 0", "p, -1", "p, 1_0", "p, ١٠٠"]:
            self.error(400, "invalid_input", s.reconcile_payment, bad)
        self.error(400, "invalid_input", s.reconcile_payment, 123)
        self.error(400, "invalid_input", s.reconcile_payment, None)

    def test_payment_id_bounds(self):
        s = self.svc("A, 2026-03-01, 100")
        self.error(400, "invalid_input", s.reconcile_payment, "x" * 65 + ", 100")
        self.assertEqual(s.reconcile_payment("x" * 64 + ", 100")[0], 201)

    def test_forgiveness_validation(self):
        s = self.svc("A, 2026-03-01, 100")
        self.error(400, "invalid_input", s.reconcile_payment, "p, 99", forgiveness=True)
        self.error(400, "invalid_input", s.reconcile_payment, "p, 99", forgiveness=-1)
        self.error(400, "invalid_input", s.reconcile_payment, "p, 99", forgiveness=1.5)
        self.error(400, "invalid_input", s.reconcile_payment, "p, 99", forgiveness="1")

    def test_key_validation(self):
        s = self.svc("A, 2026-03-01, 100")
        self.error(400, "invalid_input", s.reconcile_payment, "p, 100", key="")
        self.error(400, "invalid_input", s.reconcile_payment, "p, 100", key="x" * 65)
        self.error(400, "invalid_input", s.reconcile_payment, "p, 100", key=123)
        # Whitespace is significant: a single space is a valid 1-char key.
        self.assertEqual(s.reconcile_payment("p, 100", key=" ")[0], 201)

    def test_memo_commas_preserved(self):
        # Tier 1 ID extraction stops at the next comma, so the memo's own
        # commas must survive parsing.
        s = self.svc("INV A, 2026-03-01, 100")
        status, res = s.reconcile_payment("p, 5, note, paying for:INV A, thanks")
        self.assertEqual(res["settled_invoice_id"], "INV A")
        self.assertEqual(res["tier_used"], "id")

    # ---- tier 1 ---------------------------------------------------------

    def test_tier1_marker_variants(self):
        for memo in [
            "PAYING FOR: A",
            "Paying Off: A",
            "paying for:A",
            "paying off:  A  ",
            "xx paying for: A",
        ]:
            s = self.svc("A, 2026-03-01, 999")
            _, res = s.reconcile_payment(f"p, 1, {memo}")
            self.assertEqual(res["tier_used"], "id", memo)
            self.assertEqual(res["settled_invoice_id"], "A", memo)

    def test_tier1_turkish_i_markers(self):
        # U+0130 dotted capital I and U+0131 dotless small i are equivalent
        # to ASCII "i" in the marker only.
        for memo in ["PAY\u0130NG FOR: A", "pay\u0131ng off: A"]:
            s = self.svc("A, 2026-03-01, 999")
            _, res = s.reconcile_payment(f"p, 1, {memo}")
            self.assertEqual(res["tier_used"], "id", repr(memo))
            self.assertEqual(res["settled_invoice_id"], "A")

    def test_tier1_id_case_sensitive(self):
        # The marker is case-insensitive; the extracted ID is not.
        s = self.svc("INV-A, 2026-03-01, 100")
        _, res = s.reconcile_payment("p, 100, paying for: inv-a")
        self.assertEqual(res["tier_used"], "exact")  # fell through to Tier 2

    def test_tier1_id_with_spaces(self):
        s = self.svc("INV A B, 2026-03-01, 100")
        _, res = s.reconcile_payment("p, 1, paying for: INV A B")
        self.assertEqual(res["settled_invoice_id"], "INV A B")

    def test_tier1_first_unpaid_marker_wins(self):
        s = self.svc("A, 2026-03-01, 100", "B, 2026-03-02, 100")
        s.reconcile_payment("x, 1, paying for: A")  # A now PAID
        _, res = s.reconcile_payment("p, 1, paying for: A, paying for: B")
        self.assertEqual(res["settled_invoice_id"], "B")

    def test_tier1_unknown_id_falls_through(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res = s.reconcile_payment("p, 100, paying for: NOPE")
        self.assertEqual(res["tier_used"], "exact")

    def test_tier1_empty_id_falls_through(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res = s.reconcile_payment("p, 100, paying for:")
        self.assertEqual(res["tier_used"], "exact")

    # ---- tie-breaking ---------------------------------------------------

    def test_tiebreak_date_then_diff_then_id(self):
        # Same due date: smallest difference wins.
        s = self.svc(
            "B, 2026-03-01, 110", "A, 2026-03-01, 102", "C, 2026-03-01, 98"
        )
        _, res = s.reconcile_payment("p, 100", forgiveness=15)
        # A and C both differ by 2; A wins on lexicographically smallest ID.
        self.assertEqual(res["settled_invoice_id"], "A")

    def test_tiebreak_date_beats_diff(self):
        # Earliest date wins even when its amount difference is larger.
        s = self.svc("LATE, 2026-06-01, 101", "EARLY, 2026-01-01, 115")
        _, res = s.reconcile_payment("p, 100", forgiveness=20)
        self.assertEqual(res["settled_invoice_id"], "EARLY")

    def test_tiebreak_exact_same_date_smallest_id(self):
        s = self.svc("B, 2026-03-01, 100", "A, 2026-03-01, 100")
        _, res = s.reconcile_payment("p, 100")
        self.assertEqual(res["settled_invoice_id"], "A")

    def test_fuzzy_inclusive_boundary(self):
        s = self.svc("A, 2026-03-01, 105")
        _, res = s.reconcile_payment("p, 100", forgiveness=5)
        self.assertEqual(res["status"], "MATCHED")
        self.assertEqual(res["tier_used"], "fuzzy")

    def test_fuzzy_disabled_at_zero_forgiveness(self):
        s = self.svc("A, 2026-03-01, 101")
        _, res = s.reconcile_payment("p, 100", forgiveness=0)
        self.assertEqual(res["status"], "UNMATCHED")

    def test_paid_invoice_not_rematched(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("p1, 100")
        _, res = s.reconcile_payment("p2, 100")
        self.assertEqual(res["status"], "UNMATCHED")

    def test_messages(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res = s.reconcile_payment("pay_9, 100")
        self.assertEqual(
            res["message"], "Payment pay_9 paid 100 for invoice A due on 2026-03-01"
        )
        _, res2 = s.reconcile_payment("pay_10, 5")
        self.assertEqual(
            res2["message"], "Payment pay_10 could not be matched to any invoice"
        )

    # ---- idempotency ----------------------------------------------------

    def test_replay_returns_cached_payload(self):
        s = self.svc("A, 2026-03-01, 100", "B, 2026-03-02, 100")
        status1, res1 = s.reconcile_payment("p, 100", key="k1")
        status2, res2 = s.reconcile_payment("p, 100", key="k1")
        self.assertEqual((status1, status2), (201, 200))
        self.assertEqual(res1, res2)
        # Only one invoice settled despite two calls.
        paid = [i for i in s.list_invoices()[1] if i["status"] == "PAID"]
        self.assertEqual(len(paid), 1)

    def test_replay_after_new_invoices(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res1 = s.reconcile_payment("p, 100", key="k1")
        s.register_invoices(["B, 2026-03-02, 100"])
        status2, res2 = s.reconcile_payment("p, 100", key="k1")
        self.assertEqual(status2, 200)
        self.assertEqual(res1, res2)

    def test_replay_unmatched_cached(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res1 = s.reconcile_payment("p, 999", key="k1")
        s.register_invoices(["B, 2026-03-02, 999"])  # would match now
        status2, res2 = s.reconcile_payment("p, 999", key="k1")
        self.assertEqual(status2, 200)
        self.assertEqual(res2["status"], "UNMATCHED")  # replay, no re-match

    def test_conflict_different_payment(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("p, 100", key="k1")
        self.error(
            409, "idempotency_conflict", s.reconcile_payment, "p, 101", key="k1"
        )

    def test_conflict_different_forgiveness(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("p, 99", forgiveness=1, key="k1")
        self.error(
            409,
            "idempotency_conflict",
            s.reconcile_payment,
            "p, 99",
            forgiveness=2,
            key="k1",
        )

    def test_replay_ignores_outer_whitespace(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("p, 100", key="k1")
        status, res = s.reconcile_payment("  p, 100  ", key="k1")
        self.assertEqual(status, 200)
        self.assertEqual(res["status"], "MATCHED")

    def test_validation_before_key_check(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("p, 100", key="k1")
        # Invalid request with a known key is a 400, not a 409.
        self.error(400, "invalid_input", s.reconcile_payment, "bad", key="k1")

    def test_no_key_always_fresh(self):
        s = self.svc("A, 2026-03-01, 100", "B, 2026-03-02, 100")
        _, r1 = s.reconcile_payment("p, 100")  # settles A
        _, r2 = s.reconcile_payment("p, 100")  # same payment ID, fresh eval
        self.assertEqual(r1["settled_invoice_id"], "A")
        self.assertEqual(r2["settled_invoice_id"], "B")

    def test_key_scoped_per_instance(self):
        a, b = self.svc("A, 2026-03-01, 100"), self.svc("A, 2026-03-01, 100")
        a.reconcile_payment("p, 100", key="k1")
        status, _ = b.reconcile_payment("p, 100", key="k1")
        self.assertEqual(status, 201)  # no conflict across instances

    # ---- listing --------------------------------------------------------

    def test_list_order_and_shape(self):
        s = self.svc(
            "B, 2026-03-02, 200", "A, 2026-03-01, 100", "C, 2026-03-01, 300"
        )
        _, rows = s.list_invoices()
        self.assertEqual([r["invoice_id"] for r in rows], ["A", "C", "B"])
        for row in rows:
            self.assertEqual(
                set(row),
                {"invoice_id", "due_date", "amount_cents", "status",
                 "settled_by_payment_id"},
            )

    def test_list_detached(self):
        s = self.svc("A, 2026-03-01, 100")
        _, rows = s.list_invoices()
        rows[0]["status"] = "PAID"
        rows.append({"invoice_id": "FAKE"})
        _, rows2 = s.list_invoices()
        self.assertEqual(rows2[0]["status"], "UNPAID")
        self.assertEqual(len(rows2), 1)

    def test_returned_payload_detached_from_cache(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res1 = s.reconcile_payment("p, 100", key="k1")
        res1["settled_invoice_id"] = "TAMPERED"
        _, res2 = s.reconcile_payment("p, 100", key="k1")
        self.assertEqual(res2["settled_invoice_id"], "A")

    # ---- batches --------------------------------------------------------

    def test_batch_spec_example(self):
        s = self.svc("INV A, 2026-03-01, 100", "INV B, 2026-03-02, 100")
        status, res = s.reconcile_batch([
            {"payment": "p1, 1, paying for:INV A", "key": "retry-1"},
            {"payment": "p1, 1, paying for:INV A", "key": "retry-1"},
            {"payment": "p2, 100"},
        ])
        self.assertEqual(status, 200)
        self.assertEqual([r["status"] for r in res["results"]], [201, 200, 201])
        self.assertEqual(
            [r["body"]["settled_invoice_id"] for r in res["results"]],
            ["INV A", "INV A", "INV B"],
        )

    def test_batch_rows_see_earlier_settlements(self):
        s = self.svc("A, 2026-03-01, 100", "B, 2026-03-02, 100")
        _, res = s.reconcile_batch([{"payment": "p1, 100"}, {"payment": "p2, 100"}])
        self.assertEqual(
            [r["body"]["settled_invoice_id"] for r in res["results"]], ["A", "B"]
        )

    def test_batch_unmatched_is_success(self):
        s = self.svc("A, 2026-03-01, 100")
        status, res = s.reconcile_batch([{"payment": "p, 999"}, {"payment": "q, 100"}])
        self.assertEqual(status, 200)
        self.assertEqual(res["results"][0]["body"]["status"], "UNMATCHED")
        self.assertEqual(res["results"][1]["body"]["status"], "MATCHED")

    def test_batch_rollback_on_conflict(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("old, 100", key="k1")  # settles A, caches k1
        s.register_invoices(["B, 2026-03-02, 100"])
        self.error(
            409,
            "idempotency_conflict",
            s.reconcile_batch,
            [
                {"payment": "p, 100"},  # would settle B
                {"payment": "other, 100", "key": "k1"},  # conflicts
            ],
        )
        self.assertEqual(s.list_invoices()[1][1]["status"], "UNPAID")  # B rolled back

    def test_batch_rollback_keeps_prior_state(self):
        s = self.svc("A, 2026-03-01, 100")
        s.reconcile_payment("p, 100", key="keep")  # A PAID, key cached
        self.error(
            400,
            "invalid_input",
            s.reconcile_batch,
            [{"payment": "q, 100", "key": "new"}, {"payment": "bad"}],
        )
        # Prior settlement and key survive; the batch's key does not.
        self.assertEqual(s.list_invoices()[1][0]["status"], "PAID")
        status, _ = s.reconcile_payment("p, 100", key="keep")
        self.assertEqual(status, 200)  # replay: prior key intact
        # If "new" had survived, replaying it would return the cached
        # UNMATCHED result; a fresh attempt matches the new invoice instead.
        s.register_invoices(["B, 2026-03-02, 100"])
        status, res = s.reconcile_payment("q, 100", key="new")
        self.assertEqual(status, 201)
        self.assertEqual(res["settled_invoice_id"], "B")

    def test_batch_shape_errors(self):
        s = self.svc("A, 2026-03-01, 100")
        self.error(400, "invalid_input", s.reconcile_batch, [])
        self.error(400, "invalid_input", s.reconcile_batch, "nope")
        self.error(400, "invalid_input", s.reconcile_batch, ["p, 100"])
        self.error(400, "invalid_input", s.reconcile_batch, [{"forgiveness": 0}])
        self.error(
            400,
            "invalid_input",
            s.reconcile_batch,
            [{"payment": "p, 100", "extra": 1}],
        )
        self.error(
            400,
            "invalid_input",
            s.reconcile_batch,
            [{"payment": "p, 100", "forgiveness": True}],
        )
        self.assertEqual(s.list_invoices()[1][0]["status"], "UNPAID")

    def test_batch_does_not_mutate_requests(self):
        s = self.svc("A, 2026-03-01, 100")
        rows = [{"payment": "p, 100", "key": "k1"}]
        before = [dict(r) for r in rows]
        s.reconcile_batch(rows)
        self.assertEqual(rows, before)

    def test_batch_results_detached_from_cache(self):
        s = self.svc("A, 2026-03-01, 100")
        _, res = s.reconcile_batch([{"payment": "p, 100", "key": "k1"}])
        res["results"][0]["body"]["settled_invoice_id"] = "TAMPERED"
        _, replay = s.reconcile_payment("p, 100", key="k1")
        self.assertEqual(replay["settled_invoice_id"], "A")

    # ---- concurrency ----------------------------------------------------

    def test_concurrent_payments_settle_once(self):
        s = self.svc("A, 2026-03-01, 100")
        results = []
        barrier = threading.Barrier(16)

        def pay(i):
            barrier.wait()
            results.append(s.reconcile_payment(f"p{i}, 100"))

        threads = [threading.Thread(target=pay, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        matched = [r for _, r in results if r["status"] == "MATCHED"]
        self.assertEqual(len(matched), 1)
        self.assertEqual(len(results), 16)

    def test_concurrent_same_key_one_settlement(self):
        s = self.svc("A, 2026-03-01, 100")
        results = []
        barrier = threading.Barrier(16)

        def pay():
            barrier.wait()
            results.append(s.reconcile_payment("p, 100", key="k1"))

        threads = [threading.Thread(target=pay) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        statuses = sorted(st for st, _ in results)
        self.assertEqual(statuses, [200] * 15 + [201])
        payloads = {tuple(sorted(r.items())) for _, r in results}
        self.assertEqual(len(payloads), 1)  # identical payloads
        paid = [i for i in s.list_invoices()[1] if i["status"] == "PAID"]
        self.assertEqual(len(paid), 1)

    def test_concurrent_batches_serialisable(self):
        s = self.svc("A, 2026-03-01, 100", "B, 2026-03-02, 100")
        results = []

        def batch(n):
            results.append(
                s.reconcile_batch([{"payment": f"p{n}, 100"}])
            )

        threads = [threading.Thread(target=batch, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        settled = [
            r["body"]["settled_invoice_id"]
            for _, res in results
            for r in res["results"]
            if r["body"]["status"] == "MATCHED"
        ]
        self.assertEqual(sorted(settled), ["A", "B"])  # each settled exactly once


if __name__ == "__main__":
    unittest.main()
