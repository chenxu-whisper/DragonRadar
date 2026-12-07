"""Publication-time ladder distribution and independent leader display scores.

No role rank or eligibility is changed. These helpers require quality-gated,
authorized publication inputs; readers consume their archived output only.
"""

from collections import defaultdict
from decimal import Decimal, localcontext

from dragon_radar.analytics.metrics import _decimal_context, _index, _observation
from dragon_radar.domain.models import MarketBatch
from dragon_radar.domain.quality import state_at
from dragon_radar.topics.models import TopicBatch

LEADER_DISPLAY_VERSION = "leader-display-v1"
LADDER_SUMMARY_VERSION = "ladder-summary-v1"
_WEIGHTS = {
    "change_ratio": Decimal(".40"),
    "turnover": Decimal(".30"),
    "amount": Decimal(".30"),
}


def sector_movers(sectors: list[dict], top_n: int = 10) -> dict:
    """Both directions use the complete archived set; zeros enter neither."""
    if type(top_n) is not int or not 1 <= top_n <= 50:
        raise ValueError("top_n must be an integer from 1 to 50")
    for sector in sectors:
        value = sector["change_ratio"]
        if value is not None and (
            not isinstance(value, Decimal) or not value.is_finite()
        ):
            raise ValueError("sector return must be a finite Decimal or null")
    return {
        "gainers": sorted(
            (
                row
                for row in sectors
                if row["change_ratio"] is not None and row["change_ratio"] > 0
            ),
            key=lambda row: (row["change_ratio"].copy_negate(), row["sector_id"]),
        )[:top_n],
        "losers": sorted(
            (
                row
                for row in sectors
                if row["change_ratio"] is not None and row["change_ratio"] < 0
            ),
            key=lambda row: (row["change_ratio"], row["sector_id"]),
        )[:top_n],
    }


def _topic_members(batch: MarketBatch, topics: TopicBatch):
    cutoff = min(batch.as_of, topics.as_of)
    definitions = {}
    for row in topics.topics:
        if (
            row.available_at <= cutoff
            and row.effective_from <= batch.trade_date
            and (row.effective_to is None or batch.trade_date < row.effective_to)
        ):
            if row.topic_id in definitions:
                raise ValueError("ambiguous effective topic definition")
            definitions[row.topic_id] = row
    members = defaultdict(set)
    for row in topics.memberships:
        if (
            row.topic_id in definitions
            and row.available_at <= cutoff
            and row.effective_from <= batch.trade_date
            and (row.effective_to is None or batch.trade_date < row.effective_to)
        ):
            members[row.topic_id].add(row.security_id)
    cells = defaultdict(list)
    for row in topics.coverage_cells:
        if row.trade_date == batch.trade_date and row.complete_as_of <= cutoff:
            cells[row.topic_id].append(row)
    for topic_id in sorted(definitions):
        ids = tuple(sorted(members[topic_id]))
        matches = cells[topic_id]
        cell = matches[0] if len(matches) == 1 else None
        ready = (
            cell is not None
            and cell.status == "complete"
            and cell.expected_member_count == cell.received_member_count == len(ids)
        )
        expected = max(len(ids), cell.expected_member_count if cell else 0)
        yield topic_id, ids, ready, expected


def _summary(batch, ids, events, *, membership_ready=True, expected=None):
    expected = len(ids) if expected is None else expected
    bins = {height: [] for height in (5, 4, 3, 2, 1)}
    valid = excluded = 0
    for sid in ids:
        state = state_at(batch, sid, batch.trade_date)
        if state is not None and state.suspended:
            excluded += 1
            continue
        event = events.get((batch.trade_date, sid))
        if (
            not membership_ready
            or state is None
            or event is None
            or sid not in batch.expected_security_ids
            or event.available_at > batch.as_of
        ):
            continue
        if event.continuous_boards < 0 or (
            event.is_limit_up != (event.continuous_boards > 0)
        ):
            continue
        valid += 1
        if event.is_limit_up:
            bins[min(event.continuous_boards, 5)].append(sid)
    missing = expected - valid - excluded
    count = sum(len(ids) for ids in bins.values())
    complete = missing == 0 and membership_ready and batch.complete_pages
    denominator = count if complete else None
    reason = (
        "incomplete_limit_event_coverage"
        if not complete
        else "no_limit_up_members"
        if count == 0
        else None
    )
    with localcontext(_decimal_context()):
        buckets = [
            {
                "boards": height,
                "at_least": height == 5,
                "count": len(sorted(ids)),
                "security_ids": sorted(ids),
                "ratio": Decimal(len(ids)) / denominator if denominator else None,
            }
            for height, ids in bins.items()
        ]
    return {
        "rule_version": LADDER_SUMMARY_VERSION,
        "trade_date": batch.trade_date.isoformat(),
        "denominator": denominator,
        "observed_limit_up_count": count,
        "reason": reason,
        "coverage": {
            "expected": expected,
            "valid": valid,
            "excluded": excluded,
            "missing": missing,
        },
        "buckets": buckets,
    }


def materialize_ladder_summary(batch: MarketBatch, topics, events) -> dict:
    """All-market and topic subsets share the same dated known event identities."""
    ids = tuple(
        sid
        for sid in dict.fromkeys(batch.expected_security_ids)
        if (current := state_at(batch, sid, batch.trade_date)) is None
        or current.security_type == "common_stock"
    )
    result = _summary(batch, ids, events)
    result["topics"] = []
    if topics is not None:
        current = batch.model_copy(update={"as_of": min(batch.as_of, topics.as_of)})
        for topic_id, members, ready, expected in _topic_members(batch, topics):
            result["topics"].append(
                {
                    "sector_id": topic_id,
                    **_summary(
                        current,
                        members,
                        events,
                        membership_ready=ready,
                        expected=expected,
                    ),
                }
            )
    return result


def _percentiles(values: dict[str, Decimal]) -> dict[str, Decimal]:
    ordered = sorted(values, key=lambda sid: (values[sid], sid))
    ranks = {}
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and values[ordered[end]] == values[ordered[index]]:
            end += 1
        percentile = (Decimal(index + end - 1) / 2) / (len(ordered) - 1)
        for sid in ordered[index:end]:
            ranks[sid] = percentile
        index = end
    return ranks


def materialize_leader_display(
    batch: MarketBatch,
    topics: TopicBatch | None,
    returns: dict[str, Decimal],
) -> dict:
    result = {"rule_version": LEADER_DISPLAY_VERSION, "topics": []}
    if topics is None:
        return result
    # Topic availability can narrow the effective cutoff; never combine a
    # membership snapshot with market observations it could not yet have seen.
    cutoff = min(batch.as_of, topics.as_of)
    current = batch.model_copy(update={"as_of": cutoff})
    bars = _index(current)
    with localcontext(_decimal_context()):
        for topic_id, ids, ready, expected in _topic_members(current, topics):
            values = {}
            excluded = 0
            eligible = []
            for sid in ids:
                state = state_at(current, sid, current.trade_date)
                if state is not None and state.suspended:
                    excluded += 1
                    continue
                eligible.append(sid)
                observation, errors = _observation(
                    current,
                    bars,
                    sid,
                    current.trade_date,
                )
                if (
                    not ready
                    or observation is None
                    or errors
                    or sid not in returns
                    or sid not in current.expected_security_ids
                ):
                    continue
                if (
                    observation.turnover_rate is None
                    or not observation.turnover_rate.is_finite()
                    or not 0 <= observation.turnover_rate <= 1
                    or observation.turnover_rate_unit != "fraction"
                    or observation.amount is None
                    or not observation.amount.is_finite()
                    or observation.amount < 0
                    or observation.amount_unit != "currency"
                ):
                    continue
                values[sid] = {
                    "change_ratio": returns[sid],
                    "turnover": observation.turnover_rate,
                    "amount": observation.amount,
                }
            missing = expected - len(values) - excluded
            currencies = {bars[(sid, current.trade_date)][0].currency for sid in values}
            reason = (
                "topic_coverage_unavailable"
                if not ready
                else "incomplete_member_inputs"
                if missing or not batch.complete_pages
                else "unit_mismatch"
                if len(currencies) > 1
                else "sample_insufficient"
                if len(values) < 2
                else None
            )
            percentiles = (
                {
                    field: _percentiles(
                        {sid: row[field] for sid, row in values.items()}
                    )
                    for field in _WEIGHTS
                }
                if reason is None
                else {}
            )
            members = []
            for sid in eligible:
                components = (
                    {
                        field: {
                            "raw": values[sid][field],
                            "percentile": percentiles[field][sid],
                            "weight": weight,
                            "contribution": Decimal(100)
                            * weight
                            * percentiles[field][sid],
                        }
                        for field, weight in _WEIGHTS.items()
                    }
                    if reason is None
                    else {}
                )
                members.append(
                    {
                        "security_id": sid,
                        "score": sum(
                            (item["contribution"] for item in components.values()),
                            Decimal(0),
                        )
                        if reason is None
                        else None,
                        "components": components,
                        "reason": reason,
                    }
                )
            result["topics"].append(
                {
                    "sector_id": topic_id,
                    "rule_version": LEADER_DISPLAY_VERSION,
                    "reason": reason,
                    "coverage": {
                        "expected": expected,
                        "valid": len(values),
                        "excluded": excluded,
                        "missing": missing,
                    },
                    "members": members,
                }
            )
    return result
