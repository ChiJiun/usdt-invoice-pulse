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


def _invoice_fee_basis(event: dict[str, Any]) -> tuple[Decimal | None, str | None]:
    if event.get("exchange") == "max" and event.get("execution_type") == "convert":
        reported = fee_amount(event.get("actual_fee_twd"))
        if reported is not None and reported >= 0:
            return reported, None

    rows = event.get("actual_fees")
    if rows is None or rows == []:
        complete = event.get("fee_complete", True) is True
        rows = [{"amount": event.get("actual_fee"), "currency": event.get("fee_currency")}]
    elif isinstance(rows, list):
        complete = event.get("fee_complete") is True
    else:
        return None, "pending"

    total = Decimal("0")
    price = fee_amount(event.get("avg_price_twd"))
    for row in rows:
        if not isinstance(row, dict):
            complete = False
            continue
        amount = fee_amount(row.get("amount"))
        currency = str(row.get("currency") or "").strip().lower()
        if currency in ("bito", "max"):
            return None, "pending_platform_token"
        if amount is None or amount < 0:
            complete = False
        elif currency == "twd":
            total += amount
        elif currency == "usdt" and price is not None and price > 0:
            total += amount * price
        else:
            complete = False
    return (total, None) if complete else (None, "pending")


def invoice_fee_fields(event: dict[str, Any]) -> dict[str, str | None]:
    """Compare the recorded fee with the threshold before display rounding."""
    amount = None
    status = None
    if (event.get("exchange") in ("bitopro", "max") and event.get("mode") == "live"
            and event.get("status") in ("filled", "partial")):
        amount, status = _invoice_fee_basis(event)
        if amount is not None:
            status = "reached" if amount >= Decimal("0.50") else "below"
    return {"invoice_fee_status": status, "invoice_fee_reference_twd": decimal_text(amount)}
