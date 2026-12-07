"""Gateway strategy regexes expose only documented reads and owner commands."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def matcher(mode, name):
    value = (ROOT / f"containers/{mode}.Caddyfile").read_text(encoding="utf-8")
    match = re.search(
        rf"@{name}\s*\{{\s*method ([A-Z ]+)\s+"
        rf"path_regexp {name} ([^\r\n]+)\s*\}}",
        value,
    )
    assert match is not None, f"Missing {mode} {name}"
    return match[1].split(), re.compile(match[2].strip())


@pytest.mark.parametrize("mode", ["public", "owner"])
def test_strategy_read_gateway_is_narrow(mode):
    methods, pattern = matcher(mode, "strategyRead")
    assert methods == ["GET", "HEAD"]
    for path in (
        "/api/strategies",
        "/api/strategies/builtin_01/config",
        "/api/strategies/CUSTOM-abc/results",
        "/api/stock/000001/factor-detail",
    ):
        assert pattern.fullmatch(path)
    for path in (
        "/api/strategies/custom",
        "/api/strategies/ai-create",
        "/api/strategies/reload-all",
        "/api/strategies/builtin_01/run",
        "/api/strategies/builtin_01/config/edit",
        "/api/strategies/../config",
    ):
        assert not pattern.fullmatch(path)


def test_owner_strategy_writes_are_method_and_path_specific():
    methods, pattern = matcher("owner", "strategyWrite")
    assert methods == ["POST"]
    for path in (
        "/api/strategies/custom",
        "/api/strategies/ai-create",
        "/api/strategies/reload-all",
        "/api/strategies/builtin_01/run",
    ):
        assert pattern.fullmatch(path)
    assert not pattern.fullmatch("/api/strategies/builtin_01/config")
    methods, pattern = matcher("owner", "strategyConfig")
    assert methods == ["PUT"]
    assert pattern.fullmatch("/api/strategies/builtin_01/config")
    assert not pattern.fullmatch("/api/strategies/builtin_01/run")
    public = (ROOT / "containers/public.Caddyfile").read_text(encoding="utf-8")
    assert "@strategyWrite" not in public and "@strategyConfig" not in public
