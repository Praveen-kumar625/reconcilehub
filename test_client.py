import unittest
from service import ReconciliationService
from models import ServiceError


class Cases(unittest.TestCase):
    """Visible behavior checks for ReconcileHub."""

    def error(self, expected_status, code, fn, *args, **kwargs):
        with self.assertRaises(ServiceError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(
            (ctx.exception.status, ctx.exception.code), (expected_status, code)
        )

    def test_register_invoices(self):
        """Atomically registers an initial batch of open invoices."""
        service = ReconciliationService()
        status, res = service.register_invoices(
            ["INV-1, 2026-03-01, 100", "INV-2, 2026-04-01, 200"]
        )
        self.assertEqual(status, 201)
        self.assertEqual(res, {"registered_count": 2})

    def test_tier1_id_match(self):
        """Resolves Tier 1 marker even when the payment amount differs."""
        service = ReconciliationService()
        service.register_invoices(["INV-7, 2026-03-01, 250", "INV-3, 2026-02-01, 100"])
        status, res = service.reconcile_payment("pay_1, 100, paying for: INV-7")
        self.assertEqual(status, 201)
        self.assertEqual(res["status"], "MATCHED")
        self.assertEqual(res["settled_invoice_id"], "INV-7")
        self.assertEqual(res["tier_used"], "id")

    def test_tier2_exact_amount(self):
        """Resolves Tier 2 exact match and breaks date ties by earliest date."""
        service = ReconciliationService()
        service.register_invoices(["INV-9, 2026-04-01, 100", "INV-4, 2026-01-15, 100"])
        status, res = service.reconcile_payment("pay_2, 100, March rent, thanks")
        self.assertEqual(status, 201)
        self.assertEqual(res["status"], "MATCHED")
        self.assertEqual(res["settled_invoice_id"], "INV-4")
        self.assertEqual(res["tier_used"], "exact")

    def test_tier3_fuzzy_match(self):
        """Resolves Tier 3 fuzzy match within inclusive forgiveness tolerance."""
        service = ReconciliationService()
        service.register_invoices(["INV-1, 2026-05-01, 100", "INV-2, 2026-06-01, 130"])
        status, res = service.reconcile_payment(
            "pay_3, 98, bank transfer", forgiveness=2
        )
        self.assertEqual(status, 201)
        self.assertEqual(res["status"], "MATCHED")
        self.assertEqual(res["settled_invoice_id"], "INV-1")
        self.assertEqual(res["tier_used"], "fuzzy")

    def test_unmatched_payment(self):
        """Returns 200 with UNMATCHED status when no invoice matches."""
        service = ReconciliationService()
        service.register_invoices(["INV-1, 2026-05-01, 100"])
        status, res = service.reconcile_payment("pay_4, 500, no match here")
        self.assertEqual(status, 200)
        self.assertEqual(res["status"], "UNMATCHED")
        self.assertIsNone(res["settled_invoice_id"])

    def test_transactional_batch(self):
        """A later invalid payment undoes the earlier settlement in the same batch."""
        service = ReconciliationService()
        service.register_invoices(["a, 2026-01-01, 10"])
        self.error(
            400,
            "invalid_input",
            service.reconcile_batch,
            [{"payment": "p, 10", "key": "k"}, {"payment": "bad"}],
        )
        self.assertEqual(service.list_invoices()[1][0]["status"], "UNPAID")
        self.assertEqual(service.reconcile_payment("q, 10", key="k")[0], 201)


if __name__ == "__main__":
    unittest.main()
