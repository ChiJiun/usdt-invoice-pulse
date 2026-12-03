from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import zlib
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Any

from bot.models import decimal_text
from bot.fees import fee_amount, fee_fields
from bot.trading import choose_trade_side, fee_target_quantity, quantity_step

from .base import ExchangeAdapter, positive_decimal


class BitoProAdapter(ExchangeAdapter):
    id = "bitopro"
    name = "BitoPro"
    short_name = "BP"
    accent = "#2f6bff"
    minimum_usdt = Decimal("1")
    minimum_twd: Decimal | None = None
    fee_target_setting = "bitopro_fee_twd_target"
    fee_rate_setting = "bitopro_taker_fee_rate"
    base_url = "https://api.bitopro.com/v3"
    pair = "usdt_twd"
    price_precision = 3

    @staticmethod
    def sign_payload(payload: str, secret: str) -> str:
        return hmac.new(secret.encode(), payload.encode(), hashlib.sha384).hexdigest()

    def _post_headers(self, body: dict[str, Any]) -> dict[str, str]:
        payload = base64.b64encode(
            json.dumps(body, separators=(",", ":")).encode()
        ).decode()
        return {
            "X-BITOPRO-APIKEY": self.settings.bitopro_api_key,
            "X-BITOPRO-PAYLOAD": payload,
            "X-BITOPRO-SIGNATURE": self.sign_payload(
                payload, self.settings.bitopro_api_secret
            ),
        }

    def _read_headers(self) -> dict[str, str]:
        auth = {
            "identity": self.settings.bitopro_email,
            "nonce": int(time.time() * 1000),
        }
        payload = base64.b64encode(
            json.dumps(auth, separators=(",", ":")).encode()
        ).decode()
        return {
            "X-BITOPRO-APIKEY": self.settings.bitopro_api_key,
            "X-BITOPRO-PAYLOAD": payload,
            "X-BITOPRO-SIGNATURE": self.sign_payload(
                payload, self.settings.bitopro_api_secret
            ),
        }

    def _market_snapshot(self) -> tuple[Decimal, Decimal, Decimal, int, bool]:
        order_book = self.http.request_json(
            "GET", f"{self.base_url}/order-book/{self.pair}", params={"limit": 1}
        )
        bid = Decimal(order_book["bids"][0]["price"])
        ask = Decimal(order_book["asks"][0]["price"])
        pairs = self.http.request_json(
            "GET", f"{self.base_url}/provisioning/trading-pairs"
        )
        pair_info = next(row for row in pairs["data"] if row["pair"] == self.pair)
        self.price_precision = int(pair_info.get("quotePrecision", 3))
        minimum = Decimal(pair_info["minLimitBaseAmount"])
        amount_precision = int(pair_info["amountPrecision"])
        maintain = bool(pair_info.get("maintain", False))
        return bid, ask, minimum, amount_precision, maintain

    def _validate_credentials(self) -> None:
        missing = [
            name
            for name, value in (
                ("BITOPRO_EMAIL", self.settings.bitopro_email),
                ("BITOPRO_API_KEY", self.settings.bitopro_api_key),
                ("BITOPRO_API_SECRET", self.settings.bitopro_api_secret),
            )
            if not value
        ]
        if missing:
            raise ValueError(f"BitoPro 缺少 GitHub Secrets：{', '.join(missing)}")

    def _account_balances(self) -> list[dict[str, Any]]:
        response = self.http.request_json(
            "GET",
            f"{self.base_url}/accounts/balance",
            headers=self._read_headers(),
        )
        if not isinstance(response, dict) or not isinstance(response.get("data"), list):
            raise RuntimeError("BitoPro 帳戶驗證回應格式不符預期")
        return response["data"]

    @staticmethod
    def _available_balance(balances: list[dict[str, Any]], currency: str) -> Decimal:
        return next(
            (
                Decimal(str(balance.get("available", "0")))
                for balance in balances
                if str(balance.get("currency", "")).lower() == currency
            ),
            Decimal("0"),
        )

    def verify_credentials(self) -> None:
        """驗證簽章、帳戶與成交紀錄讀取權限，不送出訂單。"""
        self._validate_credentials()
        self._account_balances()
        self._find_today_trade(self.now())

    @staticmethod
    def _trade_rows(response: Any) -> list[dict[str, Any]]:
        if not isinstance(response, dict) or "data" not in response:
            raise RuntimeError("BitoPro 成交紀錄回應缺少 data 欄位")

        payload = response["data"]
        # The official schema documents an array, but an account with no trade
        # history can return null or an empty object. Both mean there is no
        # existing fill; any non-empty unknown shape remains a hard failure so
        # the duplicate-order safeguard never guesses.
        if payload is None or payload == {}:
            return []
        if not isinstance(payload, list) or not all(
            isinstance(trade, dict) for trade in payload
        ):
            raise RuntimeError(
                "BitoPro 成交紀錄回應格式不符預期"
                f"（data 類型：{type(payload).__name__}）"
            )
        return payload

    def _find_today_trade(self, current) -> dict[str, Any] | None:
        """Return the latest real USDT/TWD fill for the Taipei calendar day."""
        start_of_day = current.replace(hour=0, minute=0, second=0, microsecond=0)
        response = self.http.request_json(
            "GET",
            f"{self.base_url}/orders/trades/{self.pair}",
            params={
                "startTimestamp": int(start_of_day.timestamp() * 1000),
                "endTimestamp": int(current.timestamp() * 1000),
                "limit": 1000,
            },
            headers=self._read_headers(),
        )
        trades = self._trade_rows(response)
        valid = [
            trade
            for trade in trades
            if Decimal(str(trade.get("baseAmount", "0"))) > 0
            and int(trade.get("createdTimestamp", trade.get("timestamp", 0)))
            >= int(start_of_day.timestamp() * 1000)
        ]
        return max(
            valid,
            key=lambda trade: int(
                trade.get("createdTimestamp", trade.get("timestamp", 0))
            ),
            default=None,
        )

    def _existing_trade_result(self, trade: dict[str, Any]):
        action = str(trade.get("action", "")).lower()
        side = action if action in {"buy", "sell"} else "none"
        filled = Decimal(str(trade.get("baseAmount", "0")))
        quote = positive_decimal(trade.get("quoteAmount"))
        price = positive_decimal(trade.get("price"))
        if price is None and quote is not None and filled > 0:
            price = quote / filled
        fees = self._fee_fields(trade, source="trade", complete=False)
        # A history row is a fill, not necessarily the whole order. Prefer the
        # official order totals when recovering after an interrupted Action.
        if trade.get("orderId"):
            try:
                detail = self.http.request_json(
                    "GET", f"{self.base_url}/orders/{self.pair}/{trade['orderId']}",
                    headers=self._read_headers(),
                )
                order_filled = Decimal(str(detail.get("executedAmount", "0")))
                if order_filled >= filled:
                    fallback_price = price if order_filled == filled else None
                    price = positive_decimal(detail.get("avgExecutionPrice")) or fallback_price
                    filled = order_filled
                    fees = self._fee_fields(
                        detail, complete=Decimal(str(detail.get("remainingAmount", "1"))) <= 0
                        or int(detail.get("status", -1)) in {2, 3, 4, 6},
                    )
            except Exception:
                pass  # Preserve the known fill; fee lookup must never re-order.
        return self.base_result(
            status="filled",
            side=side,
            execution_type="spot",
            requested_usdt=filled,
            filled_usdt=filled,
            avg_price_twd=price or None,
            invoice_status="pending_confirmation",
            **fees,
            message="官方 API 偵測到今日已有 USDT/TWD 成交，已沿用紀錄並停止新增訂單",
            live=True,
        )

    @staticmethod
    def _fee_fields(
        detail: dict[str, Any], *, source: str = "order", complete: bool = True,
    ) -> dict[str, Any]:
        rows = [{"fee": detail.get("fee"), "feeSymbol": detail.get("feeSymbol")}]
        bito_fee = fee_amount(detail.get("bitoFee"))
        if bito_fee is not None and bito_fee > 0:
            # bitoFee is the BITO payment. Do not count it twice if feeSymbol
            # already names BITO, or retain a zero placeholder in another coin.
            if (str(detail.get("feeSymbol", "")).lower() == "bito"
                    or fee_amount(detail.get("fee")) == 0):
                rows = []
            rows.append({"fee": bito_fee, "feeSymbol": "bito"})
        elif "bitoFee" in detail and bito_fee is None:
            complete = False
        return fee_fields(rows, currency_key="feeSymbol", source=source, complete=complete)

    def run(self, *, live: bool):
        bid, ask, minimum, amount_precision, maintain = self._market_snapshot()
        self.minimum_usdt = minimum
        price_step = quantity_step(self.price_precision)
        buy_price = (ask * (Decimal("1") + self.settings.price_slippage)).quantize(
            price_step, rounding=ROUND_UP
        )
        sell_price = (bid * (Decimal("1") - self.settings.price_slippage)).quantize(
            price_step, rounding=ROUND_DOWN
        )
        # A sell can fill as low as its limit. Sizing at bid alone could yield
        # less than NT$0.5 in fees. BUY also uses this conservative price floor.
        target = fee_target_quantity(
            fee_twd=self.fee_target_twd,
            fee_rate=self.fee_rate,
            minimum_base=minimum,
            minimum_quote=Decimal("0"),
            price_floor_twd=sell_price,
            step=quantity_step(amount_precision),
        )
        self.planned_usdt = target
        if maintain:
            return self.base_result(
                status="skipped",
                requested_usdt=target,
                message="USDT/TWD 交易對維護中，未送出訂單",
                live=live,
            )

        if not live:
            return self.base_result(
                status="simulated",
                side="buy",
                execution_type="spot",
                requested_usdt=target,
                filled_usdt=target,
                avg_price_twd=ask,
                estimated_fee_twd=target * ask * self.fee_rate,
                invoice_status="not_applicable",
                message=(
                    f"依 NT$ {self.fee_target_twd.normalize():f} 手續費目標換算交易量；"
                    "正式模式 TWD 足夠就買，否則 USDT 足夠就賣；不保證開票"
                ),
                live=False,
            )

        self._validate_credentials()
        current = self.now()
        existing_trade = self._find_today_trade(current)
        if existing_trade:
            return self._existing_trade_result(existing_trade)

        client_id = zlib.crc32(f"bitopro-{current.date()}".encode()) & 0x7FFFFFFF
        client_id = client_id or 1

        # The repository state prevents ordinary reruns. This exchange-side lookup
        # also covers the harder case where the order was accepted but the Action
        # stopped before it could commit the updated state file.
        start_of_day = current.replace(hour=0, minute=0, second=0, microsecond=0)
        existing = self.http.request_json(
            "GET",
            f"{self.base_url}/orders/all/{self.pair}",
            params={
                "startTimestamp": int(start_of_day.timestamp() * 1000),
                "endTimestamp": int(current.timestamp() * 1000),
                "statusKind": "ALL",
                "clientId": client_id,
                "limit": 10,
            },
            headers=self._read_headers(),
        ).get("data", [])
        if existing:
            detail = existing[0]
            detail_side = str(detail.get("action", "")).lower()
            side = detail_side if detail_side in {"buy", "sell"} else "none"
            order_id = str(detail.get("id", ""))
            executed = Decimal(detail.get("executedAmount", "0"))
            remaining = Decimal(detail.get("remainingAmount", str(target)))
            if order_id and remaining > 0:
                self.http.request_json(
                    "DELETE",
                    f"{self.base_url}/orders/{self.pair}/{order_id}",
                    params={"isAllStrategyCanceled": "true"},
                    headers=self._read_headers(),
                )
                try:
                    final_detail = self.http.request_json(
                        "GET", f"{self.base_url}/orders/{self.pair}/{order_id}",
                        headers=self._read_headers(),
                    )
                    final_executed = Decimal(str(final_detail["executedAmount"]))
                    if final_executed.is_finite() and final_executed >= executed:
                        detail, executed = final_detail, final_executed
                except Exception:
                    pass
            avg_price = positive_decimal(detail.get("avgExecutionPrice"))
            status = "filled" if executed >= target else "partial" if executed > 0 else "failed"
            return self.base_result(
                status=status,
                side=side,
                execution_type="spot",
                requested_usdt=target,
                filled_usdt=executed,
                avg_price_twd=avg_price if executed else None,
                invoice_status=(
                    "pending_confirmation"
                    if executed
                    else "not_applicable"
                ),
                **self._fee_fields(
                    detail, complete=remaining <= 0 or int(detail.get("status", -1)) in {2, 3, 4, 6},
                ),
                message="偵測到今日既有自動訂單，已沿用結果並阻止重複交易",
                live=True,
            )

        balances = self._account_balances()
        available_twd = self._available_balance(balances, "twd")
        available_usdt = self._available_balance(balances, "usdt")
        side = choose_trade_side(
            available_twd=available_twd,
            available_usdt=available_usdt,
            target_usdt=target,
            buy_price_twd=buy_price,
            buy_buffer_rate=self.settings.bitopro_taker_fee_rate,
        )
        if side == "none":
            return self.base_result(
                status="skipped",
                requested_usdt=target,
                message=(
                    f"可用 TWD 不足以買入 {target.normalize():f} USDT，"
                    "USDT 也不足以賣出完整計畫量；本日略過，不降額交易"
                ),
                live=True,
            )

        price = buy_price if side == "buy" else sell_price

        timestamp = int(time.time() * 1000)
        body = {
            "action": side.upper(),
            "amount": str(target),
            "price": str(price),
            "timestamp": timestamp,
            "type": "LIMIT",
            "timeInForce": "GTC",
            "clientId": client_id,
        }
        created = self.http.request_json(
            "POST",
            f"{self.base_url}/orders/{self.pair}",
            body=body,
            headers=self._post_headers(body),
        )
        order_id = str(created.get("orderId", ""))
        if not order_id:
            raise RuntimeError("BitoPro 未回傳訂單編號")

        detail: dict[str, Any] = {}
        for _ in range(6):
            time.sleep(2)
            detail = self.http.request_json(
                "GET",
                f"{self.base_url}/orders/{self.pair}/{order_id}",
                headers=self._read_headers(),
            )
            if Decimal(detail.get("remainingAmount", str(target))) <= 0:
                break

        executed = Decimal(detail.get("executedAmount", "0"))
        remaining = Decimal(detail.get("remainingAmount", str(target)))
        fee_final = True
        if remaining > 0:
            self.http.request_json(
                "DELETE",
                f"{self.base_url}/orders/{self.pair}/{order_id}",
                params={"isAllStrategyCanceled": "true"},
                headers=self._read_headers(),
            )
            fee_final = False
            try:
                final_detail = self.http.request_json(
                    "GET", f"{self.base_url}/orders/{self.pair}/{order_id}",
                    headers=self._read_headers(),
                )
                final_executed = Decimal(str(final_detail["executedAmount"]))
                final_status = int(final_detail.get("status", -1))
                if final_executed.is_finite() and final_executed >= executed:
                    detail, executed = final_detail, final_executed
                    fee_final = final_status in {2, 3, 4, 6}
            except Exception:
                pass  # Keep the confirmed fill even if final fee lookup fails.

        avg_price = positive_decimal(detail.get("avgExecutionPrice"))
        estimated_fee = executed * (avg_price or ask) * self.fee_rate
        if executed >= target:
            status = "filled"
            message = "訂單已全數成交；等待電子發票開立通知"
        elif executed > 0:
            status = "partial"
            message = "訂單僅部分成交，未成交餘額已送出取消"
        else:
            status = "failed"
            message = "訂單未成交，已送出取消"
        if executed > 0 and estimated_fee < self.fee_target_twd:
            message += "；預估費用未達目標，不自動補單"

        return self.base_result(
            status=status,
            side=side,
            execution_type="spot",
            requested_usdt=target,
            filled_usdt=executed,
            avg_price_twd=avg_price if executed else None,
            estimated_fee_twd=estimated_fee if executed else None,
            **self._fee_fields(detail, complete=fee_final),
            invoice_status=(
                "pending_confirmation"
                if executed
                else "not_applicable"
            ),
            message=f"{'買入' if side == 'buy' else '賣出'}：{message}",
            live=True,
        )

    def public_status(self, today_status: str = "waiting") -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "short_name": self.short_name,
            "accent": self.accent,
            "minimum_usdt": str(self.minimum_usdt),
            "minimum_twd": None,
            "planned_usdt": decimal_text(self.planned_usdt),
            "fee_target_twd": decimal_text(self.fee_target_twd),
            "fee_rate": decimal_text(self.fee_rate),
            "turnover_target_twd": decimal_text(self.turnover_target_twd),
            "trade_policy": "buy_then_sell",
            "convert_supported": False,
            "target_eligible": bool(self.planned_usdt and self.planned_usdt >= self.minimum_usdt),
            "today_status": today_status,
            "note": (
                f"只做 USDT/TWD；以 NT$ {self.fee_target_twd.normalize():f} 預估手續費為目標，"
                "TWD 足夠就買，否則 USDT 足夠就賣；每日最多一次，不保證 1 元發票。"
            ),
        }
