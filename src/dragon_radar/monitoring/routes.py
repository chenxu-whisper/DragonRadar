"""Read-only archive routes, independent of process-level application assembly."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from dragon_radar.monitoring.models import EventFilters
from dragon_radar.owner.errors import SessionUnauthorized
from dragon_radar.owner.security import OwnerContext
from dragon_radar.storage.repository import Forbidden

PATHS = {
    "/api/market/overseas-index": "overseas",
    "/api/news/popularity": "popularity",
    "/api/news/flash": "flash",
    "/api/market/unusual-events": "events",
}


def install_monitoring_routes(app, *, repository=None, owner=False):
    """Parent supplies a repository and owner middleware; GET has no adapter access."""
    if getattr(app.state, "monitoring_routes_installed", False):
        return
    app.state.monitoring_repository = repository
    router = APIRouter()

    def response(value, status=200):
        return JSONResponse(
            value, status_code=status, headers={"Cache-Control": "no-store"}
        )

    def error(code, status):
        return response({"code": code, "message": code.replace("_", " ")}, status)

    def endpoint_for(kind):
        def endpoint(request: Request):
            repo = getattr(request.app.state, "monitoring_repository", None)
            if repo is None:
                return error("STORAGE_UNAVAILABLE", 503)
            context = getattr(request.state, "owner_context", None)
            if owner and not isinstance(context, OwnerContext):
                return error("FORBIDDEN", 403)
            try:
                params = request.query_params
                allowed = {"source_id", "as_of", "batch_id", "page", "page_size"}
                if kind == "events":
                    allowed |= set(EventFilters.model_fields)
                if kind == "popularity":
                    allowed.add("ranking_id")
                if kind == "flash":
                    allowed.add("publisher")
                if any(
                    key not in allowed or len(params.getlist(key)) != 1
                    for key in params
                ):
                    raise ValueError("Invalid query")
                if kind == "flash" and params.get("publisher") not in ("cls", "jin10"):
                    raise ValueError("Publisher required")
                result = repo.read_archive(
                    kind=kind,
                    source_id=params["source_id"],
                    as_of=params["as_of"],
                    batch_id=params.get("batch_id"),
                    page=int(params.get("page", "1")),
                    page_size=int(params.get("page_size", "50")),
                    ranking_id=params.get("ranking_id"),
                    publisher=params.get("publisher"),
                    filters=EventFilters(
                        **{
                            key: params[key]
                            for key in EventFilters.model_fields
                            if key in params
                        }
                    ),
                    owner=context if owner else None,
                    public=not owner,
                )
                return response(result)
            except (KeyError, ValueError, TypeError):
                return error("INVALID_PARAM", 400)
            except (Forbidden, SessionUnauthorized):
                return error("FORBIDDEN", 403)
            except SQLAlchemyError:
                return error("STORAGE_UNAVAILABLE", 503)

        return endpoint

    for path, kind in PATHS.items():
        router.add_api_route(path, endpoint_for(kind), methods=["GET"])
    app.router.routes.extend(router.routes)
    app.state.monitoring_routes_installed = True
