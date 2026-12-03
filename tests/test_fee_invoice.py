import unittest

from bot.fees import invoice_fee_note


class InvoiceFeeNoteTests(unittest.TestCase):
    def note(self, **values):
        event = {"exchange": "bitopro", "mode": "live", "status": "filled", **values}
        return invoice_fee_note(event)

    def test_invoice_rounding_threshold_uses_recorded_fee(self):
        for amount in ("0", "0.49999999"):
            with self.subTest(amount=amount):
                note = self.note(actual_fee=amount, fee_currency="TWD", estimated_fee_twd="0.51")
                self.assertIn("發票可能為 0 元", note)
        self.assertIn("已達 NT$0.50", self.note(actual_fee="0.5000", fee_currency="TWD"))

    def test_max_small_partial_fill_can_result_in_no_invoice(self):
        self.assertIn("可能不開立發票", self.note(
            exchange="max", status="partial", fee_complete=True,
            actual_fees=[{"amount": "0.01", "currency": "usdt"}], avg_price_twd="32",
        ))

    def test_sum_known_currencies_using_fill_price(self):
        self.assertIn("已達 NT$0.50", self.note(
            fee_complete=True, avg_price_twd="32.25", actual_fees=[
                {"amount": "0.1775", "currency": "twd"},
                {"amount": "0.01", "currency": "usdt"},
            ],
        ))

    def test_unknown_total_stays_pending_even_if_estimate_or_known_portion_meets_target(self):
        for fields in (
            {"actual_fees": [{"amount": "1", "currency": "twd"}], "fee_complete": False},
            {"fee_complete": True, "actual_fees": [
                {"amount": "0.02", "currency": "usdt"}, {"amount": "0.00001", "currency": "bito"},
            ], "avg_price_twd": "32"},
            {"actual_fee": "0.03", "fee_currency": "usdt", "avg_price_twd": "0"},
            {"actual_fee": "0.03", "fee_currency": "usdt"},
            {"actual_fee": "1", "fee_currency": "twd", "fee_complete": False},
            {"actual_fee": "NaN", "fee_currency": "twd"},
            {"actual_fee": "-0.1", "fee_currency": "twd"},
            {},
        ):
            with self.subTest(fields=fields):
                self.assertIn("待核對", self.note(estimated_fee_twd="1", **fields))

    def test_exchange_reported_max_convert_twd_value_takes_precedence(self):
        self.assertIn("可能不開立發票", self.note(
            exchange="max", execution_type="convert", actual_fee_twd="0",
            actual_fee="2", fee_currency="twd",
        ))

    def test_limited_to_live_fills_on_supported_exchanges(self):
        for fields in ({"mode": "dry_run"}, {"status": "skipped"}, {"exchange": "other"}):
            with self.subTest(fields=fields):
                self.assertIsNone(self.note(**fields))
