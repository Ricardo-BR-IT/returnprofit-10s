# handler.py
from __future__ import annotations
import json
import hashlib
import hmac
import re
import datetime
import decimal
from typing import Dict, Any, List, Tuple, Optional

# Optional live API sync
try:
    import httpx  # type: ignore
except Exception:
    httpx = None  # pragma: no cover


# ---------- Checksum helpers ----------
def mod11(number: str) -> int:
    """Return the Mod-11 check digit for a numeric string."""
    weights = list(range(2, 10))
    total = 0
    for digit, weight in zip(reversed(number), weights * ((len(number) // len(weights)) + 1)):
        total += int(digit) * weight
    remainder = total % 11
    return 0 if remainder in (0, 1) else 11 - remainder


def crc16_ccitt(data: bytes) -> int:
    """CRC-16-CCITT (0xFFFF) checksum."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


# ---------- HMAC verification ----------
def verify_hmac(payload: Dict[str, Any], secret: str, header_sig: str) -> bool:
    """Verify HMAC-SHA256 signature of JSON payload."""
    msg = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    digest = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, header_sig)


# ---------- Domain calculations ----------
def calculate_commission(order_value: float, kit_deduction: int) -> Tuple[float, float, float]:
    """Return (commission, freight_program_fee, fixed_fee)."""
    commission = order_value * 0.14
    freight_fee = order_value * 0.06
    fixed_fee = kit_deduction * 0.50  # example fixed fee per item
    return commission, freight_fee, fixed_fee


def ads_breakeven(order_value: float, ads_spend: float) -> float:
    """Return minimum ROAS to break even."""
    return ads_spend / order_value if order_value else float("inf")


def payout_reconciliation(order_value: float, commission: float, freight_fee: float, fixed_fee: float) -> float:
    """Return net payout to seller."""
    return order_value - commission - freight_fee - fixed_fee


def compute_sla_cohort(order_date: str, current_date: Optional[str] = None) -> int:
    """Return days since order."""
    fmt = "%Y-%m-%d"
    od = datetime.datetime.strptime(order_date, fmt).date()
    cd = datetime.datetime.strptime(current_date or datetime.datetime.utcnow().strftime(fmt), fmt).date()
    return (cd - od).days


# ---------- Action handlers ----------
def _calculate_return_profit(payload: Dict[str, Any]) -> Dict[str, Any]:
    rv = payload["return_rate_percent"] / 100
    avg_val = payload["average_order_value"]
    shipping = payload["refund_shipping_cost"]
    kit = payload["kit_stock_deduction"]
    ads_spend = payload["ads_spend_per_order"]
    flex = payload["return_policy_flexibility"]

    commission, freight_fee, fixed_fee = calculate_commission(avg_val, kit)
    net_payout = payout_reconciliation(avg_val, commission, freight_fee, fixed_fee)
    breakeven_roas = ads_breakeven(avg_val, ads_spend)

    loss = rv * (net_payout + shipping)
    profit = net_payout - loss

    return {
        "action": "calculate_return_profit",
        "return_rate_percent": payload["return_rate_percent"],
        "net_payout": round(net_payout, 2),
        "loss_due_to_returns": round(loss, 2),
        "profit_after_returns": round(profit, 2),
        "ads_breakeven_roas": round(breakeven_roas, 2),
        "flexible_policy": flex,
        "breakdown": {
            "commission": round(commission, 2),
            "freight_fee": round(freight_fee, 2),
            "fixed_fee": round(fixed_fee, 2),
            "shipping_refund": round(shipping, 2),
        },
    }


def _recommend_refund_policy(payload: Dict[str, Any]) -> Dict[str, Any]:
    rv = payload["return_rate_percent"] / 100
    flex = payload["return_policy_flexibility"]
    recommendation = "tighten" if rv > 0.15 else "loosen"
    if flex:
        recommendation = "maintain"
    return {
        "action": "recommend_refund_policy",
        "return_rate_percent": payload["return_rate_percent"],
        "recommendation": recommendation,
        "notes": "Based on current return rate and policy flexibility.",
    }


def _sync_return_data(payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    access_token = tenant_ctx.get("access_token")
    if not access_token or not httpx:  # pragma: no cover
        return {"action": "sync_return_data", "status": "offline", "details": "No access token or httpx not available."}

    url = "https://partner.shopeemobile.com/api/v1/return/sync"
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=5.0)
        resp.raise_for_status()
        return {"action": "sync_return_data", "status": "success", "response": resp.json()}
    except Exception as exc:  # pragma: no cover
        return {"action": "sync_return_data", "status": "error", "error": str(exc)}


# ---------- Main dispatcher ----------
def execute_action(action: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch actions with validation and domain logic."""
    required_keys = {
        "calculate_return_profit": {"return_rate_percent", "average_order_value", "refund_shipping_cost",
                                    "seller_commission_percent", "kit_stock_deduction",
                                    "ads_spend_per_order", "return_policy_flexibility"},
        "recommend_refund_policy": {"return_rate_percent", "return_policy_flexibility"},
        "sync_return_data": set(),
    }
    if action not in required_keys:
        return {"status": "unknown_action", "action": action}

    # Basic type validation
    for key in required_keys[action]:
        if key not in payload:
            raise ValueError(f"Missing key {key} for action {action}")
        if key in {"return_rate_percent", "average_order_value", "refund_shipping_cost",
                   "seller_commission_percent", "kit_stock_deduction",
                   "ads_spend_per_order"} and not isinstance(payload[key], (int, float)):
            raise ValueError(f"Invalid type for {key}")
        if key == "return_policy_flexibility" and not isinstance(payload[key], bool):
            raise ValueError(f"Invalid type for {key}")

    if action == "calculate_return_profit":
        return _calculate_return_profit(payload)
    if action == "recommend_refund_policy":
        return _recommend_refund_policy(payload)
    if action == "sync_return_data":
        return _sync_return_data(payload, tenant_ctx)

    return {"status": "handled", "action": action}


# ---------- Webhook handler ----------
def handle_webhook(event_type: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Process Shopee webhook events and trigger actions."""
    mapping: Dict[str, str] = {
        "orders/paid": "calculate_return_profit",
        "order.created": "calculate_return_profit",
        "invoice.payment_failed": "sync_return_data",
        "PAYMENT_OVERDUE": "sync_return_data",
    }
    action = mapping.get(event_type, "unknown_action")
    result = execute_action(action, payload, tenant_ctx) if action != "unknown_action" else {"status": "ignored"}
    return {"handled": True, "event_type": event_type, **result}


# ---------- Sample payload for reference ----------
SAMPLE_PAYLOAD = {
    "return_rate_percent": 12,
    "average_order_value": 120.0,
    "refund_shipping_cost": 5.0,
    "seller_commission_percent": 14,
    "kit_stock_deduction": 2,
    "ads_spend_per_order": 8.0,
    "return_policy_flexibility": True,
}