"""Ingestion-only read-model construction, never called from HTTP GET."""

import hashlib
import json
from itertools import product

from dragon_radar.monitoring.models import EventFilters

EMPTY_STATS = {"total": 0, "buy": 0, "sell": 0, "seal_break": 0}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def filter_key(filters=None, *, publisher=None):
    return digest(
        {"filters": (filters or EventFilters()).model_dump(), "publisher": publisher}
    )


def materialize_views(kind, rows):
    """Each supported filter combination gets its full immutable denominator."""
    views = {}

    def ensure(key):
        return views.setdefault(
            key, {"items": [], "stats": dict(EMPTY_STATS), "grants": []}
        )

    ensure(filter_key())
    if kind == "flash":
        for publisher in ("cls", "jin10"):
            ensure(filter_key(publisher=publisher))
    ordered = sorted(
        rows,
        key=lambda row: (
            row["payload"]["published_at"],
            row["record_key"],
        ),
        reverse=True,
    )
    if kind == "popularity":
        ordered.sort(key=lambda row: row["payload"]["rank"])
    if kind == "overseas":
        ordered.sort(key=lambda row: row["payload"]["series"])
    for row in ordered:
        payload = row["payload"]
        keys = [filter_key()]
        if kind == "events":
            names = tuple(EventFilters.model_fields)
            choices = [
                (None, payload[name]) if payload[name] is not None else (None,)
                for name in names
            ]
            keys = [
                filter_key(EventFilters(**dict(zip(names, values, strict=True))))
                for values in product(*choices)
            ]
        if kind == "flash":
            keys.append(filter_key(publisher=payload["publisher"]))
        for key in keys:
            view = ensure(key)
            view["items"].append(
                {
                    **payload,
                    "source_version": row["source_version"],
                    "provenance": row["provenance"],
                }
            )
            if row["grant"] not in view["grants"]:
                view["grants"].append(row["grant"])
            if kind == "events":
                view["stats"]["total"] += 1
                if payload["direction"] in ("buy", "sell"):
                    view["stats"][payload["direction"]] += 1
                if payload["event_type"] in ("seal", "break"):
                    view["stats"]["seal_break"] += 1
    for view in views.values():
        view["total"] = len(view["items"])
        if kind != "events":
            view["stats"] = None
    if sum(len(canonical(value)) for value in views.values()) > 32 * 1024 * 1024:
        raise ValueError("Monitoring materialization exceeds 32 MiB budget")
    return views
