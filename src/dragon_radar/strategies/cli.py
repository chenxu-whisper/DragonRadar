"""Explicit licensed local archive import and bounded worker CLI."""

import argparse
import json
from pathlib import Path

from dragon_radar.production.trust import EvidenceError, read_asset, strict_json
from dragon_radar.strategies.inputs import StrategyInputs
from dragon_radar.strategies.repository import StrategyRepository
from dragon_radar.strategies.worker import StrategyWorker

MAX_INPUT_BYTES = 16 * 1024 * 1024


def load_bundles(path):
    path = Path(path).absolute()
    document = strict_json(read_asset(path.parent, path.name, MAX_INPUT_BYTES))
    if (
        not isinstance(document, dict)
        or set(document) != {"bundles"}
        or (
            not isinstance(document["bundles"], list)
            or not 1 <= len(document["bundles"]) <= 5000
        )
    ):
        raise ValueError("input requires 1..5000 explicit bundles")
    return tuple(
        StrategyInputs.model_validate_json(json.dumps(b)) for b in document["bundles"]
    )


def _positive(value):
    result = int(value)
    if not 1 <= result <= 10000:
        raise argparse.ArgumentTypeError("bound must be 1..10000")
    return result


def register_commands(subparsers):
    parser = subparsers.add_parser("strategy")
    commands = parser.add_subparsers(dest="strategy_command", required=True)
    commands.add_parser("seed")
    importer = commands.add_parser("import")
    importer.add_argument("--file", type=Path, required=True)
    importer.add_argument("--key", required=True)
    worker = commands.add_parser("worker")
    worker.add_argument("--worker-id", default="strategy-worker")
    worker.add_argument("--max-jobs", type=_positive, default=1)
    worker.add_argument("--lease-seconds", type=int, choices=range(1, 301), default=60)
    return parser


def run_command(args, database, *, repository=None):
    """Parent owns database lifetime, stdout and safe exception-to-exit mapping."""
    repo = repository or StrategyRepository(database)
    if args.strategy_command == "seed":
        return {"created": repo.seed_builtins()}
    if args.strategy_command == "import":
        return {"archive_id": repo.ingest_inputs(load_bundles(args.file), key=args.key)}
    if args.strategy_command != "worker":
        raise ValueError("unknown strategy command")
    if type(args.max_jobs) is not int or not 1 <= args.max_jobs <= 10000:
        raise ValueError("max_jobs must be 1..10000")
    worker = StrategyWorker(
        repo, worker_id=args.worker_id, lease_seconds=args.lease_seconds
    )
    outcomes = []
    for _ in range(args.max_jobs):
        outcome = worker.run_once()
        if outcome is None:
            break
        outcomes.append(outcome)
    return {"processed": len(outcomes), "outcomes": outcomes}


__all__ = ["EvidenceError", "load_bundles", "register_commands", "run_command"]
