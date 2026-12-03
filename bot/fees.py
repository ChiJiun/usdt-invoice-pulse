from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from bot.models import decimal_text


def fee_amount(value: Any) -> Decimal | None:
    """Missing/malformed fees are unknown, never an inferred zero."""
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


def fee_fields(
    rows: list[dict[str, Any]], *, currency_key: str, source: str,
    complete: bool = True,
) -> dict[str, Any]:
    totals: dict[str, Decimal] = {}
    complete = complete and bool(rows)
    for row in rows:
        amount = fee_amount(row.get("fee"))
        currency = str(row.get(currency_key) or "").strip().lower()
        if amount is None or not currency:
            complete = False
            continue
        totals[currency] = totals.get(currency, Decimal("0")) + amount
    fees = [{"amount": decimal_text(amount), "currency": currency}
            for currency, amount in sorted(totals.items())]
    # Retain the legacy scalar only when it represents a complete single currency.
    currency = next(iter(totals)) if complete and len(totals) == 1 else None
    return {
        "actual_fee": totals[currency] if currency else None,
        "fee_currency": currency,
        "actual_fees": fees,
        "fee_complete": complete,
        "fee_source": source,
    }


def _reference_fee_twd(event: dict[str, Any]) -> Decimal | None:
    if event.get("exchange") == "max" and event.get("execution_type") == "convert":
        reported = fee_amount(event.get("actual_fee_twd"))
        if reported is not None and reported >= 0:
            return reported

    rows = event.get("actual_fees")
    if rows is None or rows == []:
        # Older events carried only the single-currency total.
        if event.get("fee_complete", True) is not True:
            return None
        rows = [{"amount": event.get("actual_fee"), "currency": event.get("fee_currency")}]
    elif event.get("fee_complete") is not True or not isinstance(rows, list):
        return None

    total = Decimal("0")
    for row in rows:
        if not isinstance(row, dict):
            return None
        amount = fee_amount(row.get("amount"))
        currency = str(row.get("currency") or "").lower()
        if amount is None or amount < 0:
            return None
        if currency == "usdt":
            price = fee_amount(event.get("avg_price_twd"))
            if price is None or price <= 0:
                return None
            amount *= price
        elif currency != "twd":
            return None
        total += amount
    return total


def invoice_fee_note(event: dict[str, Any]) -> str | None:
    """Compare one recorded fill with the invoice rounding threshold."""
    exchange = event.get("exchange")
    if (exchange not in ("bitopro", "max") or event.get("mode") != "live"
            or event.get("status") not in ("filled", "partial")):
        return None
    amount = _reference_fee_twd(event)
    if amount is None:
        rows = event.get("actual_fees")
        if isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("currency") in ("bito", "max") for row in rows
        ):
            return "本筆含平台幣手續費，折抵後金額與結算匯率待核對。"
        return "本筆實收手續費的新臺幣等值待核對，請以交易所每日結算為準。"
    if amount >= Decimal("0.50"):
        return "本筆參考折算已達 NT$0.50，仍以每日結算為準。"
    if exchange == "bitopro":
        return "本筆參考折算低於 NT$0.50；若當日合計仍低於門檻，發票可能為 0 元。"
    return "本筆參考折算低於 NT$0.50；若當日合計仍低於門檻，MAX 可能不開立發票。"
