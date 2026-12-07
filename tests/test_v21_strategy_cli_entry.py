"""Shared CLI dispatch validates local strategy input before opening storage."""

import pytest
from sqlalchemy.exc import OperationalError

from dragon_radar import cli


def test_strategy_help_is_available_without_storage(monkeypatch, capsys):
    monkeypatch.setattr(cli, "Database", lambda: pytest.fail("opened storage"))
    with pytest.raises(SystemExit) as caught:
        cli.main(["strategy", "--help"])
    assert caught.value.code == 0
    assert "worker" in capsys.readouterr().out


def test_strategy_invalid_archive_never_opens_storage(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli, "Database", lambda: pytest.fail("opened storage"))
    assert (
        cli.main(
            ["strategy", "import", "--file", str(tmp_path / "absent"), "--key", "local"]
        )
        == 1
    )
    output = capsys.readouterr()
    assert str(tmp_path) not in output.out + output.err


def test_strategy_storage_failure_does_not_expose_credentials(monkeypatch, capsys):
    def unavailable():
        raise OperationalError("postgres://private:secret@localhost/db", {}, None)

    monkeypatch.setattr(cli, "Database", unavailable)
    assert cli.main(["strategy", "seed"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == "Storage unavailable"
