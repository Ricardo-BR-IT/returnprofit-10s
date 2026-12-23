# test_handler.py
import builtins
import types
import pytest

from handler import execute_action, handle_webhook, SAMPLE_PAYLOAD


def test_calculate_return_profit_default_sample():
    payload = SAMPLE_PAYLOAD.copy()
    result = execute_action("calculate_return_profit", payload, {})
    # Core fields
    assert result["action"] == "calculate_return_profit"
    assert result["return_rate_percent"] == 12
    # Computed numeric invariants
    assert result["net_payout"] == 95.0
    assert result["loss_due_to_returns"] == 12.0
    assert result["profit_after_returns"] == 83.0
    assert result["ads_breakeven_roas"] == 0.07
    # Breakdown values
    breakdown = result["breakdown"]
    assert breakdown["commission"] == 16.8
    assert breakdown["freight_fee"] == 7.2
    assert breakdown["fixed_fee"] == 1.0
    assert breakdown["shipping_refund"] == 5.0
    # Policy flag
    assert result["flexible_policy"] is True


def test_recommend_refund_policy_edge_cases():
    # Case 1: high return rate, inflexible policy => tighten
    payload = {
        "return_rate_percent": 20,
        "return_policy_flexibility": False,
    }
    res = execute_action("recommend_refund_policy", payload, {})
    assert res["action"] == "recommend_refund_policy"
    assert res["recommendation"] == "tighten"

    # Case 2: any return rate, flexible policy => maintain
    payload.update({"return_rate_percent": 5, "return_policy_flexibility": True})
    res = execute_action("recommend_refund_policy", payload, {})
    assert res["recommendation"] == "maintain"


def test_sync_return_data_offline_path(monkeypatch):
    # Ensure httpx is None or missing token triggers offline response
    monkeypatch.setattr("handler.httpx", None, raising=False)
    payload = {"dummy": "data"}
    tenant_ctx = {}  # no access_token
    res = execute_action("sync_return_data", payload, tenant_ctx)
    assert res["action"] == "sync_return_data"
    assert res["status"] == "offline"
    assert "No access token" in res["details"]


def test_handle_webhook_mapping_and_invalid_payload():
    # Valid mapping: orders/paid -> calculate_return_profit
    payload = SAMPLE_PAYLOAD.copy()
    out = handle_webhook("orders/paid", payload, {})
    assert out["handled"] is True
    assert out["event_type"] == "orders/paid"
    assert out["action"] == "calculate_return_profit"
    # Unknown event type yields ignored status
    ignored = handle_webhook("unknown/event", {}, {})
    assert ignored["handled"] is True
    assert ignored["status"] == "ignored"

    # Missing required key raises ValueError
    incomplete = {"return_rate_percent": 10}
    with pytest.raises(ValueError) as exc:
        execute_action("calculate_return_profit", incomplete, {})
    assert "Missing key" in str(exc.value)

    # Invalid type for a numeric field raises ValueError
    bad_type = SAMPLE_PAYLOAD.copy()
    bad_type["average_order_value"] = "not-a-number"
    with pytest.raises(ValueError) as exc:
        execute_action("calculate_return_profit", bad_type, {})
    assert "Invalid type for average_order_value" in str(exc.value)


def test_boundary_zero_values():
    # Zero average order value leads to zero commission/freight and infinite ROAS
    payload = {
        "return_rate_percent": 0,
        "average_order_value": 0.0,
        "refund_shipping_cost": 0.0,
        "seller_commission_percent": 14,
        "kit_stock_deduction": 0,
        "ads_spend_per_order": 0.0,
        "return_policy_flexibility": False,
    }
    res = execute_action("calculate_return_profit", payload, {})
    # Net payout should be zero (no fees, no order value)
    assert res["net_payout"] == 0.0
    # Loss and profit both zero
    assert res["loss_due_to_returns"] == 0.0
    assert res["profit_after_returns"] == 0.0
    # ROAS division by zero yields inf, rounded to inf
    assert res["ads_breakeven_roas"] == float("inf")