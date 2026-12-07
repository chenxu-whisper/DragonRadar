"""Explicit operator import and bounded worker process; no default providers."""

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pydantic import ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from dragon_radar.domain.models import FrozenModel, Identifier
from dragon_radar.monitoring.models import Kind, MonitoringBatch
from dragon_radar.monitoring.repository import MonitoringRepository
from dragon_radar.monitoring.worker import (
    MonitoringScheduler,
    MonitoringWorker,
    TradingSchedule,
)
from dragon_radar.production.trust import EvidenceError, read_asset, strict_json
from dragon_radar.storage.database import Database
from dragon_radar.storage.repository import Conflict, Forbidden

MAX_INPUT_BYTES = 16 * 1024 * 1024


class AdapterConfig(FrozenModel):
    source_id: Identifier
    kind: Kind
    path: str = Field(min_length=1)


class WorkerConfig(FrozenModel):
    model_config = ConfigDict(extra="forbid")
    adapters: tuple[AdapterConfig, ...] = Field(min_length=1, max_length=64)
    trading_schedule: TradingSchedule | None = None


def load_document(path: Path) -> bytes:
    raw = read_asset(path.absolute().parent, path.name, MAX_INPUT_BYTES)
    strict_json(raw)
    return raw


def load_worker_config(path: Path) -> WorkerConfig:
    config = WorkerConfig.model_validate_json(load_document(path))
    keys = set()
    for adapter in config.adapters:
        key = (adapter.source_id, adapter.kind)
        relative = PurePosixPath(adapter.path)
        if (
            key in keys
            or relative.is_absolute()
            or "\\" in adapter.path
            or ":" in adapter.path
            or any(part in {"", ".", ".."} for part in adapter.path.split("/"))
        ):
            raise ValueError("Invalid adapter binding")
        keys.add(key)
    return config


class LocalArchiveAdapter:
    """Read an explicitly supplied licensed archive; never infer source data."""

    def __init__(self, root: Path, path: str, *, clock=None):
        self.root = root.absolute()
        self.path = path
        self.clock = clock or (lambda: datetime.now(UTC))

    def fetch(self, *, source_id, kind, cutoff, deadline):
        if self.clock() >= deadline:
            raise ValueError("Collection deadline expired")
        raw = read_asset(self.root, self.path, MAX_INPUT_BYTES)
        strict_json(raw)
        batch = MonitoringBatch.model_validate_json(raw)
        if (
            batch.source_id != source_id
            or batch.kind != kind
            or batch.cutoff > cutoff
            or self.clock() >= deadline
        ):
            raise ValueError("Archive identity or deadline mismatch")
        return batch


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid arguments")


def _bounded_integer(value):
    number = int(value)
    if not 1 <= number <= 10000:
        raise ValueError("Invalid bound")
    return number


def parser():
    root = _Parser(prog="dragon-radar monitoring")
    commands = root.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import")
    importer.add_argument("path", type=Path)
    importer.add_argument("--key", required=True)
    schedule = commands.add_parser("schedule")
    schedule.add_argument("--source-id", required=True)
    schedule.add_argument(
        "--kind",
        required=True,
        choices=(
            "overseas",
            "popularity",
            "flash",
            "events",
        ),
    )
    schedule.add_argument("--disable", action="store_true")
    worker = commands.add_parser("worker")
    worker.add_argument("--config", required=True, type=Path)
    worker.add_argument("--worker-id", default="monitoring-1")
    worker.add_argument("--max-runs", type=_bounded_integer, default=1)
    worker.add_argument("--poll-seconds", type=int, choices=range(1, 61), default=1)
    return root


def main(argv=None):
    database = None
    try:
        args = parser().parse_args(argv)
        # Parse and validate file inputs before even constructing storage.
        batch = (
            MonitoringBatch.model_validate_json(load_document(args.path))
            if args.command == "import"
            else None
        )
        config = load_worker_config(args.config) if args.command == "worker" else None
        database = Database()
        repository = MonitoringRepository(database)
        if args.command == "import":
            result = {"archive_id": repository.ingest(batch, key=args.key)}
        elif args.command == "schedule":
            MonitoringScheduler(repository).configure(
                source_id=args.source_id,
                kind=args.kind,
                enabled=not args.disable,
            )
            result = {"status": "configured"}
        else:
            adapters = {
                (adapter.source_id, adapter.kind): LocalArchiveAdapter(
                    args.config.absolute().parent,
                    adapter.path,
                )
                for adapter in config.adapters
            }
            worker = MonitoringWorker(
                repository,
                adapters,
                worker_id=args.worker_id,
                trading_schedule=config.trading_schedule,
            )
            counts = {}
            for iteration in range(args.max_runs):
                status = worker.run_once() or "idle"
                counts[status] = counts.get(status, 0) + 1
                if iteration + 1 < args.max_runs:
                    time.sleep(args.poll_seconds)
            result = {"runs": args.max_runs, "outcomes": counts}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, EvidenceError):
        print('{"code":"invalid_input"}')
        return 2
    except Forbidden:
        print('{"code":"source_forbidden"}')
        return 3
    except Conflict:
        print('{"code":"conflict"}')
        return 4
    except SQLAlchemyError:
        print('{"code":"storage_unavailable"}')
        return 5
    finally:
        if database is not None:
            database.close()
