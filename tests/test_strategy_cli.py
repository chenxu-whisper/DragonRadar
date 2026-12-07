import argparse
import importlib
import importlib.util
import json

import pytest
from test_monitoring_cli import private_root as private_root  # noqa: F401
from test_monitoring_cli import write_private
from test_strategy_repository import inputs  # noqa: F401
from test_strategy_repository import repo as repo


def cli():
    name = "dragon_radar.strategies.cli"
    assert importlib.util.find_spec(name), "licensed strategy archive CLI required"
    return importlib.import_module(name)


def test_parser_has_bounded_explicit_commands():
    root = argparse.ArgumentParser()
    cli().register_commands(root.add_subparsers(dest="domain", required=True))
    args = root.parse_args(
        ["strategy", "worker", "--worker-id", "worker", "--max-jobs", "2"]
    )
    assert args.strategy_command == "worker" and args.max_jobs == 2
    for count in ("0", "10001"):
        with pytest.raises(SystemExit):
            root.parse_args(["strategy", "worker", "--max-jobs", count])


def test_import_rejects_duplicate_json_before_database(tmp_path):
    path = tmp_path / "input.json"
    write_private(path, '{"bundles":[],"bundles":[]}')
    with pytest.raises((ValueError, cli().EvidenceError)):
        cli().load_bundles(path)


def test_import_file_and_seed_use_real_repository(tmp_path, repo):
    path = tmp_path / "inputs.json"
    write_private(path, json.dumps({"bundles": [inputs().model_dump(mode="json")]}))
    module = cli()
    result = module.run_command(
        argparse.Namespace(strategy_command="import", file=path, key="input"),
        repo.database,
        repository=repo,
    )
    assert len(result["archive_id"]) == 64
    assert module.run_command(
        argparse.Namespace(strategy_command="seed"), repo.database, repository=repo
    ) == {"created": 31}


def test_cli_worker_is_bounded_and_idle(repo):
    result = cli().run_command(
        argparse.Namespace(
            strategy_command="worker", worker_id="test", max_jobs=2, lease_seconds=60
        ),
        repo.database,
        repository=repo,
    )
    assert result == {"processed": 0, "outcomes": []}
