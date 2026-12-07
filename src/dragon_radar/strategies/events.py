"""Publication-bound roles, events, surprises, auction and emotion rules."""

import json
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo


def _topics(ctx):
    ctx.dataset("topics")
    rows = tuple(
        t
        for t in ctx.inputs.topics
        if t.momentum_window == ctx.params["momentum_window"]
    )
    return ctx.require("topic_excess", rows or None)


def _seal_and_turnover(ctx):
    bar = ctx.bars[-1]
    seal = bar.first_limit_at
    zone = ZoneInfo(ctx.inputs.calendar.timezone)
    if seal is not None and seal.astimezone(zone).date() != bar.trade_date:
        seal = None
    minute = ctx.value(
        "first_limit_minute",
        Decimal(seal.astimezone(zone).hour * 60 + seal.astimezone(zone).minute)
        if seal
        else None,
        "minute_of_day",
    )
    turnover = ctx.value("turnover", bar.turnover, "fraction")
    # Compare the exact timestamp, not a truncated minute at the 10:30 boundary.
    timely = (
        seal is not None
        and seal.astimezone(zone).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        + timedelta(minutes=ctx.params["first_limit_minute_max"])
        >= seal
    )
    return minute, turnover, timely


def _events(ctx, types):
    ctx.dataset("events")
    cutoff = ctx.inputs.identity.cutoff
    age = timedelta(hours=ctx.params["max_age_hours"])
    return tuple(
        e
        for e in ctx.inputs.events
        if e.event_type in types
        and e.directly_related
        and e.confirmed
        and e.direction == "positive"
        and cutoff - age <= e.first_available_at <= cutoff
        and e.valid_from <= cutoff
        and (e.valid_until is None or cutoff < e.valid_until)
    )


def evaluate_events(strategy_id, ctx):
    p, raw, bar = ctx.params, ctx.inputs, ctx.bars[-1]
    if strategy_id == "ST01":
        ctx.dataset("roles")
        roles = [r for r in raw.roles if r.role == "emotion"]
        for role in roles:
            ctx.evidence.extend(role.evidence)
        _, turnover, timely = _seal_and_turnover(ctx)
        reasons = tuple(reason for role in roles for reason in role.degradation_reasons)
        return ctx.finish(
            lambda: (
                any(r.eligible and not r.degradation_reasons for r in roles)
                and timely
                and p["turnover_min"] <= turnover <= p["turnover_max"]
            ),
            reasons=reasons,
        )
    if strategy_id == "ST02":
        topics = _topics(ctx)
        _, turnover, timely = _seal_and_turnover(ctx)
        amount = ctx.value("amount", bar.amount, "currency")
        mean = ctx.mean(p["ma_window"])
        excess = ctx.value(
            "excess20",
            max((t.excess for t in topics), default=None) if topics else None,
            "fraction",
        )
        return ctx.finish(
            lambda: (
                excess > p["excess_min"]
                and timely
                and p["turnover_min"] <= turnover <= p["turnover_max"]
                and amount >= p["amount_min"]
                and ctx.closes[-1] > mean
            )
        )
    if strategy_id == "ST21":
        topics = _topics(ctx)
        if topics:
            for row in topics:
                ctx.value(
                    f"strength:{row.topic_id}", row.strength_percentile, "fraction"
                )
                ctx.value(f"excess:{row.topic_id}", row.excess, "fraction")
            known = [t for t in topics if t.strength_percentile is not None]
            qualifying = [
                t
                for t in known
                if t.strength_percentile >= p["strength_percentile_min"]
                and t.excess > p["excess_min"]
            ]
            if known:
                best = sorted(
                    qualifying or known,
                    key=lambda t: (
                        -t.strength_percentile,
                        -t.excess,
                        t.topic_id,
                    ),
                )[0]
                ctx.value("strength_percentile", best.strength_percentile, "fraction")
                ctx.value("excess20", best.excess, "fraction")
        events = _events(ctx, ("news",))
        ctx.text("eligible_events", json.dumps([e.event_id for e in events]))
        return ctx.finish(
            lambda: (
                bool(events)
                and any(
                    t.strength_percentile >= p["strength_percentile_min"]
                    and t.excess > p["excess_min"]
                    for t in topics
                )
            )
        )
    if strategy_id == "ST22":
        events = _events(ctx, ("earnings", "policy", "product", "contract"))
        mean = ctx.mean(p["ma_window"])
        # The worker uses the first timestamp as the sort key; retain every event.
        for event in sorted(
            sorted(events, key=lambda e: e.event_id),
            key=lambda e: e.first_available_at,
            reverse=True,
        ):
            ctx.text("event_id", event.event_id)
            ctx.value(
                "event_first_available",
                event.first_available_at.isoformat(),
                "timestamp",
            )
            ctx.text("event_revision", event.revision)
        return ctx.finish(lambda: bool(events) and ctx.closes[-1] > mean)
    if strategy_id == "ST23":
        ctx.dataset("financial")
        ctx.require(
            "first_release_selection", True if "surprises" not in ctx.problems else None
        )
        pairs = ctx.require("actual_and_prior_expectation", raw.surprises or None)
        surprises = []
        if pairs:
            for actual, expected in pairs:
                ctx.text("actual_revision", actual.revision)
                ctx.text("expectation_revision", expected.revision)
                if expected.value > 0:
                    value = actual.value / expected.value - 1
                    ctx.value(
                        f"surprise:{actual.metric}:{actual.fiscal_period}",
                        value,
                        "fraction",
                    )
                    if (
                        raw.identity.cutoff - timedelta(hours=p["max_age_hours"])
                        <= (actual.first_available_at)
                        <= raw.identity.cutoff
                    ):
                        surprises.append(value)
        if surprises:
            ctx.value("surprise", max(surprises), "fraction")
        return ctx.finish(lambda: any(v >= p["surprise_min"] for v in surprises))
    if strategy_id == "ST28":
        ctx.dataset("auctions")
        count = p["auction_window"] + 1
        ends = tuple(t for t in raw.calendar.auction_times if t <= raw.identity.cutoff)
        ends = ctx.require(
            "auction_calendar",
            ends[-count:]
            if len(ends) >= count
            and ends[-1]
            .astimezone(
                ZoneInfo(
                    raw.calendar.timezone,
                )
            )
            .date()
            == raw.calendar.trade_date
            else None,
        )
        by_end = {a.end_at: a for a in raw.auctions}
        samples = None if ends is None else tuple(by_end.get(t) for t in ends)
        ctx.require(
            "auction_samples",
            samples
            if samples
            and all(a is not None and a.currency == bar.currency for a in samples)
            else None,
        )
        ratio = gain = None
        if samples and all(a is not None for a in samples):
            baseline = sum((a.volume for a in samples[:-1]), Decimal(0)) / (count - 1)
            ratio = samples[-1].volume / baseline if baseline > 0 else None
            gain = samples[-1].price / samples[-1].previous_close - 1
        ctx.value("auction_volume_ratio", ratio)
        ctx.value("auction_return", gain, "fraction")
        history = tuple(b for b in ctx.bars if b.trade_date < raw.calendar.trade_date)
        prior = history[-3:]
        limits = ctx.require(
            "prior_exact_two_limit_streak",
            tuple(b.limit_status == "limited" and b.close == b.limit_up for b in prior)
            if len(prior) == 3 and all(b.limit_status != "unknown" for b in prior)
            else None,
        )
        return ctx.finish(
            lambda: (
                limits == (False, True, True)
                and ratio >= p["auction_volume_ratio_min"]
                and p["auction_return_min"] <= gain <= p["auction_return_max"]
            )
        )
    if strategy_id == "ST29":
        ctx.dataset("emotions")
        zone = ZoneInfo(raw.calendar.timezone)
        days = tuple(
            t.astimezone(zone).date()
            for t in raw.calendar.end_times
            if t <= raw.identity.cutoff
        )[-3:]
        by_day = {e.trade_date: e for e in raw.emotions}
        records = tuple(by_day.get(day) for day in days)
        records_ok = len(records) == 3 and all(e is not None for e in records)
        ctx.require("three_materialized_emotions", records if records_ok else None)
        temperatures = rate = None
        if records_ok:
            ctx.require(
                "whole_market_pool_identity",
                True if len({e.market_pool_version for e in records}) == 1 else None,
            )
            temperatures = tuple(
                Decimal(e.limit_up_count - e.limit_down_count) / e.eligible_count
                for e in records
            )
            for i, q in enumerate(temperatures):
                ctx.value(f"temperature:{i}", q, "fraction")
            ctx.value("temperature", temperatures[-1], "fraction")
            latest = records[-1]
            denominator = latest.failed_board_count + latest.limit_up_count
            rate = (
                Decimal(latest.failed_board_count) / denominator
                if denominator
                else None
            )
        ctx.value("failed_board_rate", rate, "fraction")
        previous = ctx.value("effective_previous_close", bar.previous_close, "currency")
        gain = ctx.calc(
            "daily_return", lambda a, b: a / b - 1, bar.close, previous, unit="fraction"
        )
        mean = ctx.mean(p["ma_window"])
        return ctx.finish(
            lambda: (
                temperatures[0] < temperatures[1] < temperatures[2]
                and temperatures[2] > 0
                and rate <= p["failed_board_rate_max"]
                and gain > 0
                and ctx.closes[-1] > mean
            )
        )
    raise ValueError(f"not an event rule: {strategy_id}")
