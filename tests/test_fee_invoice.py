import unittest

from bot.fees import invoice_fee_fields


class InvoiceFeeTests(unittest.TestCase):
    def check_fee(self, expected_status, reference_twd, **values):
        event = {"exchange": "bitopro", "mode": "live", "status": "filled", **values}
        self.assertEqual(invoice_fee_fields(event), {
            "invoice_fee_status": expected_status, "invoice_fee_reference_twd": reference_twd,
        })

    def test_invoice_rounding_threshold_uses_recorded_fee(self):
        for amount in ("0", "0.49999999"):
            with self.subTest(amount=amount):
                self.check_fee("below", amount, actual_fee=amount, fee_currency="TWD",
                               estimated_fee_twd="0.51")
        self.check_fee("reached", "0.5", actual_fee="0.5000", fee_currency="TWD")

    def test_usdt_reference_tracks_price_on_both_sides_of_threshold(self):
        for price, status, amount in (("33.077", "reached", "0.5027836308"),
                                      ("32.88", "below", "0.499789152")):
            with self.subTest(price=price):
                self.check_fee(status, amount, actual_fee="0.0152004", fee_currency="USDT",
                               avg_price_twd=price)

    def test_max_small_partial_fill_can_result_in_no_invoice(self):
        self.check_fee("below", "0.32",
            exchange="max", status="partial", fee_complete=True,
            actual_fees=[{"amount": "0.01", "currency": "usdt"}], avg_price_twd="32",
        )

    def test_sum_known_currencies_using_fill_price(self):
        self.check_fee("reached", "0.5",
            fee_complete=True, avg_price_twd="32.25", actual_fees=[
                {"amount": "0.1775", "currency": "twd"},
                {"amount": "0.01", "currency": "usdt"},
            ],
        )

    def test_unknown_total_stays_pending_even_if_estimate_or_known_portion_meets_target(self):
        for fields in (
            {"actual_fees": [{"amount": "1", "currency": "twd"}], "fee_complete": False},
            {"actual_fee": "0.03", "fee_currency": "usdt", "avg_price_twd": "0"},
            {"actual_fee": "0.03", "fee_currency": "usdt"},
            {"actual_fee": "1", "fee_currency": "twd", "fee_complete": False},
            {"actual_fee": "NaN", "fee_currency": "twd"},
            {"actual_fee": "-0.1", "fee_currency": "twd"},
            {},
        ):
            with self.subTest(fields=fields):
                self.check_fee("pending", None, estimated_fee_twd="1", **fields)

    def test_platform_tokens_in_new_and_legacy_fee_records(self):
        for currency in ("BITO", " Max "):
            for fields in (
                {"actual_fee": "0.1", "fee_currency": currency},
                {"actual_fees": [{"amount": "0.51", "currency": "TWD"},
                                 {"amount": "0.1", "currency": currency}], "fee_complete": True},
            ):
                with self.subTest(currency=currency, fields=fields):
                    self.check_fee("pending_platform_token", None, **fields)

    def test_exchange_reported_max_convert_twd_value_takes_precedence(self):
        self.check_fee("below", "0",
            exchange="max", execution_type="convert", actual_fee_twd="0",
            actual_fee="2", fee_currency="twd",
        )

    def test_limited_to_live_fills_on_supported_exchanges(self):
        for fields in ({"mode": "dry_run"}, {"status": "skipped"}, {"exchange": "other"}):
            with self.subTest(fields=fields):
                self.check_fee(None, None, **fields)
