"""Publication-bound strategy reads and explicit owner commands."""

import re
from decimal import Decimal, localcontext
from uuid import UUID

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError

from dragon_radar.ai.repository import AITaskRateLimited
from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.http.contracts import snapshot_envelope
from dragon_radar.http.errors import DataUnavailable, StorageUnavailable, error_response
from dragon_radar.http.routes.ai import _safe_record
from dragon_radar.http.selection import (
    query_date,
    query_integer,
    query_values,
    select_snapshot,
)
from dragon_radar.http.serialization import DecimalJSONResponse
from dragon_radar.owner.security import BoundaryError, OwnerWrite, json_object
from dragon_radar.storage.repository import Conflict, Forbidden, NotFound
from dragon_radar.strategies.catalog import get_strategy
from dragon_radar.strategies.conditions import FACTOR_SPECS, ConditionSet
from dragon_radar.strategies.repository import StrategyQuotaExceeded
from dragon_radar.strategies.service import StrategyService

READ_PATHS = frozenset(
    {
        "/api/strategies",
        "/api/strategies/{strategy_id}/results",
        "/api/strategies/{strategy_id}/config",
        "/api/stock/{code}/factor-detail",
    }
)
_OPERATORS = {">": "gt", ">=": "ge", "<": "lt", "<=": "le", "==": "eq"}
_PUBLIC_OPERATORS = {value: key for key, value in _OPERATORS.items()}


class ReviewRequired(Conflict):
    pass


class _StrategyRoute(APIRoute):
    def get_route_handler(self):
        route_handler = super().get_route_handler()

        async def handler(request):
            try:
                return await route_handler(request)
            except NotFound:
                return error_response(404, "NOT_FOUND", "Resource not found")
            except Forbidden:
                return error_response(403, "FORBIDDEN", "Source access denied")
            except ReviewRequired:
                return error_response(
                    409, "REVIEW_REQUIRED", "Confirm the current reviewed draft"
                )
            except Conflict as exc:
                # Persistence currently shares Conflict for these two command failures.
                if str(exc) in {
                    "Idempotency key belongs to another input",
                    "AI idempotency key belongs to another payload",
                }:
                    return error_response(
                        409,
                        "IDEMPOTENCY_CONFLICT",
                        "Request conflicts with an earlier command",
                    )
                return error_response(409, "VERSION_CONFLICT", "Version conflict")
            except (StrategyQuotaExceeded, AITaskRateLimited):
                return error_response(429, "RATE_LIMITED", "Too many requests")
            except (SQLAlchemyError, StorageUnavailable):
                return error_response(503, "STORAGE_UNAVAILABLE", "Storage unavailable")
            except (DataUnavailable, ArithmeticError):
                return error_response(503, "DATA_UNAVAILABLE", "Data unavailable")
            except (RequestValidationError, BoundaryError, ValueError, TypeError):
                return error_response(
                    400, "INVALID_PARAM", "Invalid request parameters"
                )

        return handler


def _service(request):
    service = request.app.state.strategy_service
    if service is None:
        raise StorageUnavailable
    return service


def _selection(request, extra=()):
    query = query_values(request, {"date", "snapshot_id", *extra})
    if not {"date", "snapshot_id"} <= query.keys():
        raise ValueError("Exact publication and date required")
    date = query_date(query["date"])
    snapshot_id = UUID(query["snapshot_id"])
    return query, date, snapshot_id


def _snapshot(request, date, snapshot_id):
    repository = request.app.state.repository
    if repository is None:
        raise StorageUnavailable
    try:
        snapshot = select_snapshot(repository, date, snapshot_id)
    except Forbidden:
        raise NotFound("Publication unavailable") from None
    if snapshot is None:
        raise NotFound("Publication unavailable")
    return snapshot


def _choice(value, allowed):
    if value not in allowed:
        raise ValueError("Invalid choice")
    return value


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise ValueError("Invalid identifier")
    return value


def _uuid(value):
    if not isinstance(value, str):
        raise ValueError("UUID string required")
    return UUID(value)


def _revision(value):
    if type(value) is not int or not 1 <= value <= 1000000:
        raise ValueError("Invalid revision")
    return value


def _body(request, required, optional=()):
    query_values(request, set())
    body = json_object(request, set(required) | set(optional))
    if not set(required) <= body.keys():
        raise ValueError("Missing command fields")
    _identifier(body["idempotency_key"])
    return body


def _conditions(value):
    """Translate the PRD wire predicates without dropping unknown fields."""
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise ValueError("Conditions must be a bounded array")
    conditions = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Invalid condition")
        if set(item) == {"factor", "op", "value"}:
            spec = FACTOR_SPECS.get(item["factor"])
            if spec is None or item["op"] not in _OPERATORS:
                raise ValueError("Unsupported predicate")
            conditions.append(
                {
                    "factor": item["factor"],
                    "operator": _OPERATORS[item["op"]],
                    "value": item["value"],
                    "unit": spec.unit,
                }
            )
        elif set(item) == {"factor", "operator", "value", "unit"}:
            conditions.append(item)
        else:
            raise ValueError("Unsupported condition fields")
    return ConditionSet.model_validate(
        {"combinator": "AND", "conditions": tuple(conditions)}
    ).model_dump(mode="json")


def _wire_conditions(config):
    return [
        {
            "factor": item["factor"],
            "op": _PUBLIC_OPERATORS[item["operator"]],
            "value": item["value"],
        }
        for item in config.get("conditions", {}).get("conditions", [])
    ]


def _definition(row):
    builtin = row["kind"] == "builtin"
    catalog = get_strategy(row["strategy_id"]) if builtin else None
    config = row["config"]
    return {
        "strategy_id": StrategyService.public_id(row["strategy_id"]),
        "name": row["name"],
        "description": catalog.rule if catalog else "白名单因子 AND 条件",
        "strategy_type": row["kind"],
        "visibility": "public" if builtin else "private",
        "revision": row["revision"],
        "enabled": row["enabled"],
        "asset_type": config["asset_type"],
        "period": config["period"],
        "scopes": list(catalog.scopes)
        if catalog
        else [
            "M"
            if config["period"] == "minute"
            else "E"
            if config["asset_type"] == "etf"
            else "D"
        ],
        "rule_version": row["rule_version"],
        "config_hash": row["config_hash"],
        "params_json": config.get("parameters", {}),
        "factor_conditions_json": _wire_conditions(config),
        "parameter_schema": [
            item.model_dump(mode="json") for item in catalog.parameters
        ]
        if catalog
        else [],
    }


def _run(row):
    if row is None:
        return None
    identity = row.get("identity", {})
    return {
        "run_id": row["run_id"],
        "strategy_id": StrategyService.public_id(row["strategy_id"])
        if "strategy_id" in row
        else None,
        "strategy_revision": row["revision"],
        "publication_id": row.get("publication_id", identity.get("publication_id")),
        "market_snapshot_id": identity.get("market_snapshot_id"),
        "topic_snapshot_id": identity.get("topic_snapshot_id"),
        "rule_version": identity.get("strategy_rule_version"),
        "compute_version": identity.get("compute_version"),
        "config_hash": identity.get("config_hash"),
        "status": row["state"],
        "hit_count": row.get("hit_count"),
        "duration_ms": row.get("duration_ms"),
        "finished_at": row.get("finished_at"),
        "failure_reason": row.get("failure_reason"),
    }


def _factor_rows(row):
    return [
        {
            "factor": item["factor"],
            "value": item["value"],
            "unit": FACTOR_SPECS[item["factor"]].unit,
            "status": "available" if item["value"] is not None else "unavailable",
            "reason": item["missing_reason"],
            "provenance": item["provenance"],
        }
        for item in (row.get("factor_snapshot") or {}).get("observations", [])
    ]


def _result_row(row):
    factors = _factor_rows(row)
    values = {item["factor"]: item["value"] for item in factors}
    change = row.get("change_pct")
    # The frozen worker field is percentage points; PRD transports a fraction.
    with localcontext(_decimal_context()):
        change = format(Decimal(change) / 100, "f") if change is not None else None
    score = row["score"]
    return {
        "security_id": row["security_id"],
        "code": row.get("code"),
        "name": row.get("name"),
        "score": score,
        "score_status": "available"
        if score is not None
        else "unavailable"
        if row["strategy_id"] in {"ST26", "ST30"}
        else "not_applicable",
        "close": row.get("close"),
        "change_pct": change,
        "amount": row.get("amount"),
        "volume_ratio": values.get("volume_ratio"),
        "rsi14": values.get("rsi14"),
        "momentum_60d": row.get("momentum_60d"),
        "continuity_boards": row.get("continuity_boards"),
        "signal_tags": row.get("signal_tags", []),
        "concept_tags": row.get("concept_tags", []),
        "industry": row.get("industry"),
        "factors": factors,
        "unavailable_reasons": {
            key: "not_archived"
            for key in ("momentum_60d", "continuity_boards", "industry")
            if row.get(key) is None
        },
    }


def _coverage(row):
    counts = row.get("coverage")
    if counts is None:
        return None
    return {
        "expected": counts["expected"],
        "valid": counts["hit"] + counts["miss"],
        "missing": counts["input_unavailable"],
        "excluded": counts["not_applicable"],
    }


def _radar(factors):
    axes = []
    for name, spec in FACTOR_SPECS.items():
        low, high = spec.observation_minimum, spec.observation_maximum
        # Threshold bounds (for example ROE) are not physical observation bounds.
        if low is None or high is None or spec.observation_minimum_exclusive:
            continue
        matches = [f for f in factors if f["factor"] == name]
        if len(matches) != 1 or matches[0]["status"] != "available":
            continue
        value = matches[0]["value"]
        if (
            matches[0]["unit"] != spec.unit
            or not isinstance(value, str)
            or len(value) > 100
            or not re.fullmatch(r"-?\d+(?:\.\d+)?", value)
        ):
            continue
        number = Decimal(value)
        if number.is_finite() and low <= number <= high:
            axes.append(
                {
                    "factor": name,
                    "unit": spec.unit,
                    "min": format(low, "f"),
                    "max": format(high, "f"),
                }
            )
    if not 3 <= len(axes) <= 12:
        return {"status": "input_unavailable", "reason": "insufficient_bounded_factors"}
    return {"status": "available", "axes": axes}


def install_strategy_routes(
    app: FastAPI, *, service: StrategyService | None, owner: bool = False
):
    app.state.strategy_service = service
    router = APIRouter(route_class=_StrategyRoute)

    def context(request):
        return getattr(request.state, "owner_context", None) if owner else None

    if owner:

        @router.post("/api/strategies/custom")
        def custom(request: Request, authorized: OwnerWrite):
            raw = getattr(request.state, "owner_json", {})
            if "task_id" in raw:
                body = _body(
                    request,
                    {
                        "task_id",
                        "reviewed_revision",
                        "human_confirmed",
                        "idempotency_key",
                    },
                )
                task_id = _uuid(body["task_id"])
                revision = _revision(body["reviewed_revision"])
                if body["human_confirmed"] is not True:
                    raise ReviewRequired()
                ai = getattr(request.app.state, "ai_service", None)
                if ai is None:
                    raise StorageUnavailable
                try:
                    # Persistence calls confirmed_strategy_definition and inserts
                    # the disabled revision on the same authorized connection.
                    row = _service(request).create_from_ai(
                        owner=authorized,
                        ai_service=ai,
                        task_id=task_id,
                        reviewed_revision=revision,
                        human_confirmed=True,
                        key=body["idempotency_key"],
                    )
                except Conflict as exc:
                    if str(exc) == "Idempotency key belongs to another input":
                        raise
                    raise ReviewRequired() from None
            else:
                body = _body(
                    request,
                    {
                        "name",
                        "asset_type",
                        "factor_conditions_json",
                        "idempotency_key",
                    },
                    {"period"},
                )
                conditions = _conditions(body["factor_conditions_json"])
                row = _service(request).create_custom(
                    owner=authorized,
                    name=body["name"],
                    conditions=conditions,
                    asset_type=_choice(body["asset_type"], {"stock", "etf"}),
                    period=_choice(body.get("period", "day"), {"day", "minute"}),
                    key=body["idempotency_key"],
                )
            return DecimalJSONResponse(
                {
                    "data": {
                        **_definition(row),
                        "idempotency_key": body["idempotency_key"],
                    }
                },
                status_code=201,
            )

        @router.post("/api/strategies/ai-create")
        def ai_create(request: Request, authorized: OwnerWrite):
            body = _body(
                request,
                {
                    "description",
                    "date",
                    "snapshot_id",
                    "as_of",
                    "version",
                    "idempotency_key",
                },
            )
            query_date(body["date"])
            _uuid(body["snapshot_id"])
            description = body["description"]
            if (
                not isinstance(description, str)
                or not 1 <= len(description.strip()) <= 4000
            ):
                raise ValueError("Invalid description")
            ai = getattr(request.app.state, "ai_service", None)
            if ai is None:
                raise StorageUnavailable
            record = ai.submit(
                authorized.token,
                authorized.csrf,
                task_type="strategy_create",
                snapshot_id=body["snapshot_id"],
                as_of=body["as_of"],
                version=body["version"],
                task_input={"date": body["date"], "description": description},
                key=body["idempotency_key"],
            )
            return DecimalJSONResponse(
                {
                    **_safe_record(record),
                    "kind": "strategy_create",
                    "strategy_id": None,
                    "requires_human_confirmation": True,
                },
                status_code=202,
            )

        def run_selection(body):
            date = query_date(body["date"])
            if date is None:
                raise ValueError("Date required")
            snapshot_id = str(_uuid(body["snapshot_id"]))
            published = body.get("publish_builtin", False)
            if type(published) is not bool:
                raise ValueError("Publish builtin must be a boolean")
            return snapshot_id, date, published

        def submission(request, row, publication_id, authorized):
            # Read the frozen run identity, never the mutable latest config.
            return _run(
                _service(request).get_results(
                    row["strategy_id"],
                    run_id=row["run_id"],
                    publication_id=publication_id,
                    owner=authorized,
                )
            )

        @router.post("/api/strategies/reload-all")
        def reload_all(request: Request, authorized: OwnerWrite):
            body = _body(
                request,
                {
                    "date",
                    "snapshot_id",
                    "strategy_revisions",
                    "idempotency_key",
                },
                {"publish_builtin"},
            )
            selections = body["strategy_revisions"]
            if not isinstance(selections, list) or not 1 <= len(selections) <= 31:
                raise ValueError("Explicit bounded selection required")
            for selected in selections:
                if not isinstance(selected, dict) or set(selected) != {
                    "strategy_id",
                    "revision",
                }:
                    raise ValueError("Invalid revision selection")
                _identifier(selected["strategy_id"])
                _revision(selected["revision"])
            publication_id, date, published = run_selection(body)
            batch = _service(request).enqueue_batch_snapshot(
                owner=authorized,
                selections=selections,
                snapshot_id=publication_id,
                date=date,
                key=body["idempotency_key"],
                published=published,
            )
            runs = [
                submission(request, row, publication_id, authorized)
                for row in batch["runs"]
            ]
            states = {row["status"] for row in runs}
            status = (
                "failed"
                if "failed" in states
                else "succeeded"
                if states == {"succeeded"}
                else "pending"
                if states == {"pending"}
                else "running"
            )
            return DecimalJSONResponse(
                {
                    "batch_id": batch["batch_id"],
                    "publication_id": publication_id,
                    "status": status,
                    "runs": runs,
                    "total": len(runs),
                    "idempotency_key": body["idempotency_key"],
                },
                status_code=202,
            )

        @router.post("/api/strategies/{strategy_id}/run")
        def run(strategy_id: str, request: Request, authorized: OwnerWrite):
            _identifier(strategy_id)
            body = _body(
                request,
                {
                    "date",
                    "snapshot_id",
                    "strategy_revision",
                    "idempotency_key",
                },
                {"publish_builtin"},
            )
            revision = _revision(body["strategy_revision"])
            publication_id, date, published = run_selection(body)
            row = _service(request).enqueue_snapshot(
                strategy_id,
                owner=authorized,
                revision=revision,
                snapshot_id=publication_id,
                date=date,
                key=body["idempotency_key"],
                published=published,
            )
            return DecimalJSONResponse(
                {
                    **submission(request, row, publication_id, authorized),
                    "idempotency_key": body["idempotency_key"],
                },
                status_code=202,
            )

        @router.put("/api/strategies/{strategy_id}/config")
        def update_config(strategy_id: str, request: Request, authorized: OwnerWrite):
            _identifier(strategy_id)
            body = _body(
                request,
                {"expected_revision", "enabled", "idempotency_key"},
                {"params_json", "factor_conditions_json", "asset_type", "period"},
            )
            revision = _revision(body["expected_revision"])
            if type(body["enabled"]) is not bool:
                raise ValueError("Enabled must be a boolean")
            service = _service(request)
            old = service.get_config(strategy_id, revision=revision, owner=authorized)
            builtin = old["kind"] == "builtin"
            selected = "params_json" if builtin else "factor_conditions_json"
            wrong = "factor_conditions_json" if builtin else "params_json"
            if selected not in body or wrong in body:
                raise ValueError("Complete typed config required")
            config = {
                "enabled": body["enabled"],
                "asset_type": body.get("asset_type", old["config"]["asset_type"]),
                "period": body.get("period", old["config"]["period"]),
                "parameters" if builtin else "conditions": body[selected]
                if builtin
                else _conditions(body[selected]),
            }
            row = service.update_config(
                strategy_id,
                owner=authorized,
                expected_revision=revision,
                config=config,
                key=body["idempotency_key"],
            )
            return DecimalJSONResponse(
                {
                    "data": {
                        **_definition(row),
                        "previous_revision": revision,
                        "idempotency_key": body["idempotency_key"],
                    }
                }
            )

    @router.get("/api/strategies")
    def list_strategies(request: Request):
        query, date, snapshot_id = _selection(request, {"asset_type", "period", "q"})
        asset = _choice(query.get("asset_type", "stock"), {"stock", "etf"})
        period = _choice(query.get("period", "day"), {"day", "minute", "all"})
        q = query.get("q", "")
        if len(q) > 100:
            raise ValueError("Query too long")
        snapshot = _snapshot(request, date, snapshot_id)
        result = _service(request).list_strategies(
            owner=context(request), publication_id=str(snapshot_id)
        )
        items = []
        for row in result["items"]:
            item = _definition(row)
            if item["asset_type"] != asset or (
                period != "all" and item["period"] != period
            ):
                continue
            if (
                q.casefold()
                not in (item["name"] + " " + item["strategy_id"]).casefold()
            ):
                continue
            item["run"] = _run(row.get("latest_run"))
            if item["run"] is not None:
                item["run"]["strategy_id"] = item["strategy_id"]
            items.append(item)
        items.sort(
            key=lambda item: (item["strategy_type"] != "builtin", item["strategy_id"])
        )
        return DecimalJSONResponse(
            snapshot_envelope(
                snapshot, {"strategies": items, "total": len(items)}, unit="ratio"
            )
        )

    @router.get("/api/strategies/{strategy_id}/config")
    def config(strategy_id: str, request: Request):
        query = query_values(request, {"revision"})
        if set(query) != {"revision"}:
            raise ValueError("Revision required")
        revision = query_integer(query["revision"], 1, 1000000)
        row = _service(request).get_config(
            strategy_id, revision=revision, owner=context(request)
        )
        return DecimalJSONResponse({"data": _definition(row)})

    @router.get("/api/strategies/{strategy_id}/results")
    def results(strategy_id: str, request: Request):
        query, date, snapshot_id = _selection(
            request, {"run_id", "page", "size", "density", "q"}
        )
        run_id = str(UUID(query["run_id"])) if "run_id" in query else None
        if run_id is None:
            raise ValueError("Run identity required")
        page = query_integer(query.get("page", "1"), 1, 100000)
        size = query_integer(query.get("size", "50"), 1, 50)
        _choice(
            query.get("density", "standard"),
            {"compact", "standard", "detailed", "hidden"},
        )
        q = query.get("q", "")
        if len(q) > 100:
            raise ValueError("Query too long")
        snapshot = _snapshot(request, date, snapshot_id)
        row = _service(request).get_results(
            strategy_id,
            run_id=run_id,
            publication_id=str(snapshot_id),
            owner=context(request),
            page=page,
            page_size=size,
            q=q,
        )
        data = {
            **_run(row),
            "page": row["page"],
            "size": row["page_size"],
            "total": row["total"],
            "results": [_result_row(item) for item in row["results"]]
            if row["results"] is not None
            else None,
        }
        envelope = snapshot_envelope(
            snapshot, data, unit="ratio", coverage=_coverage(row)
        )
        envelope["rule_version"] = row["identity"]["strategy_rule_version"]
        if row["coverage"] is None:
            envelope["coverage"] = None
        return DecimalJSONResponse(envelope)

    @router.get("/api/stock/{code}/factor-detail")
    def factors(code: str, request: Request):
        query, date, snapshot_id = _selection(request, {"run_id", "strategy_id"})
        run_id = str(UUID(query["run_id"])) if "run_id" in query else None
        if run_id is None:
            raise ValueError("Run identity required")
        snapshot = _snapshot(request, date, snapshot_id)
        service = _service(request)
        security_id = service.resolve_security(
            code=code,
            run_id=run_id,
            publication_id=str(snapshot_id),
            owner=context(request),
        )
        row = service.factor_detail(
            run_id=run_id,
            publication_id=str(snapshot_id),
            security_id=security_id,
            owner=context(request),
        )
        strategy_id = StrategyService.public_id(row["strategy_id"])
        if "strategy_id" in query and StrategyService.canonical_id(
            query["strategy_id"]
        ) != StrategyService.canonical_id(strategy_id):
            raise NotFound("Strategy result unavailable")
        normalized = _result_row(row)
        data = {
            "strategy_id": strategy_id,
            "run_id": run_id,
            "strategy_revision": row["identity"]["definition_revision"],
            "security_id": security_id,
            "code": code,
            "factors": normalized["factors"],
            "score": normalized["score"],
            "score_status": normalized["score_status"],
            "role_evidence": row.get("role_evidence"),
            "evidence": row.get("evidence", []),
            "display": {
                "version": "strategy-display-v1",
                "radar": _radar(normalized["factors"]),
                "trend": row["display_trend"],
            },
        }
        status = row["status"]
        envelope = snapshot_envelope(
            snapshot,
            data,
            unit="ratio",
            coverage={
                "expected": 1,
                "valid": int(status in {"hit", "miss"}),
                "missing": int(status == "input_unavailable"),
                "excluded": int(status == "not_applicable"),
            },
        )
        envelope["rule_version"] = row["identity"]["strategy_rule_version"]
        return DecimalJSONResponse(envelope)

    app.include_router(router)
