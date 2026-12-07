"""Operator entry points validate inputs before constructing storage."""

import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from test_monitoring_models import NOW, batch

from dragon_radar.owner.files import secure_output


def write_private(path, content):
    if path.exists():
        path.unlink()
    with secure_output(path) as stream:
        stream.write(content.encode("utf-8"))


@pytest.fixture(autouse=True)
def private_root(tmp_path):
    if os.name == "nt":
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                ". $env:MONITOR_TEST_HELPER; "
                "Initialize-PrivateDirectory $env:MONITOR_TEST_ROOT | Out-Null",
            ],
            env=dict(
                os.environ,
                MONITOR_TEST_HELPER=str(
                    Path(__file__).parents[1] / "scripts/private-common.ps1"
                ),
                MONITOR_TEST_ROOT=str(tmp_path),
            ),
            capture_output=True,
            check=True,
            timeout=20,
        )
    else:
        tmp_path.chmod(0o700)


def test_invalid_worker_configuration_never_connects(tmp_path, monkeypatch, capsys):
    from dragon_radar.monitoring import cli

    def forbidden():
        pytest.fail("invalid configuration reached database construction")

    monkeypatch.setattr(cli, "Database", forbidden)
    path = tmp_path / "config.json"
    write_private(path, '{"adapters":[],"adapters":[]}')
    assert cli.main(["worker", "--config", str(path)]) == 2
    output = capsys.readouterr()
    assert "invalid_input" in output.out
    assert str(path) not in output.out + output.err


def test_local_adapter_preserves_source_and_cutoff_and_rejects_late_reads(tmp_path):
    from dragon_radar.monitoring.cli import LocalArchiveAdapter

    path = tmp_path / "batch.json"
    write_private(path, batch().model_dump_json())
    adapter = LocalArchiveAdapter(tmp_path, "batch.json", clock=lambda: NOW)
    value = adapter.fetch(
        source_id="licensed",
        kind="flash",
        cutoff=NOW,
        deadline=NOW + timedelta(seconds=20),
    )
    assert value == batch()
    with pytest.raises(ValueError):
        adapter.fetch(
            source_id="another",
            kind="flash",
            cutoff=NOW,
            deadline=NOW + timedelta(seconds=20),
        )
    with pytest.raises(ValueError):
        adapter.fetch(
            source_id="licensed",
            kind="flash",
            cutoff=NOW,
            deadline=NOW,
        )


def test_adapter_config_rejects_paths_duplicates_and_unknown_providers(tmp_path):
    from dragon_radar.monitoring.cli import load_worker_config

    path = tmp_path / "config.json"
    row = {"source_id": "licensed", "kind": "flash", "path": "batch.json"}
    for adapters in (
        [dict(row, path="../batch.json")],
        [row, row],
        [dict(row, provider="arbitrary_module")],
    ):
        write_private(path, json.dumps({"adapters": adapters}))
        with pytest.raises(ValueError):
            load_worker_config(path)


def test_main_command_dispatches_monitoring_without_shared_database(monkeypatch):
    from dragon_radar import cli as root
    from dragon_radar.monitoring import cli

    calls = []
    monkeypatch.setattr(cli, "main", lambda args: calls.append(args) or 17)
    assert root.main(["monitoring", "worker", "--config", "explicit.json"]) == 17
    assert calls == [["worker", "--config", "explicit.json"]]


def test_operator_import_schedule_worker_publish_real_archive(
    tmp_path,
    database,
    monkeypatch,
    capsys,
):
    from test_monitoring_models import grant

    from dragon_radar.monitoring import cli
    from dragon_radar.monitoring.repository import MonitoringRepository
    from dragon_radar.monitoring.tables import metadata
    from dragon_radar.storage.repository import Repository

    metadata.create_all(database.engine)
    market = Repository(database, clock=lambda: NOW)
    market.register_source(grant())
    repository = MonitoringRepository(database, market, clock=lambda: NOW)
    monkeypatch.setattr(cli, "Database", lambda: database)
    monkeypatch.setattr(cli, "MonitoringRepository", lambda _database: repository)
    adapter_class = cli.LocalArchiveAdapter
    monkeypatch.setattr(
        cli,
        "LocalArchiveAdapter",
        lambda root, path: adapter_class(
            root,
            path,
            clock=lambda: NOW,
        ),
    )
    path = tmp_path / "batch.json"
    write_private(path, batch(published=True).model_dump_json())
    assert cli.main(["import", str(path), "--key", "operator-import"]) == 0
    archive = json.loads(capsys.readouterr().out)["archive_id"]
    assert (
        cli.main(
            [
                "schedule",
                "--source-id",
                "licensed",
                "--kind",
                "flash",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "configured"
    config = tmp_path / "worker.json"
    write_private(
        config,
        json.dumps(
            {
                "adapters": [
                    {"source_id": "licensed", "kind": "flash", "path": "batch.json"},
                ]
            }
        ),
    )
    assert cli.main(["worker", "--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["outcomes"] == {"succeeded": 1}
    result = repository.read_archive(
        kind="flash",
        source_id="licensed",
        as_of=NOW,
        publisher="cls",
    )
    assert result["data"]["batch_id"] == archive
    assert result["data"]["items"][0]["title"] == "Licensed headline"
