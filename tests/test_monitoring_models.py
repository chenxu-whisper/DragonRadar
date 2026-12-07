from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError

NOW = datetime(2026, 11, 25, 8, tzinfo=UTC)


def grant(**changes):
    from dragon_radar.domain.models import SourceGrant

    return SourceGrant(
        **{
            "source_id": "licensed",
            "approved": True,
            "reference": "license-1",
            "starts_at": NOW - timedelta(days=30),
            "expires_at": NOW + timedelta(days=30),
            "local_storage": True,
            "local_display": True,
            "sharing": True,
            **changes,
        }
    )


def flash(**changes):
    from dragon_radar.monitoring.models import FlashNews

    return FlashNews(
        **{
            "record_type": "flash",
            "record_id": "article-1",
            "revision": 1,
            "published_at": NOW - timedelta(seconds=20),
            "fetched_at": NOW - timedelta(seconds=10),
            "first_available_at": NOW - timedelta(seconds=5),
            "publisher": "cls",
            "title": "Licensed headline",
            "url": "https://example.test/news/1",
            "content": None,
            "content_license": None,
            **changes,
        }
    )


def batch(records=None, **changes):
    from dragon_radar.monitoring.models import MonitoringBatch

    return MonitoringBatch(
        **{
            "batch_id": "batch-1",
            "source_id": "licensed",
            "source_version": "v1",
            "kind": "flash",
            "cutoff": NOW,
            "grant": grant(),
            "provenance": "contemporaneous",
            "complete": True,
            "records": (flash(),) if records is None else records,
            **changes,
        }
    )


def event(record_id="event-1", **changes):
    from dragon_radar.monitoring.models import UnusualEvent

    return UnusualEvent(
        **{
            "record_type": "events",
            "record_id": record_id,
            "revision": 1,
            "published_at": NOW - timedelta(seconds=20),
            "fetched_at": NOW - timedelta(seconds=10),
            "first_available_at": NOW - timedelta(seconds=5),
            "scope": "stock",
            "security_id": "S1",
            "sector_id": "T1",
            "event_type": "rapid_rise",
            "direction": "buy",
            "rule_version": "monitoring-events-v1",
            "value": Decimal("0.05"),
            "threshold": Decimal("0.03"),
            "unit": "fraction",
            **changes,
        }
    )


def test_contract_is_available():
    from dragon_radar.monitoring.models import MonitoringBatch

    assert MonitoringBatch is not None


@pytest.mark.parametrize("value", [1.5, True, "NaN", "Infinity"])
def test_numbers_reject_float_bool_and_nonfinite(value):
    with pytest.raises(ValidationError):
        event(value=value)


@pytest.mark.parametrize("sign", ["", "-"], ids=["positive", "negative"])
@pytest.mark.parametrize(
    "literal",
    [
        "9" * 38,
        "9" * 37 + "E+1",
        "9" * 20 + "E+18",
        "9" * 38 + "E-18",
        "1E-18",
        "0E+18",
        "0E-18",
    ],
)
def test_numbers_accept_storage_boundaries_without_rounding(sign, literal):
    value = Decimal(sign + literal)
    with localcontext() as context:
        context.prec = 6
        for supplied in (value, sign + literal):
            actual = event(value=supplied).value
            assert actual == value
            assert actual.as_tuple() == value.as_tuple()


@pytest.mark.parametrize("sign", ["", "-"], ids=["positive", "negative"])
@pytest.mark.parametrize(
    "literal",
    ["9" * 38 + "E+1", "9" * 37 + "E+2", "9" * 21 + "E+18"],
)
def test_numbers_reject_scientific_notation_with_39_integer_digits(sign, literal):
    from dragon_radar.monitoring.tables import monitoring_records

    column = monitoring_records.c.numeric_value.type
    assert (column.precision, column.scale) == (56, 18)
    value = Decimal(sign + literal)
    assert value.adjusted() + 1 == column.precision - column.scale + 1
    with pytest.raises(ValidationError, match="precision bounds"):
        event(value=value)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("1" + "0" * 38),
        Decimal("-1" + "0" * 38),
        Decimal("1E-19"),
        Decimal("-1E-19"),
        Decimal("1E+19"),
        Decimal("-1E+19"),
        Decimal("9" * 39 + "E-18"),
        Decimal("-" + "9" * 39 + "E-18"),
    ],
)
def test_numbers_preserve_existing_precision_limits(value):
    with pytest.raises(ValidationError, match="precision bounds"):
        event(value=value)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        float("nan"),
        float("inf"),
        -1.5,
        False,
    ],
)
def test_numbers_remain_strict_and_finite(value):
    with pytest.raises(ValidationError, match="finite|float or bool"):
        event(value=value)


@pytest.mark.parametrize("revision", [1, 2**31 - 1])
def test_revision_accepts_positive_int32_boundaries(revision):
    assert event(revision=revision).revision == revision


@pytest.mark.parametrize("revision", [0, -1, -(2**31), 2**31, 2**63])
def test_revision_rejects_outside_positive_int32(revision):
    with pytest.raises(ValidationError, match="revision"):
        event(revision=revision)


@pytest.mark.parametrize("revision", [True, False, 1.0, "1", Decimal(1)])
def test_revision_remains_strict_integer(revision):
    with pytest.raises(ValidationError, match="valid integer"):
        event(revision=revision)


def test_immutable_and_future_rejected():
    row = flash()
    with pytest.raises(ValidationError):
        row.title = "mutated"
    with pytest.raises(ValidationError):
        batch((flash(first_available_at=NOW + timedelta(seconds=1)),))
    with pytest.raises(ValidationError):
        flash(fetched_at=NOW.replace(tzinfo=None))


def test_original_content_requires_license_and_valid_chronology():
    with pytest.raises(ValidationError):
        flash(content="licensed only")
    with pytest.raises(ValidationError):
        flash(first_available_at=NOW - timedelta(minutes=1))
    assert flash(content="licensed", content_license="full-text-license").content


def test_source_and_kind_binding_and_unavailable_completeness():
    with pytest.raises(ValidationError):
        batch(grant=grant(source_id="another"))
    with pytest.raises(ValidationError):
        batch((event(),))
    with pytest.raises(ValidationError):
        batch(complete=False)


def overseas(series="DJI", **changes):
    from zoneinfo import ZoneInfo

    from dragon_radar.monitoring.models import OverseasIndex

    timezone, currency = {
        "N225": ("Asia/Tokyo", "JPY"),
        "KOSPI": ("Asia/Seoul", "KRW"),
    }.get(series, ("America/New_York", "USD"))
    published = NOW - timedelta(hours=12)
    return OverseasIndex(
        **{
            "record_type": "overseas",
            "record_id": series,
            "revision": 1,
            "published_at": published,
            "fetched_at": NOW - timedelta(seconds=10),
            "first_available_at": NOW - timedelta(seconds=5),
            "series": series,
            "local_date": published.astimezone(ZoneInfo(timezone)).date(),
            "timezone": timezone,
            "currency": currency,
            "price_basis": "price_index",
            "market_status": "closed",
            "price": "100.25",
            "previous_close": "100",
            "change_ratio": "0.0025",
            "sparkline": (),
            **changes,
        }
    )


def test_five_overseas_series_and_local_date():
    from dragon_radar.monitoring.models import OVERSEAS_SERIES

    with pytest.raises(ValidationError):
        batch((overseas(),), kind="overseas")
    rows = tuple(overseas(series) for series in OVERSEAS_SERIES)
    assert len(batch(rows, kind="overseas").records) == 5
    with pytest.raises(ValidationError):
        overseas(timezone="not/a-zone")
    with pytest.raises(ValidationError):
        overseas(local_date=date(2026, 11, 25))
    with pytest.raises(ValidationError):
        overseas(price=None)


def test_popularity_top50_unique_and_source_separated():
    from dragon_radar.monitoring.models import PopularityRank

    data = flash().model_dump(
        exclude={"publisher", "title", "url", "content", "content_license"}
    )
    data.update(
        record_type="popularity",
        ranking_id="eastmoney-stock",
        subject_id="S1",
        rank=1,
        heat="2.25",
        heat_unit="provider-score",
    )
    row = PopularityRank(**data)
    assert row.heat == Decimal("2.25")
    with pytest.raises(ValidationError):
        PopularityRank(**{**data, "rank": 51})
    with pytest.raises(ValidationError):
        batch((row, row), kind="popularity", ranking_id="eastmoney-stock")
    with pytest.raises(ValidationError):
        batch((row,), kind="popularity", ranking_id="eastmoney-stock")
    assert (
        batch(
            (row,),
            kind="popularity",
            ranking_id="eastmoney-stock",
            complete=False,
            unavailable_reason="provider_partial",
        ).complete
        is False
    )


def test_dual_publishers_can_have_the_same_source_article_id():
    assert len(batch((flash(), flash(publisher="jin10"))).records) == 2


def test_overseas_rejects_wrong_market_currency_or_timezone():
    with pytest.raises(ValidationError):
        overseas(currency="CNY")
    with pytest.raises(ValidationError):
        overseas(timezone="Asia/Shanghai", local_date=date(2026, 11, 25))
