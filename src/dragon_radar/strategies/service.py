"""Thin application facade; reads never enqueue, compute or fetch upstream."""

import re

from dragon_radar.strategies.repository import StrategyQuotaExceeded  # noqa: F401


class StrategyService:
    def __init__(self, repository):
        self.repository = repository

    @staticmethod
    def canonical_id(strategy_id):
        match = re.fullmatch(r"builtin_(0[1-9]|[12][0-9]|3[01])", strategy_id)
        return "ST" + match[1] if match else strategy_id

    @staticmethod
    def public_id(strategy_id):
        match = re.fullmatch(r"ST(0[1-9]|[12][0-9]|3[01])", strategy_id)
        return "builtin_" + match[1] if match else strategy_id

    def list_strategies(self, *, owner=None, publication_id=None):
        return self.repository.list_strategies(
            owner=owner, publication_id=publication_id
        )

    def get_config(self, strategy_id, *, revision, owner=None):
        return self.repository.get_config(
            self.canonical_id(strategy_id), revision=revision, owner=owner
        )

    def update_config(self, strategy_id, *, owner, expected_revision, config, key):
        return self.repository.update_config(
            self.canonical_id(strategy_id),
            owner=owner,
            expected_revision=expected_revision,
            config=config,
            key=key,
        )

    def create_custom(
        self, *, owner, name, conditions, key, asset_type="stock", period="day"
    ):
        return self.repository.create_custom(
            owner=owner,
            name=name,
            conditions=conditions,
            key=key,
            asset_type=asset_type,
            period=period,
        )

    def create_from_ai(
        self, *, owner, ai_service, task_id, reviewed_revision, human_confirmed, key
    ):
        return self.repository.create_from_ai(
            owner=owner,
            ai_service=ai_service,
            task_id=task_id,
            reviewed_revision=reviewed_revision,
            human_confirmed=human_confirmed,
            key=key,
        )

    def enqueue(
        self, strategy_id, *, owner, revision, archive_id, key, published=False
    ):
        return self.repository.enqueue(
            self.canonical_id(strategy_id),
            owner=owner,
            revision=revision,
            archive_id=archive_id,
            key=key,
            published=published,
        )

    def enqueue_batch(self, *, owner, selections, archive_id, key, published=False):
        if not isinstance(selections, (tuple, list)) or any(
            not isinstance(s, dict) or set(s) != {"strategy_id", "revision"}
            for s in selections
        ):
            raise ValueError("explicit strategy/revision selection required")
        return self.repository.enqueue_batch(
            owner=owner,
            selections=[
                {**s, "strategy_id": self.canonical_id(s["strategy_id"])}
                for s in selections
            ],
            archive_id=archive_id,
            key=key,
            published=published,
        )

    def enqueue_snapshot(
        self, strategy_id, *, owner, revision, snapshot_id, date, key, published=False
    ):
        return self.repository.enqueue_snapshot(
            self.canonical_id(strategy_id),
            owner=owner,
            revision=revision,
            snapshot_id=snapshot_id,
            date=date,
            key=key,
            published=published,
        )

    def enqueue_batch_snapshot(
        self, *, owner, selections, snapshot_id, date, key, published=False
    ):
        if not isinstance(selections, (tuple, list)) or any(
            not isinstance(s, dict) or set(s) != {"strategy_id", "revision"}
            for s in selections
        ):
            raise ValueError("explicit strategy/revision selection required")
        return self.repository.enqueue_batch_snapshot(
            owner=owner,
            selections=[
                {**s, "strategy_id": self.canonical_id(s["strategy_id"])}
                for s in selections
            ],
            snapshot_id=snapshot_id,
            date=date,
            key=key,
            published=published,
        )

    def get_results(
        self,
        strategy_id,
        *,
        run_id,
        publication_id,
        owner=None,
        page=1,
        page_size=50,
        q=None,
    ):
        return self.repository.get_results(
            self.canonical_id(strategy_id),
            run_id=run_id,
            publication_id=publication_id,
            owner=owner,
            page=page,
            page_size=page_size,
            q=q,
        )

    def factor_detail(self, *, run_id, publication_id, security_id, owner=None):
        return self.repository.factor_detail(
            run_id=run_id,
            publication_id=publication_id,
            security_id=security_id,
            owner=owner,
        )

    def resolve_archive(self, *, snapshot_id, date):
        return self.repository.resolve_archive(snapshot_id=snapshot_id, date=date)

    def resolve_security(self, *, code, run_id, publication_id, owner=None):
        return self.repository.resolve_security(
            code=code, run_id=run_id, publication_id=publication_id, owner=owner
        )
