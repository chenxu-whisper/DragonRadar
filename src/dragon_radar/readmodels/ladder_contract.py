"""Closed schemas for archived v2.1 market display blocks."""

from datetime import date
from decimal import Decimal, localcontext
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictBool, field_validator, model_validator

from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.domain.models import ExactDecimal, FrozenModel, Identifier

Count = Annotated[int, Field(strict=True, ge=0)]
Ratio = Annotated[ExactDecimal, Field(ge=0, le=1)]
Score = Annotated[ExactDecimal, Field(ge=0, le=100)]


class ArchiveModel(FrozenModel):
    model_config = ConfigDict(allow_inf_nan=False)


class DisplayCoverage(ArchiveModel):
    expected: Count
    valid: Count
    excluded: Count
    missing: Count

    @model_validator(mode="after")
    def partition(self):
        if self.expected != self.valid + self.excluded + self.missing:
            raise ValueError("invalid coverage partition")
        return self


class SectorRatio(ArchiveModel):
    numerator: Count
    denominator: Count
    value: Ratio | None
    reason: Identifier | None


class SectorMover(ArchiveModel):
    sector_id: Identifier
    name: Identifier
    member_count: Count
    valid_returns: Count
    up_ratio: SectorRatio
    limit_up_ratio: SectorRatio
    median_return: ExactDecimal | None
    change_ratio: ExactDecimal
    limit_up_count: Count | None
    net_inflow: ExactDecimal | None
    net_inflow_reason: Identifier | None
    reason: Identifier | None
    quality_flags: tuple[Identifier, ...]
    coverage: DisplayCoverage


class SectorMovers(ArchiveModel):
    gainers: Annotated[tuple[SectorMover, ...], Field(max_length=10)] | None = None
    losers: Annotated[tuple[SectorMover, ...], Field(max_length=10)] | None = None

    @field_validator("gainers", "losers", mode="before")
    @classmethod
    def present_list(cls, value):
        if not isinstance(value, (list, tuple)):
            raise ValueError("present movers must be an archived list")
        return value

    @model_validator(mode="after")
    def ranks(self):
        seen = set()
        for direction in ("gainers", "losers"):
            previous = None
            for row in getattr(self, direction) or ():
                value = row.change_ratio
                if (
                    row.sector_id in seen
                    or (direction == "gainers" and value <= 0)
                    or (direction == "losers" and value >= 0)
                ):
                    raise ValueError("invalid mover identity or sign")
                seen.add(row.sector_id)
                key = (
                    value.copy_negate() if direction == "gainers" else value,
                    row.sector_id,
                )
                if previous is not None and key < previous:
                    raise ValueError("invalid mover rank")
                previous = key
        return self


class LadderBucket(ArchiveModel):
    boards: Annotated[int, Field(strict=True, ge=1, le=5)]
    at_least: StrictBool
    count: Count
    security_ids: tuple[Identifier, ...]
    ratio: Ratio | None

    @model_validator(mode="after")
    def members(self):
        if (
            self.count != len(set(self.security_ids))
            or len(self.security_ids) != self.count
            or self.at_least != (self.boards == 5)
        ):
            raise ValueError("invalid ladder bucket")
        return self


class LadderSummary(ArchiveModel):
    rule_version: Literal["ladder-summary-v1"]
    trade_date: date
    denominator: Count | None
    observed_limit_up_count: Count
    reason: (
        Literal[
            "incomplete_limit_event_coverage",
            "no_limit_up_members",
        ]
        | None
    )
    coverage: DisplayCoverage
    buckets: tuple[LadderBucket, ...]

    @model_validator(mode="after")
    def consistent(self):
        ids = [sid for row in self.buckets for sid in row.security_ids]
        if (
            tuple(row.boards for row in self.buckets) != (5, 4, 3, 2, 1)
            or len(set(ids)) != len(ids)
            or len(ids) != self.observed_limit_up_count
            or len(ids) > self.coverage.valid
        ):
            raise ValueError("invalid ladder distribution")
        if self.denominator is None:
            if self.reason != "incomplete_limit_event_coverage" or any(
                row.ratio is not None for row in self.buckets
            ):
                raise ValueError("unknown denominator cannot supply ratios")
        elif (
            self.denominator != len(ids)
            or self.coverage.missing
            or (self.denominator == 0 and self.reason != "no_limit_up_members")
            or (self.denominator > 0 and self.reason is not None)
            or any(
                (row.ratio is None) != (self.denominator == 0) for row in self.buckets
            )
        ):
            raise ValueError("invalid ladder denominator")
        if self.denominator:
            with localcontext(_decimal_context()):
                if any(
                    row.ratio != Decimal(row.count) / self.denominator
                    for row in self.buckets
                ):
                    raise ValueError("inconsistent ladder ratio")
        return self


class TopicLadderSummary(LadderSummary):
    sector_id: Identifier


class LadderBlock(LadderSummary):
    topics: tuple[TopicLadderSummary, ...]

    @model_validator(mode="after")
    def topics_match(self):
        if len({item.sector_id for item in self.topics}) != len(self.topics) or any(
            item.trade_date != self.trade_date for item in self.topics
        ):
            raise ValueError("invalid topic ladder identity")
        return self


class ScoreComponent(ArchiveModel):
    raw: ExactDecimal
    percentile: Ratio
    weight: Ratio
    contribution: Score

    @model_validator(mode="after")
    def arithmetic(self):
        with localcontext(_decimal_context()):
            if self.contribution != Decimal(100) * self.weight * self.percentile:
                raise ValueError("inconsistent score contribution")
        return self


class DisplayMember(ArchiveModel):
    security_id: Identifier
    score: Score | None
    components: dict[str, ScoreComponent]
    reason: Identifier | None

    @model_validator(mode="after")
    def score_shape(self):
        if self.score is None:
            if self.components or self.reason is None:
                raise ValueError("unavailable score must have an explicit reason")
        elif (
            self.reason is not None
            or set(self.components) != {"change_ratio", "turnover", "amount"}
            or self.components["change_ratio"].weight != Decimal(".40")
            or self.components["turnover"].weight != Decimal(".30")
            or self.components["amount"].weight != Decimal(".30")
        ):
            raise ValueError("invalid display score components")
        if self.score is not None:
            # JSON object order is not stable in archived storage.
            with localcontext(_decimal_context()):
                total = sum(
                    (
                        self.components[field].contribution
                        for field in ("change_ratio", "turnover", "amount")
                    ),
                    Decimal(0),
                )
            if self.score != total:
                raise ValueError("inconsistent display score total")
        return self


class TopicDisplay(ArchiveModel):
    sector_id: Identifier
    rule_version: Literal["leader-display-v1"]
    reason: Identifier | None
    coverage: DisplayCoverage
    members: tuple[DisplayMember, ...]

    @model_validator(mode="after")
    def full_pool(self):
        if (
            len({item.security_id for item in self.members}) != len(self.members)
            or any(item.reason != self.reason for item in self.members)
            or (
                self.reason is None
                and (
                    self.coverage.missing
                    or self.coverage.valid < 2
                    or len(self.members) != self.coverage.valid
                )
            )
        ):
            raise ValueError("invalid display pool")
        return self


class LeaderDisplayBlock(ArchiveModel):
    rule_version: Literal["leader-display-v1"]
    topics: tuple[TopicDisplay, ...]

    @model_validator(mode="after")
    def unique_topics(self):
        if len({item.sector_id for item in self.topics}) != len(self.topics):
            raise ValueError("duplicate display topic")
        return self
