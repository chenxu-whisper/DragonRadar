"""Transaction-scoped authorization and immutable strategy command archives."""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import (
    DateTime,
    String,
    Uuid,
    and_,
    column,
    func,
    insert,
    or_,
    select,
    table,
    update,
)
from sqlalchemy.exc import IntegrityError

from dragon_radar.domain.models import SourceGrant, UTCDateTime
from dragon_radar.domain.quality import grant_allows_display, grant_allows_storage
from dragon_radar.owner.security import OwnerContext
from dragon_radar.publication.repository import (
    _publication_input_dependency,
    archive_was_withdrawn,
    artifact_was_display_withdrawn,
    source_has_active_withdrawal,
)
from dragon_radar.publication.tables import source_dependencies
from dragon_radar.storage.models import source_grants
from dragon_radar.storage.repository import (
    Conflict,
    Forbidden,
    NotFound,
    Repository,
    _identifier,
)
from dragon_radar.strategies import STRATEGY_RULE_VERSION
from dragon_radar.strategies.catalog import (
    STRATEGIES,
    get_strategy,
    validate_parameters,
)
from dragon_radar.strategies.conditions import ConditionSet
from dragon_radar.strategies.inputs import (
    SourcePermission,
    StrategyInputs,
    assemble_inputs,
)
from dragon_radar.strategies.models import (
    FiniteDecimal,
    Identifier,
    RunIdentity,
    StrategyResult,
    validate_candles,
)
from dragon_radar.strategies.tables import (
    strategy_commands as commands,
)
from dragon_radar.strategies.tables import (
    strategy_definitions as definitions,
)
from dragon_radar.strategies.tables import (
    strategy_input_archives as archives,
)
from dragon_radar.strategies.tables import (
    strategy_results as outcomes,
)
from dragon_radar.strategies.tables import (
    strategy_runs as runs,
)

COMPUTE_VERSION = "strategy-engine-v1"
MAX_POOL = 5000
MAX_BATCH = 31
MAX_PENDING = 64
_time = TypeAdapter(UTCDateTime)
_publications = table(
    "publications",
    column("id", Uuid),
    column("status", String),
    column("market_snapshot_id", Uuid),
    column("topic_snapshot_id", Uuid),
    column("published_at", DateTime(timezone=True)),
)
_FACT_FIELDS = {
    "security_states": "security",
    "candles": "candles",
    "financial_facts": "financial",
    "financial_periods": "financial",
    "valuations": "valuations",
    "flows": "flows",
    "events": "events",
    "roles": "roles",
    "topics": "topics",
    "auctions": "auctions",
    "emotions": "emotions",
}


class StrategyQuotaExceeded(Exception):
    pass


class ArchivedResult(StrategyResult):
    strategy_id: Identifier
    code: str | None = None
    name: str | None = None
    close: FiniteDecimal | None = None
    change_pct: FiniteDecimal | None = None
    amount: FiniteDecimal | None = None
    turnover: FiniteDecimal | None = None
    factor_snapshot: dict | None = None


def json_value(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    return value


def digest(value):
    return hashlib.sha256(
        json.dumps(
            json_value(value), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def utc(value):
    return _time.validate_python(value)


def stored_time(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def bounded(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be {low}..{high}")
    return value


def configuration(strategy_id, kind, config):
    if not isinstance(config, dict) or type(config.get("enabled")) is not bool:
        raise ValueError("config requires enabled boolean")
    key = "parameters" if kind == "builtin" else "conditions"
    if set(config) - {"enabled", key, "asset_type", "period"} or key not in config:
        raise ValueError("config has unsupported fields")
    asset = config.get("asset_type", "stock")
    period = config.get("period", "day")
    if asset not in ("stock", "etf") or period not in ("day", "minute"):
        raise ValueError("invalid strategy asset_type or period")
    if kind == "builtin":
        scope = "M" if period == "minute" else "E" if asset == "etf" else "D"
        if scope not in get_strategy(strategy_id).scopes:
            raise ValueError("strategy scope does not support selected asset/period")
        value = json_value(dict(validate_parameters(strategy_id, config[key])))
    else:
        value = ConditionSet.model_validate_json(json.dumps(config[key])).model_dump(
            mode="json"
        )
    return {
        "enabled": config["enabled"],
        key: value,
        "asset_type": asset,
        "period": period,
    }


class StrategyRepository:
    def __init__(
        self, database, *, clock=None, owner_repository=None, market_repository=None
    ):
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))
        self.owners = owner_repository
        self.market = market_repository or Repository(database, clock=self.clock)

    def now(self):
        return utc(self.clock())

    def _lock(self, conn, key):
        if conn.dialect.name == "postgresql":
            self.market._lock(conn, "strategy:" + key)

    def _owner(self, conn, owner, *, write=False):
        if not isinstance(owner, OwnerContext) or self.owners is None:
            raise Forbidden("Owner authorization required")
        if write and not owner.csrf:
            raise Forbidden("Owner CSRF authorization required")
        return _identifier(str(owner.authorize(conn, self.owners).owner_id))

    def _current_grant(self, conn, source_id):
        if conn.dialect.name == "postgresql":
            return self.market._source(conn, source_id)
        row = conn.scalar(
            select(source_grants.c.grant).where(source_grants.c.source_id == source_id)
        )
        if row is None:
            raise Forbidden("Source permission unavailable")
        return SourceGrant.model_validate(row)

    def _rights(self, conn, grants, *, cutoff, public=False, storage=False):
        current = {}
        for source in sorted(grants):
            grant = self._current_grant(conn, source)
            if source_has_active_withdrawal(conn, source):
                raise Forbidden("Strategy source was withdrawn")
            archived = SourceGrant.model_validate(grants[source])
            for candidate in (grant, archived):
                for at in (self.now(), cutoff):
                    if not grant_allows_display(candidate, source_id=source, now=at):
                        raise Forbidden("Strategy source permission unavailable")
                    if storage and not grant_allows_storage(
                        candidate, source_id=source, now=at
                    ):
                        raise Forbidden("Strategy source storage unavailable")
                if public and not candidate.sharing:
                    raise Forbidden("Strategy source sharing unavailable")
            # A new unrelated license cannot silently relicense archived facts.
            if grant.reference != archived.reference:
                raise Forbidden("Strategy source license changed")
            current[source] = grant
        return current

    def _publication(self, conn, identity, *, lock=False):
        try:
            pub_id = UUID(identity["publication_id"])
        except (TypeError, ValueError):
            raise NotFound("Strategy publication unavailable") from None
        query = select(_publications).where(_publications.c.id == pub_id)
        row = (
            conn.execute(query.with_for_update(read=True) if lock else query)
            .mappings()
            .first()
        )
        if (
            row is None
            or row["status"] != "published"
            or any(
                str(row[name]) != identity[name]
                for name in ("market_snapshot_id", "topic_snapshot_id")
            )
        ):
            raise NotFound("Strategy publication unavailable")
        if row["published_at"] is None or stored_time(row["published_at"]) > self.now():
            raise NotFound("Strategy publication unavailable")
        dependencies = (
            conn.execute(
                select(
                    source_dependencies.c.source_id,
                    source_dependencies.c.archive_type,
                    source_dependencies.c.archive_id,
                ).where(
                    source_dependencies.c.publication_id == pub_id,
                    _publication_input_dependency(),
                )
            )
            .mappings()
            .all()
        )
        if not dependencies:
            raise Forbidden("Strategy publication dependencies unavailable")
        for dependency in dependencies:
            arguments = (
                conn,
                dependency["source_id"],
                dependency["archive_type"],
                dependency["archive_id"],
            )
            if archive_was_withdrawn(*arguments) or artifact_was_display_withdrawn(
                *arguments
            ):
                raise Forbidden("Strategy publication inputs were withdrawn")
        return {d["source_id"] for d in dependencies}

    def _archive(self, conn, archive_id, *, public=False, storage=False):
        row = (
            conn.execute(select(archives).where(archives.c.archive_id == archive_id))
            .mappings()
            .first()
        )
        if row is None:
            raise NotFound("Strategy inputs unavailable")
        self._rights(
            conn,
            row["grants"],
            cutoff=utc(row["identity"]["cutoff"]),
            public=public,
            storage=storage,
        )
        sources = self._publication(conn, row["identity"], lock=True)
        if sources - set(row["grants"]):
            raise Forbidden("Strategy publication dependencies changed")
        return row

    def _replay(self, conn, principal, key, payload):
        _identifier(key)
        self._lock(conn, "command:" + principal + ":" + key)
        row = (
            conn.execute(
                select(commands).where(
                    commands.c.principal == principal, commands.c.idempotency_key == key
                )
            )
            .mappings()
            .first()
        )
        if row:
            if row["payload_hash"] != digest(payload):
                raise Conflict("Idempotency key belongs to another input")
            return row["response"]
        return None

    def _record_command(self, conn, principal, key, payload, response):
        conn.execute(
            insert(commands).values(
                principal=principal,
                idempotency_key=key,
                payload_hash=digest(payload),
                response=json_value(response),
                created_at=self.now(),
            )
        )

    def seed_builtins(self):
        count = 0
        with self.database.engine.begin() as conn:
            self._lock(conn, "definitions")
            for item in STRATEGIES:
                if conn.scalar(
                    select(definitions.c.revision)
                    .where(definitions.c.strategy_id == item.strategy_id)
                    .limit(1)
                ):
                    continue
                config = configuration(
                    item.strategy_id, "builtin", {"enabled": True, "parameters": {}}
                )
                self._insert_definition(
                    conn, item.strategy_id, 1, "", "builtin", item.name, config
                )
                count += 1
        return count

    def _insert_definition(
        self, conn, strategy_id, revision, owner_id, kind, name, config, origin=None
    ):
        row = dict(
            strategy_id=strategy_id,
            revision=revision,
            owner_id=owner_id,
            kind=kind,
            name=name,
            enabled=config["enabled"],
            config=config,
            config_hash=digest(config),
            rule_version=STRATEGY_RULE_VERSION,
            compute_version=COMPUTE_VERSION,
            origin=origin,
            created_at=self.now(),
        )
        conn.execute(insert(definitions).values(**row))
        return self._definition_json(row)

    @staticmethod
    def _definition_json(row):
        return json_value({k: v for k, v in row.items() if k != "owner_id"})

    def _definition(self, conn, strategy_id, revision, principal):
        bounded(revision, 1, 1000000, "revision")
        visibility = definitions.c.kind == "builtin"
        if principal:
            visibility = or_(visibility, definitions.c.owner_id == principal)
        row = (
            conn.execute(
                select(definitions).where(
                    definitions.c.strategy_id == strategy_id,
                    definitions.c.revision == revision,
                    visibility,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise NotFound("Strategy unavailable")
        return row

    def get_config(self, strategy_id, *, revision, owner=None):
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner) if owner is not None else None
            return self._definition_json(
                self._definition(conn, strategy_id, revision, principal)
            )

    def create_custom(
        self, *, owner, name, conditions, key, asset_type="stock", period="day"
    ):
        with self.database.engine.begin() as conn:
            return self.create_custom_in_transaction(
                conn,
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
        from dragon_radar.strategies.ai import confirmed_strategy_definition

        with self.database.engine.begin() as conn:
            self._owner(conn, owner, write=True)
            confirmed = confirmed_strategy_definition(
                ai_service,
                conn,
                owner.token,
                task_id,
                reviewed_revision=reviewed_revision,
                human_confirmed=human_confirmed,
            )
            return self.create_custom_in_transaction(
                conn,
                owner=owner,
                name=confirmed["name"],
                conditions=confirmed["factor_conditions_json"],
                key=key,
                asset_type=confirmed["asset_type"],
                period="day",
                kind="ai_generated",
                confirmation={"task_id": str(task_id), "revision": reviewed_revision},
            )

    def create_custom_in_transaction(
        self,
        connection,
        *,
        owner,
        name,
        conditions,
        key,
        kind="custom",
        confirmation=None,
        asset_type="stock",
        period="day",
    ):
        """Parent must verify/lock accepted AI review on this same connection."""
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200:
            raise ValueError("name must contain 1..200 characters")
        if kind not in ("custom", "ai_generated") or (
            (kind == "ai_generated") != (confirmation is not None)
        ):
            raise ValueError("AI origin requires confirmed task identity")
        if confirmation is not None:
            if not isinstance(confirmation, dict) or set(confirmation) != {
                "task_id",
                "revision",
            }:
                raise ValueError("confirmed task/revision required")
            _identifier(confirmation["task_id"])
            bounded(confirmation["revision"], 1, 1000000, "confirmed revision")
        config = configuration(
            "custom",
            "custom",
            {
                "enabled": False,
                "conditions": conditions,
                "asset_type": asset_type,
                "period": period,
            },
        )
        payload = ["create", name, config, kind, confirmation]
        principal = self._owner(connection, owner, write=True)
        replay = self._replay(connection, principal, key, payload)
        if replay is not None:
            return replay
        row = self._insert_definition(
            connection,
            "CUSTOM-" + uuid4().hex,
            1,
            principal,
            kind,
            name.strip(),
            config,
            origin=confirmation,
        )
        self._record_command(connection, principal, key, payload, row)
        return row

    def update_config(self, strategy_id, *, owner, expected_revision, config, key):
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner, write=True)
            self._lock(conn, "definition:" + strategy_id)
            old = self._definition(conn, strategy_id, expected_revision, principal)
            if isinstance(config, dict):
                config = {
                    "asset_type": old["config"]["asset_type"],
                    "period": old["config"]["period"],
                    **config,
                }
            config = configuration(strategy_id, old["kind"], config)
            payload = ["update", strategy_id, expected_revision, config]
            replay = self._replay(conn, principal, key, payload)
            if replay is not None:
                return replay
            latest = conn.scalar(
                select(func.max(definitions.c.revision)).where(
                    definitions.c.strategy_id == strategy_id
                )
            )
            if latest != expected_revision:
                raise Conflict("Strategy revision changed")
            row = self._insert_definition(
                conn,
                strategy_id,
                latest + 1,
                old["owner_id"],
                old["kind"],
                old["name"],
                config,
                origin=old["origin"],
            )
            self._record_command(conn, principal, key, payload, row)
            return row

    def ingest_inputs(self, bundles, *, key):
        if not isinstance(bundles, (tuple, list)) or not 1 <= len(bundles) <= MAX_POOL:
            raise ValueError("input pool must contain 1..5000 securities")
        bundles = tuple(
            StrategyInputs.model_validate_json(
                b.model_dump_json() if isinstance(b, StrategyInputs) else json.dumps(b)
            )
            for b in bundles
        )
        identity = bundles[0].identity.model_dump(mode="json")
        pool = bundles[0].pool_security_ids
        if set(pool) != {b.security_id for b in bundles} or len(pool) != len(bundles):
            raise ValueError("archive must contain the complete unique pool")
        if any(
            b.identity != bundles[0].identity
            or b.pool_security_ids != pool
            or b.calendar.model_dump(exclude={"exchange"})
            != bundles[0].calendar.model_dump(exclude={"exchange"})
            for b in bundles
        ):
            raise ValueError("archive pool identity differs")
        if utc(identity["cutoff"]) > self.now():
            raise ValueError("future archive cutoff")
        if any(len(b.candles) > 1000 for b in bundles):
            raise ValueError("archive candle budget exceeded")
        payload = [b.model_dump(mode="json") for b in bundles]
        if len(json.dumps(payload)) > 64 * 1024 * 1024:
            raise ValueError("archive byte budget exceeded")
        with self.database.engine.begin() as conn:
            publication_sources = self._publication(conn, identity)
            manifest_sources = {m.source_id for b in bundles for m in b.datasets}
            if not manifest_sources:
                raise ValueError("archive source manifests required")
            source_ids = manifest_sources | publication_sources
            grants = {
                s: self._current_grant(conn, s).model_dump(mode="json")
                for s in sorted(source_ids)
            }
            current = self._rights(
                conn, grants, cutoff=utc(identity["cutoff"]), storage=True
            )
            self._publication(conn, identity, lock=True)
            for b in bundles:
                self._validate_bundle(b, current)
            # Submitted clock and permission booleans are not authority or identity.
            canonical = []
            permissions = self._permissions(bundles, current)
            for b in sorted(bundles, key=lambda item: item.security_id):
                data = b.model_dump(mode="json")
                data["grants"] = permissions
                data["clock"] = self.now().isoformat()
                canonical.append(data)
            payload_hash = digest(payload)
            command_payload = ["ingest", payload_hash]
            replay = self._replay(conn, "__operator__", key, command_payload)
            if replay is not None:
                self._archive(conn, replay["archive_id"], storage=True)
                return replay["archive_id"]
            archive_id = payload_hash
            if not conn.scalar(
                select(archives.c.archive_id).where(archives.c.archive_id == archive_id)
            ):
                conn.execute(
                    insert(archives).values(
                        archive_id=archive_id,
                        payload_hash=payload_hash,
                        publication_id=identity["publication_id"],
                        identity=identity,
                        bundles=canonical,
                        grants=grants,
                        created_at=self.now(),
                    )
                )
            self._record_command(
                conn, "__operator__", key, command_payload, {"archive_id": archive_id}
            )
            return archive_id

    @staticmethod
    def _permissions(bundles, grants):
        if isinstance(bundles, StrategyInputs):
            bundles = (bundles,)
        return [
            SourcePermission(
                grant_id=g.reference,
                source_id=source,
                kinds=tuple(
                    sorted(
                        {
                            m.kind
                            for bundle in bundles
                            for m in bundle.datasets
                            if m.source_id == source
                        }
                    )
                ),
                approved=g.approved,
                local_storage=g.local_storage,
                compute=g.local_storage and g.local_display,
                starts_at=g.starts_at,
                expires_at=g.expires_at,
            ).model_dump(mode="json")
            for source, g in sorted(grants.items())
        ]

    @staticmethod
    def _validate_bundle(bundle, grants):
        identity = bundle.identity
        manifests = {}
        for m in bundle.datasets:
            if any(
                getattr(m, name) != getattr(identity, name)
                for name in (
                    "publication_id",
                    "market_snapshot_id",
                    "topic_snapshot_id",
                )
            ):
                raise ValueError("source manifest identity mismatch")
            if m.available_at > identity.cutoff:
                raise ValueError("source manifest exceeds cutoff")
            manifests[(m.kind, m.source_id, m.source_version)] = m
        for g in bundle.grants:
            if g.source_id not in grants or g.grant_id != grants[g.source_id].reference:
                raise Forbidden("Asserted source grant identity unavailable")
        for field, kind in _FACT_FIELDS.items():
            for fact in getattr(bundle, field):
                if (kind, fact.source_id, fact.source_version) not in manifests:
                    raise ValueError("fact not bound to source manifest")
                if hasattr(fact, "source_grant_id") and (
                    fact.source_grant_id != grants[fact.source_id].reference
                ):
                    raise Forbidden("Fact source grant identity unavailable")
                if (
                    hasattr(fact, "security_id")
                    and fact.security_id != bundle.security_id
                ):
                    raise ValueError("fact security differs from bundle security")
                if hasattr(fact, "role_rule_version") and (
                    fact.role_rule_version != identity.role_rule_version
                ):
                    raise ValueError("role rule identity mismatch")
                if hasattr(fact, "publication_id") and any(
                    getattr(fact, name) != getattr(identity, name)
                    for name in (
                        "publication_id",
                        "market_snapshot_id",
                        "topic_snapshot_id",
                    )
                ):
                    raise ValueError("fact publication identity mismatch")

    @staticmethod
    def _selected_bundles(archive, config, *, allow_empty=False):
        selected = []
        for bundle in archive["bundles"]:
            timeframe = "minute" if config["period"] == "minute" else "daily"
            if bundle["calendar"]["timeframe"] != timeframe:
                continue
            prepared = assemble_inputs(
                StrategyInputs.model_validate_json(json.dumps(bundle))
            )
            # Only canonical, complete directory evidence can exclude a member.
            if (
                "security" in dict(prepared.problems)
                or prepared.security is None
                or prepared.security.security_type in (None, config["asset_type"])
            ):
                selected.append(bundle)
        if not selected and not allow_empty:
            raise ValueError("input archive has no selected asset/period pool")
        return selected

    def enqueue(
        self, strategy_id, *, owner, revision, archive_id, key, published=False
    ):
        result = self._enqueue(
            owner=owner,
            selections=[{"strategy_id": strategy_id, "revision": revision}],
            archive_id=archive_id,
            key=key,
            published=published,
            batch=False,
        )
        return result["runs"][0]

    def enqueue_batch(self, *, owner, selections, archive_id, key, published=False):
        return self._enqueue(
            owner=owner,
            selections=selections,
            archive_id=archive_id,
            key=key,
            published=published,
            batch=True,
        )

    def enqueue_snapshot(
        self, strategy_id, *, owner, revision, snapshot_id, date, key, published=False
    ):
        return self._enqueue(
            owner=owner,
            selections=[{"strategy_id": strategy_id, "revision": revision}],
            archive_id=None,
            snapshot_request={"snapshot_id": snapshot_id, "date": date},
            key=key,
            published=published,
            batch=False,
        )["runs"][0]

    def enqueue_batch_snapshot(
        self, *, owner, selections, snapshot_id, date, key, published=False
    ):
        return self._enqueue(
            owner=owner,
            selections=selections,
            archive_id=None,
            snapshot_request={"snapshot_id": snapshot_id, "date": date},
            key=key,
            published=published,
            batch=True,
        )

    def _enqueue(
        self,
        *,
        owner,
        selections,
        archive_id,
        key,
        published,
        batch,
        snapshot_request=None,
    ):
        if type(published) is not bool:
            raise ValueError("published must be boolean")
        if not isinstance(selections, (list, tuple)) or not (
            1 <= len(selections) <= MAX_BATCH
        ):
            raise ValueError("batch must contain 1..31 revisions")
        if any(
            not isinstance(s, dict) or set(s) != {"strategy_id", "revision"}
            for s in selections
        ):
            raise ValueError("explicit strategy/revision selection required")
        if len({s["strategy_id"] for s in selections}) != len(selections):
            raise ValueError("duplicate strategy selection")
        payload = [
            "batch" if batch else "run",
            selections,
            snapshot_request if snapshot_request is not None else archive_id,
            published,
        ]
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner, write=True)
            self._lock(conn, "queue:" + principal)
            replay = self._replay(conn, principal, key, payload)
            if replay is not None:
                for submission in replay["runs"]:
                    original = (
                        conn.execute(
                            select(runs).where(
                                runs.c.run_id == submission["run_id"],
                                runs.c.owner_id == principal,
                            )
                        )
                        .mappings()
                        .one()
                    )
                    self._archive(
                        conn,
                        original["archive_id"],
                        public=original["published"],
                        storage=True,
                    )
                return self._submission(conn, replay)
            selected = [
                self._definition(conn, s["strategy_id"], s["revision"], principal)
                for s in selections
            ]
            if published and any(s["kind"] != "builtin" for s in selected):
                raise Forbidden("Only builtin runs can be published")
            if any(not s["enabled"] for s in selected):
                raise ValueError("disabled strategy cannot run")
            bound_archives = []
            by_scope = {}
            for definition in selected:
                config = definition["config"]
                scope = (config["period"], config["asset_type"])
                if snapshot_request is not None:
                    if scope not in by_scope:
                        resolved = self._resolve_archive(
                            conn, **snapshot_request, config=config, public=published
                        )
                        by_scope[scope] = self._archive(
                            conn, resolved, public=published, storage=True
                        )
                    archive = by_scope[scope]
                else:
                    if archive_id not in by_scope:
                        by_scope[archive_id] = self._archive(
                            conn, archive_id, public=published, storage=True
                        )
                    archive = by_scope[archive_id]
                bound_archives.append(archive)
            pools = [
                self._selected_bundles(archive, definition["config"])
                for definition, archive in zip(selected, bound_archives, strict=True)
            ]
            pending = conn.scalar(
                select(func.count())
                .select_from(runs)
                .where(
                    runs.c.owner_id == principal,
                    runs.c.state.in_(("pending", "running")),
                )
            )
            if pending + len(selected) > MAX_PENDING:
                raise StrategyQuotaExceeded("Strategy queue capacity exceeded")
            batch_id = str(uuid4()) if batch else None
            response = {"batch_id": batch_id, "runs": []}
            for definition, archive, pool in zip(
                selected, bound_archives, pools, strict=True
            ):
                run_id = str(uuid4())
                identity = {
                    **archive["identity"],
                    "definition_revision": definition["revision"],
                    "config_hash": definition["config_hash"],
                    "strategy_rule_version": definition["rule_version"],
                    "compute_version": definition["compute_version"],
                }
                conn.execute(
                    insert(runs).values(
                        run_id=run_id,
                        strategy_id=definition["strategy_id"],
                        revision=definition["revision"],
                        owner_id=principal,
                        published=published,
                        archive_id=archive["archive_id"],
                        batch_id=batch_id,
                        publication_id=identity["publication_id"],
                        identity=identity,
                        config=definition["config"],
                        kind=definition["kind"],
                        expected_count=len(pool),
                        state="pending",
                        created_at=self.now(),
                        deadline_at=self.now() + timedelta(minutes=15),
                        attempts=0,
                    )
                )
                response["runs"].append(
                    dict(
                        run_id=run_id,
                        strategy_id=definition["strategy_id"],
                        revision=definition["revision"],
                        state="pending",
                    )
                )
            self._record_command(conn, principal, key, payload, response)
            return response

    @staticmethod
    def _submission(conn, response):
        return {
            **response,
            "runs": [
                {
                    **r,
                    "state": conn.scalar(
                        select(runs.c.state).where(runs.c.run_id == r["run_id"])
                    ),
                }
                for r in response["runs"]
            ],
        }

    def _visible_run(self, conn, run_id, publication_id, principal, strategy_id=None):
        scope = and_(
            runs.c.published.is_(True),
            runs.c.kind == "builtin",
            runs.c.state == "succeeded",
        )
        if principal:
            scope = or_(scope, runs.c.owner_id == principal)
        query = select(runs).where(
            runs.c.run_id == run_id, runs.c.publication_id == publication_id, scope
        )
        if strategy_id is not None:
            query = query.where(runs.c.strategy_id == strategy_id)
        row = conn.execute(query).mappings().first()
        if row is None:
            raise NotFound("Strategy run unavailable")
        try:
            self._archive(conn, row["archive_id"], public=principal != row["owner_id"])
        except (Forbidden, NotFound):
            raise NotFound("Strategy run unavailable") from None
        return row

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
        bounded(page, 1, 100000, "page")
        bounded(page_size, 1, 50, "page_size")
        if q is not None and (not isinstance(q, str) or len(q) > 100):
            raise ValueError("query must contain at most 100 characters")
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner) if owner is not None else None
            row = self._visible_run(
                conn, run_id, publication_id, principal, strategy_id
            )
            result = {
                k: json_value(row[k])
                for k in (
                    "run_id",
                    "strategy_id",
                    "revision",
                    "publication_id",
                    "state",
                    "failure_reason",
                    "identity",
                )
            }
            result.update(results=None, total=None, page=page, page_size=page_size)
            result["coverage"] = None
            if row["state"] == "succeeded":
                where = (outcomes.c.run_id == run_id, outcomes.c.status == "hit")
                if q:
                    where += (
                        or_(
                            outcomes.c.payload["code"]
                            .as_string()
                            .contains(q, autoescape=True),
                            outcomes.c.payload["name"]
                            .as_string()
                            .contains(q, autoescape=True),
                        ),
                    )
                result["total"] = conn.scalar(
                    select(func.count()).select_from(outcomes).where(*where)
                )
                result["results"] = list(
                    conn.scalars(
                        select(outcomes.c.payload)
                        .where(*where)
                        .order_by(outcomes.c.ordinal, outcomes.c.security_id)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
                statuses = dict(
                    conn.execute(
                        select(outcomes.c.status, func.count())
                        .where(outcomes.c.run_id == run_id)
                        .group_by(outcomes.c.status)
                    ).all()
                )
                result["coverage"] = {
                    "expected": row["expected_count"],
                    **{
                        s: statuses.get(s, 0)
                        for s in ("hit", "miss", "input_unavailable", "not_applicable")
                    },
                }
            return result

    def factor_detail(self, *, run_id, publication_id, security_id, owner=None):
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner) if owner is not None else None
            row = self._visible_run(conn, run_id, publication_id, principal)
            if row["state"] != "succeeded":
                raise NotFound("Strategy result unavailable")
            result = conn.scalar(
                select(outcomes.c.payload).where(
                    outcomes.c.run_id == run_id, outcomes.c.security_id == security_id
                )
            )
            if result is None:
                raise NotFound("Strategy result unavailable")
            archive = self._archive(
                conn, row["archive_id"], public=principal != row["owner_id"]
            )
            return {
                **result,
                "display_trend": self._factor_trend(row, archive, security_id),
            }

    @staticmethod
    def _factor_trend(run, archive, security_id):
        """Project raw closes only; never assemble inputs or evaluate indicators."""
        unavailable = {
            "status": "input_unavailable",
            "reason": "frozen_candles_unavailable",
        }
        try:
            matches = [b for b in archive["bundles"] if b["security_id"] == security_id]
            if len(matches) != 1:
                return unavailable
            bundle = StrategyInputs.model_validate_json(json.dumps(matches[0]))
            identity = RunIdentity.model_validate_json(json.dumps(run["identity"]))
            # Definition/config/compute versions are frozen separately on the run.
            for key in (
                "publication_id",
                "market_snapshot_id",
                "topic_snapshot_id",
                "role_rule_version",
                "cutoff",
                "pool_version",
                "calendar_version",
                "adjustment_version",
            ):
                if (
                    getattr(bundle.identity, key) != getattr(identity, key)
                    or bundle.identity.model_dump(mode="json")[key]
                    != archive["identity"][key]
                ):
                    return unavailable
            if (
                identity.publication_id != run["publication_id"]
                or identity.publication_id != archive["publication_id"]
                or identity.cutoff.date() > bundle.calendar.trade_date
            ):
                return unavailable
            ends = tuple(t for t in bundle.calendar.end_times if t <= identity.cutoff)
            bars = tuple(b for b in bundle.candles if b.end_at <= identity.cutoff)
            if not 2 <= len(bars) <= 1000:
                return unavailable
            validate_candles(bars, identity, ends)
            if (
                bars[0].security_id != security_id
                or bars[0].timeframe != bundle.calendar.timeframe
                or len(bars[0].currency) != 3
                or not bars[0].currency.isascii()
                or not bars[0].currency.isalpha()
                or not bars[0].currency.isupper()
            ):
                return unavailable
            manifests = {
                (m.source_id, m.source_version)
                for m in bundle.datasets
                if m.kind == "candles"
                and m.complete
                and m.available_at <= identity.cutoff
                and all(
                    getattr(m, key) == getattr(identity, key)
                    for key in (
                        "publication_id",
                        "market_snapshot_id",
                        "topic_snapshot_id",
                    )
                )
            }
            if any(
                (b.source_id, b.source_version) not in manifests
                or b.source_id not in archive["grants"]
                for b in bars
            ):
                return unavailable
            candles = [
                {"end_at": b.end_at.isoformat(), "close": format(b.close, "f")}
                for b in bars
            ]
            if any(len(b["close"]) > 100 for b in candles):
                return unavailable
            return {
                "status": "available",
                "run_id": run["run_id"],
                "publication_id": run["publication_id"],
                "security_id": security_id,
                "cutoff": identity.cutoff.isoformat(),
                "price_basis": "raw",
                "currency": bars[0].currency,
                "candles": candles,
            }
        except (ValueError, TypeError, KeyError, ArithmeticError):
            return unavailable

    def resolve_archive(self, *, snapshot_id, date):
        with self.database.engine.begin() as conn:
            return self._resolve_archive(conn, snapshot_id=snapshot_id, date=date)

    def _resolve_archive(self, conn, *, snapshot_id, date, config=None, public=False):
        from datetime import date as date_type

        requested = date_type.fromisoformat(date) if isinstance(date, str) else date
        if not isinstance(requested, date_type):
            raise ValueError("date must be ISO date")
        candidates = conn.execute(
            select(archives)
            .where(archives.c.publication_id == snapshot_id)
            .order_by(archives.c.created_at.desc(), archives.c.archive_id.desc())
        ).mappings()
        found_publication = found_date = False
        for row in candidates:
            found_publication = True
            if any(
                b["calendar"]["trade_date"] != requested.isoformat()
                for b in row["bundles"]
            ):
                continue
            found_date = True
            if config is not None and not self._selected_bundles(
                row, config, allow_empty=True
            ):
                continue
            self._archive(conn, row["archive_id"], public=public, storage=True)
            return row["archive_id"]
        if found_publication and not found_date:
            raise ValueError("date differs from archived publication")
        raise NotFound("Strategy inputs unavailable for requested asset/period")

    def resolve_security(self, *, code, run_id, publication_id, owner=None):
        if not isinstance(code, str) or not code:
            raise ValueError("exact security code required")
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner) if owner is not None else None
            row = self._visible_run(conn, run_id, publication_id, principal)
            archive = self._archive(conn, row["archive_id"], public=principal is None)
            matches = set()
            for bundle in archive["bundles"]:
                target = bundle["calendar"]["trade_date"]
                visible = [
                    state
                    for state in bundle["security_states"]
                    if state["effective_from"] <= target
                    and (
                        state.get("effective_to") is None
                        or target < state["effective_to"]
                    )
                    and utc(state["available_at"]) <= utc(row["identity"]["cutoff"])
                ]
                if not visible:
                    continue
                newest = max(utc(state["available_at"]) for state in visible)
                codes = {
                    state.get("code")
                    for state in visible
                    if utc(state["available_at"]) == newest
                }
                if code in codes:
                    if len(codes) != 1:
                        raise ValueError("ambiguous archived security code")
                    matches.add(bundle["security_id"])
            if len(matches) != 1:
                raise ValueError(
                    "security code unknown or ambiguous in archived catalog"
                )
            return next(iter(matches))

    def list_strategies(self, *, owner=None, publication_id=None):
        with self.database.engine.begin() as conn:
            principal = self._owner(conn, owner) if owner is not None else None
            visible = definitions.c.kind == "builtin"
            if principal:
                visible = or_(visible, definitions.c.owner_id == principal)
            latest = (
                select(
                    definitions.c.strategy_id,
                    func.max(definitions.c.revision).label("revision"),
                )
                .where(visible)
                .group_by(definitions.c.strategy_id)
                .subquery()
            )
            rows = (
                conn.execute(
                    select(definitions)
                    .join(
                        latest,
                        and_(
                            definitions.c.strategy_id == latest.c.strategy_id,
                            definitions.c.revision == latest.c.revision,
                        ),
                    )
                    .order_by(
                        (definitions.c.kind != "builtin"), definitions.c.strategy_id
                    )
                )
                .mappings()
                .all()
            )
            items = []
            for definition in rows:
                item = self._definition_json(definition)
                item["latest_run"] = None
                scope = and_(
                    runs.c.published.is_(True),
                    runs.c.kind == "builtin",
                    runs.c.state == "succeeded",
                )
                if principal:
                    scope = or_(scope, runs.c.owner_id == principal)
                query = select(runs).where(
                    runs.c.strategy_id == definition["strategy_id"], scope
                )
                if publication_id is not None:
                    query = query.where(runs.c.publication_id == publication_id)
                candidate = (
                    conn.execute(
                        query.order_by(
                            runs.c.created_at.desc(), runs.c.run_id.desc()
                        ).limit(1)
                    )
                    .mappings()
                    .first()
                )
                if candidate:
                    try:
                        self._visible_run(
                            conn,
                            candidate["run_id"],
                            candidate["publication_id"],
                            principal,
                        )
                    except NotFound:
                        pass
                    else:
                        item["latest_run"] = json_value(
                            {
                                k: candidate[k]
                                for k in (
                                    "run_id",
                                    "publication_id",
                                    "state",
                                    "revision",
                                    "created_at",
                                    "failure_reason",
                                    "finished_at",
                                )
                            }
                        )
                        item["latest_run"]["duration_ms"] = (
                            max(
                                0,
                                int(
                                    (
                                        stored_time(candidate["finished_at"])
                                        - stored_time(candidate["started_at"])
                                    ).total_seconds()
                                    * 1000
                                ),
                            )
                            if candidate["started_at"] and candidate["finished_at"]
                            else None
                        )
                        item["latest_run"]["hit_count"] = (
                            conn.scalar(
                                select(func.count())
                                .select_from(outcomes)
                                .where(
                                    outcomes.c.run_id == candidate["run_id"],
                                    outcomes.c.status == "hit",
                                )
                            )
                            if candidate["state"] == "succeeded"
                            else None
                        )
                items.append(item)
            return {"items": items, "total": len(items)}

    def claim(self, *, worker_id, lease_seconds=60):
        _identifier(worker_id)
        bounded(lease_seconds, 1, 300, "lease_seconds")
        with self.database.engine.begin() as conn:
            now = self.now()
            # A claim handles at most 65 stale rows; bounded even with a dead queue.
            eligible = or_(
                runs.c.state == "pending",
                and_(runs.c.state == "running", runs.c.lease_until <= now),
            )
            candidates = (
                conn.execute(
                    select(runs)
                    .where(eligible)
                    .order_by(runs.c.created_at, runs.c.run_id)
                    .limit(65)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for row in candidates:
                if stored_time(row["deadline_at"]) <= now or row["attempts"] >= 3:
                    self._finish_failed(conn, row["run_id"], "execution_timeout", now)
                    continue
                token = str(uuid4())
                changed = conn.execute(
                    update(runs)
                    .where(
                        runs.c.run_id == row["run_id"],
                        eligible,
                        runs.c.attempts == row["attempts"],
                    )
                    .values(
                        state="running",
                        started_at=now,
                        worker_id=worker_id,
                        lease_token=token,
                        lease_until=now + timedelta(seconds=lease_seconds),
                        attempts=row["attempts"] + 1,
                    )
                )
                if changed.rowcount:
                    return {
                        **dict(row),
                        "state": "running",
                        "lease_token": token,
                        "lease_until": now + timedelta(seconds=lease_seconds),
                    }
            return None

    def _claim_row(self, conn, run_id, token):
        row = (
            conn.execute(
                select(runs)
                .where(
                    runs.c.run_id == run_id,
                    runs.c.state == "running",
                    runs.c.lease_token == token,
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if (
            row is None
            or stored_time(row["lease_until"]) <= self.now()
            or (stored_time(row["deadline_at"]) <= self.now())
        ):
            raise Conflict("Strategy lease expired or superseded")
        return row

    def load_claim(self, run_id, lease_token):
        with self.database.engine.begin() as conn:
            row = self._claim_row(conn, run_id, lease_token)
            archive = self._archive(
                conn, row["archive_id"], public=row["published"], storage=True
            )
            grants = self._rights(
                conn,
                archive["grants"],
                cutoff=utc(row["identity"]["cutoff"]),
                public=row["published"],
                storage=True,
            )
            bundles = []
            operation_time = self.now().isoformat()
            selected = self._selected_bundles(archive, row["config"])
            pool_ids = [b["security_id"] for b in selected]
            original_pool = tuple(
                StrategyInputs.model_validate_json(json.dumps(b)) for b in selected
            )
            permissions = self._permissions(original_pool, grants)
            for data in selected:
                bundles.append(
                    StrategyInputs.model_validate_json(
                        json.dumps(
                            {
                                **data,
                                "identity": row["identity"],
                                "clock": operation_time,
                                "pool_security_ids": pool_ids,
                                "grants": permissions,
                            }
                        )
                    )
                )
            return dict(row), tuple(bundles)

    @staticmethod
    def _finish_failed(conn, run_id, reason, now):
        conn.execute(
            update(runs)
            .where(runs.c.run_id == run_id)
            .values(
                state="failed",
                failure_reason=reason,
                finished_at=now,
                lease_token=None,
                lease_until=None,
            )
        )

    def fail(self, run_id, lease_token, reason):
        allowed = {
            "execution_timeout",
            "source_forbidden",
            "input_unavailable",
            "evaluation_failed",
            "rule_version_unavailable",
        }
        reason = reason if reason in allowed else "evaluation_failed"
        with self.database.engine.begin() as conn:
            try:
                self._claim_row(conn, run_id, lease_token)
            except Conflict:
                return False
            self._finish_failed(conn, run_id, reason, self.now())
            return True

    def complete(self, run_id, lease_token, results):
        data = [
            ArchivedResult.model_validate_json(json.dumps(json_value(r))).model_dump(
                mode="json"
            )
            for r in results
        ]
        try:
            with self.database.engine.begin() as conn:
                row = self._claim_row(conn, run_id, lease_token)
                archive = self._archive(
                    conn, row["archive_id"], public=row["published"], storage=True
                )
                expected = {
                    b["security_id"]
                    for b in self._selected_bundles(archive, row["config"])
                }
                if (
                    len(data) != row["expected_count"]
                    or {r["security_id"] for r in data} != expected
                ):
                    raise ValueError("complete results must partition the input pool")
                for ordinal, result in enumerate(data):
                    if result["identity"] != row["identity"] or (
                        result["strategy_id"] != row["strategy_id"]
                    ):
                        raise ValueError("result identity differs from frozen run")
                    if result["status"] not in (
                        "hit",
                        "miss",
                        "input_unavailable",
                        "not_applicable",
                    ):
                        raise ValueError("invalid result status")
                    conn.execute(
                        insert(outcomes).values(
                            run_id=run_id,
                            security_id=result["security_id"],
                            strategy_id=row["strategy_id"],
                            revision=row["revision"],
                            ordinal=ordinal,
                            status=result["status"],
                            payload=result,
                        )
                    )
                self._archive(
                    conn, row["archive_id"], public=row["published"], storage=True
                )
                self._claim_row(conn, run_id, lease_token)
                conn.execute(
                    update(runs)
                    .where(runs.c.run_id == run_id)
                    .values(
                        state="succeeded",
                        finished_at=self.now(),
                        lease_token=None,
                        lease_until=None,
                        failure_reason=None,
                    )
                )
                return True
        except IntegrityError as exc:
            raise Conflict("Strategy result publication conflict") from exc
