from datetime import timedelta
from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_monitoring_models import NOW


def observation(**changes):
    from dragon_radar.monitoring.events import EventObservation

    return EventObservation(
        **{
            "observation_id": "obs-1",
            "security_id": "S1",
            "sector_id": "T1",
            "scope": "stock",
            "event_at": NOW - timedelta(seconds=10),
            "baseline_at": NOW - timedelta(minutes=5, seconds=10),
            "available_at": NOW,
            "fetched_at": NOW,
            "price": "103",
            "baseline_price": "100",
            "volume_ratio": "3",
            "was_sealed": False,
            "is_sealed": True,
            "large_order_net": "2000000",
            "currency": "CNY",
            **changes,
        }
    )


def rules():
    from dragon_radar.monitoring.events import EventRules

    return EventRules(
        version="monitoring-events-v1",
        rapid_ratio="0.03",
        volume_ratio="3",
        large_order_amount="1000000",
        currency="CNY",
        baseline_window_seconds=300,
    )


def test_extended_rules_exact_boundaries_and_deterministic_decimal_context():
    from dragon_radar.monitoring.events import scan_events

    with localcontext() as context:
        context.prec = 2
        first = scan_events(observation(), rules(), cutoff=NOW)
    with localcontext() as context:
        context.prec = 40
        second = scan_events(observation(), rules(), cutoff=NOW)
    assert first == second
    assert {row.event_type for row in first.events} == {
        "rapid_rise",
        "volume",
        "seal",
        "large_order",
    }
    rise = next(row for row in first.events if row.event_type == "rapid_rise")
    assert rise.value == Decimal("0.03")
    assert all(row.evidence_kind == "calculated_observation" for row in first.events)


def test_fall_break_and_signed_large_order():
    from dragon_radar.monitoring.events import scan_events

    result = scan_events(
        observation(
            price="97", was_sealed=True, is_sealed=False, large_order_net="-2000000"
        ),
        rules(),
        cutoff=NOW,
    )
    assert {row.event_type for row in result.events} == {
        "rapid_fall",
        "volume",
        "break",
        "large_order",
    }
    assert all(
        row.direction == "sell" for row in result.events if row.event_type != "volume"
    )


def test_missing_inputs_fail_closed_and_currency_mismatch():
    from dragon_radar.monitoring.events import scan_events

    result = scan_events(
        observation(
            price=None,
            baseline_price=None,
            volume_ratio=None,
            was_sealed=None,
            is_sealed=None,
            large_order_net=None,
        ),
        rules(),
        cutoff=NOW,
    )
    assert result.events == ()
    assert len(result.unavailable_reasons) == 4
    result = scan_events(observation(currency="USD"), rules(), cutoff=NOW)
    assert "large_order_currency_mismatch" in result.unavailable_reasons
    assert not any(row.event_type == "large_order" for row in result.events)


def test_future_and_incorrect_window_rejected():
    from dragon_radar.monitoring.events import scan_events

    with pytest.raises(ValueError):
        scan_events(observation(), rules(), cutoff=NOW - timedelta(seconds=1))
    result = scan_events(
        observation(baseline_at=NOW - timedelta(hours=2)),
        rules(),
        cutoff=NOW,
    )
    assert "price_baseline_window_mismatch" in result.unavailable_reasons
    with pytest.raises(ValidationError):
        observation(price=103.0)


def test_rounding_never_promotes_a_below_threshold_event():
    from dragon_radar.monitoring.events import scan_events

    result = scan_events(
        observation(price="102.999999999999999999"),
        rules(),
        cutoff=NOW,
    )
    assert not any(row.event_type == "rapid_rise" for row in result.events)
