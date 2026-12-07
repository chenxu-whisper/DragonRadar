"""Contract checks exercise the actual PRD, with one mutation per rejection."""

import hashlib
import io
import json
import re
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_prd_contracts.py"
PRD = ROOT / "docs" / "DragonRadar_\u5f00\u53d1\u9700\u6c42PRD.md"


@pytest.fixture
def checker():
    assert SCRIPT.exists(), "Task01 contract checker has not been implemented"
    return runpy.run_path(str(SCRIPT))


@pytest.fixture
def document():
    return PRD.read_text(encoding="utf-8")


def test_actual_prd_contracts(checker, document):
    report = checker["check_prd"](document)
    assert report["errors"] == []
    assert report["req_count"] == 58
    assert report["endpoint_count"] == 41
    assert report["example_count"] == 41
    assert report["json_count"] == 54
    assert report["preserved_count"] == 30
    assert report["failure_item_count"] == 41
    assert report["failure_example_count"] == 12
    rows = checker["_endpoint_rows"](document)
    assert sum(method == "Repo" for _, method, _ in rows) == 4
    assert sum(method != "Repo" for _, method, _ in rows) == 37


def test_original_payloads_match_pinned_baseline(document):
    # All 30 parsed payloads from 0d3f67540345a30c8056b471a1549d29a5cbc6ae.
    payloads = [
        json.loads(block)
        for block in re.findall(r"```json\s*\n(.*?)\n```", document, re.S)[:30]
    ]
    canonical = json.dumps(
        payloads,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    assert hashlib.sha256(canonical.encode()).hexdigest() == (
        "4cd70cd4312b46f9bc71193636ab30aa3a661bcec5416733afa261705a9a27ce"
    )


@pytest.mark.parametrize("index", range(30), ids=["envelope", *range(1, 30)])
def test_every_original_payload_is_guarded(checker, document, index):
    block = list(re.finditer(r"```json\s*\n(.*?)\n```", document, re.S))[index]
    value = json.loads(block[1])
    value["unexpected_contract_field"] = True
    mutated = document[: block.start(1)] + json.dumps(value) + document[block.end(1) :]
    label = "envelope" if index == 0 else f"{index:02d}"
    assert any(
        f"original payload {label}" in error
        for error in checker["check_prd"](mutated)["errors"]
    )


def test_payload_formatting_does_not_change_preservation(checker, document):
    formatted = re.sub(
        r"```json\s*\n(.*?)\n```",
        lambda match: (
            "```json\n"
            + json.dumps(
                json.loads(match[1]), sort_keys=True, ensure_ascii=True, indent=4
            )
            + "\n```"
        ),
        document,
        flags=re.S,
    )
    assert checker["check_prd"](formatted)["errors"] == []


def test_actual_failure_contracts_cover_all_items(checker, document):
    section = checker["_section"](document, "7.5")
    rows = re.findall(r"(?m)^\|\s*(\d{2})\s*\|([^|\n]+)\|", section)
    assert [number for number, _ in rows] == [f"{n:02d}" for n in range(1, 42)]
    headings = re.findall(r"(?m)^#### (F\d{2}) (HTTP \d{3}|Repo)\s*$", section)
    assert len(headings) == 12
    assert len(checker["_json_blocks"](section)) == 12
    assert checker["check_prd"](document)["failure_item_count"] == 41


def test_missing_failure_contracts_are_rejected(checker, document):
    mutated = re.sub(r"(?ms)^### 7\.5 .*?(?=^#{1,3}(?!#)|\Z)", "", document)
    assert any("failure" in error for error in checker["check_prd"](mutated)["errors"])


def _replace_failure_section(checker, document, change):
    section = checker["_section"](document, "7.5")
    assert section
    changed = change(section)
    assert changed != section
    return document.replace(section, changed, 1)


@pytest.mark.parametrize("number", range(1, 42))
@pytest.mark.parametrize(
    "mutation", ["remove", "duplicate", "unknown_ref", "wrong_ref"]
)
def test_every_failure_mapping_is_guarded(checker, document, number, mutation):
    def change(section):
        row = re.search(rf"(?m)^\|\s*{number:02d}\s*\|[^\n]*", section).group()
        if mutation == "remove":
            replacement = ""
        elif mutation == "duplicate":
            replacement = row + "\n" + row
        else:
            fields = row.split("|")
            fields[2] = " F99 " if mutation == "unknown_ref" else " F08 "
            replacement = "|".join(fields)
        return section.replace(row, replacement, 1)

    mutated = _replace_failure_section(checker, document, change)
    assert any("failure" in error for error in checker["check_prd"](mutated)["errors"])


@pytest.mark.parametrize("number", range(1, 13))
@pytest.mark.parametrize("mutation", ["remove", "duplicate", "missing_json", "empty"])
def test_every_failure_payload_is_required(checker, document, number, mutation):
    def change(section):
        block = re.search(
            rf"(?ms)^#### F{number:02d} [^\n]*\n.*?(?=^#### |\Z)", section
        ).group()
        replacement = {
            "remove": "",
            "duplicate": block + "\n" + block,
            "missing_json": re.sub(r"(?s)```json\n.*?\n```", "", block),
            "empty": re.sub(r"(?s)```json\n.*?\n```", "```json\n{}\n```", block),
        }[mutation]
        return section.replace(block, replacement, 1)

    mutated = _replace_failure_section(checker, document, change)
    assert any("failure" in error for error in checker["check_prd"](mutated)["errors"])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("F10 Repo", "F10 HTTP 500"),
        ("F01 HTTP 400", "F01 HTTP 200"),
        ('"code":"INVALID_PARAM"', '"code":"SUCCESS"'),
        ('"message":"Invalid request parameters"', '"message":null'),
        ('"message":"Invalid request parameters"', '"message":""'),
        ('"message":"Invalid request parameters"', '"message":"   "'),
        ('"code":"INVALID_PARAM"', '"http_status":400,"code":"INVALID_PARAM"'),
        (
            '"code":"STORAGE_UNAVAILABLE"',
            '"http_status":500,"code":"STORAGE_UNAVAILABLE"',
        ),
        ('"code":"INVALID_PARAM"', '"code":"INVALID_PARAM","code":"INVALID_PARAM"'),
        ('"message":"Invalid request parameters"', '"message":NaN'),
        ('"message":"Invalid request parameters"', '"message":Infinity'),
        ('"message":"Invalid request parameters"', '"message":-Infinity'),
        ('"message":"Invalid request parameters"', '"message":'),
    ],
)
def test_failure_payloads_are_strict_errors(checker, document, old, new):
    mutated = _replace_failure_section(
        checker, document, lambda section: section.replace(old, new, 1)
    )
    assert any("failure" in error for error in checker["check_prd"](mutated)["errors"])


def test_failure_cannot_borrow_json_from_following_section(checker, document):
    mutated = _replace_failure_section(
        checker,
        document,
        lambda section: re.sub(
            r"(?s)(#### F12 Repo).*",
            r"\1\n\n### 7.6 Unrelated\n```json\n"
            '{"code":"READBACK_FAILED","message":"Not a failure example"}\n```\n',
            section,
        ),
    )
    assert any(
        "failure F12" in error for error in checker["check_prd"](mutated)["errors"]
    )


@pytest.mark.parametrize(
    ("old", "new", "diagnostic"),
    [
        ("| G01    |", "| G02    |", "REQ"),
        ("| G01    |", "| Z99    |", "REQ"),
        ("| 01 | GET  |", "| 02 | GET  |", "endpoint"),
        ("| 01 | GET  |", "| 01 | POST |", "endpoint 01"),
        ("/api/market/overview?date=", "/api/market/wrong?date=", "endpoint 01"),
        ('"trade_date": "2026-09-18",', '"trade_date": "2026-09-18"!', "JSON"),
        ('"expected": 5, "valid": 5', '"expected": 6, "valid": 5', "coverage"),
        ('"expected": 5, "valid": 5', '"expected": true, "valid": 5', "coverage"),
        ('"excluded": 0', '"excluded": -1', "coverage"),
        ('"excluded": 0, ', "", "coverage"),
        ('"valid": 5', '"valid": NaN', "JSON"),
        ('"valid": 5', '"valid": 5, "valid": 5', "JSON"),
        ('"up": 3, "down": 1', '"up": 4, "down": 1', "breadth"),
        ('"valid_total": 5', '"valid_total": 6', "breadth"),
        ('"total": 2,\n    "cells"', '"total": 3,\n    "cells"', "ladder"),
        (
            '"boards": 1, "count": 1, "stocks"',
            '"boards": 1, "count": 2, "stocks"',
            "ladder",
        ),
        (
            '"boards": 2, "count": 1, "stocks"',
            '"boards": 3, "count": 1, "stocks"',
            "ladder",
        ),
        ('"boards": 2, "count": 1}', '"boards": 2, "count": 2}', "heatmap"),
        ('"total": 1\n  }\n}', '"total": 2\n  }\n}', "candidates"),
        ('"value": 0.6667', '"value": 0.6666', "seal_rate"),
        ('"tradable": 2, "rate": 0.5', '"tradable": 2, "rate": 0.7', "promote_rate"),
    ],
)
def test_minimal_mutation_is_rejected(checker, document, old, new, diagnostic):
    assert old in document, f"Mutation anchor missing: {old}"
    mutated = document.replace(old, new, 1)
    errors = checker["check_prd"](mutated)["errors"]
    assert any(diagnostic in error for error in errors), errors


def test_missing_example_and_duplicate_number_are_rejected(checker, document):
    marker = "#### \u7aef\u70b9 01 "
    assert marker in document
    mutated = document.replace(marker, "#### \u7aef\u70b9 02 ", 1)
    assert any("example" in e for e in checker["check_prd"](mutated)["errors"])


def test_missing_json_example_is_rejected(checker, document):
    start = document.index("#### \u7aef\u70b9 01 ")
    end = document.index("#### \u7aef\u70b9 02 ", start)
    section, count = re.subn(
        r"```(?:json)?\n.*?\n```", "", document[start:end], flags=re.S
    )
    assert count == 1
    mutated = document[:start] + section + document[end:]
    assert any("example 01" in e for e in checker["check_prd"](mutated)["errors"])


def test_empty_document_is_not_success(checker):
    report = checker["check_prd"]("")
    assert report["errors"]
    assert report["req_count"] == 0


@pytest.mark.parametrize(
    "source",
    [
        "```json\n{}\n```oops\n",
        "```json\n{}\n",
        "```json",
        "```json\n{}\n```json\n{}\n```\n",
    ],
    ids=["closing-prefix", "missing-close", "opening-at-eof", "nested-opening"],
)
def test_json_blocks_reject_incomplete_fences(checker, source):
    with pytest.raises(ValueError, match="JSON"):
        checker["_json_blocks"](source)


@pytest.mark.parametrize(
    "source",
    [
        "```json\n{}\n```\n",
        "```json\n{}\n```",
        "```json \t\r\n{}\r\n``` \t\r\n",
    ],
    ids=["lf", "close-at-eof", "crlf-whitespace"],
)
def test_json_blocks_accept_complete_fences(checker, source):
    assert checker["_json_blocks"](source) == [(1, {})]


@pytest.mark.parametrize("closing", ["```oops", "``` json", "``"])
@pytest.mark.parametrize("entrypoint", ["report", "cli"])
def test_endpoint_closing_fence_must_be_complete(
    checker, document, monkeypatch, capsys, closing, entrypoint
):
    section = next(
        body for number, _, _, body in checker["_examples"](document) if number == "30"
    )
    changed, count = re.subn(r"(?m)^```$", lambda _: closing, section)
    assert count == 1
    mutated = document.replace(section, changed, 1)
    if entrypoint == "report":
        assert any("JSON" in e for e in checker["check_prd"](mutated)["errors"])
    else:
        monkeypatch.setattr(sys, "stdin", io.StringIO(mutated))
        assert checker["main"](["--stdin"]) == 1
        output = capsys.readouterr()
        assert "JSON" in output.err
        assert output.out == ""


def test_unmatched_json_opening_after_valid_prd_is_rejected(
    checker, document, monkeypatch, capsys
):
    mutated = document + "\n```json\n{}\n"
    assert any("JSON" in e for e in checker["check_prd"](mutated)["errors"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(mutated))
    assert checker["main"](["--stdin"]) == 1
    assert "JSON" in capsys.readouterr().err


@pytest.mark.parametrize("token", ["1e309", "-1e309"])
@pytest.mark.parametrize("entrypoint", ["report", "cli"])
def test_json_numeric_overflow_is_rejected(
    checker, document, monkeypatch, capsys, token, entrypoint
):
    anchor = '"duration_ms": 120'
    assert document.count(anchor) == 1
    mutated = document.replace(anchor, f'"duration_ms": {token}', 1)
    if entrypoint == "report":
        assert any(
            "nonfinite JSON" in e for e in checker["check_prd"](mutated)["errors"]
        )
    else:
        monkeypatch.setattr(sys, "stdin", io.StringIO(mutated))
        assert checker["main"](["--stdin"]) == 1
        output = capsys.readouterr()
        assert "nonfinite JSON" in output.err
        assert output.out == ""


@pytest.mark.parametrize("token", ["1e309", "-1e309"])
def test_example_payload_rejects_numeric_overflow(checker, token):
    examples = [
        ("30", "GET", "/api/strategies", f'```json\n{{"value": {token}}}\n```\n')
    ]
    with pytest.raises(ValueError, match="nonfinite JSON"):
        checker["_example_payload"](examples, "30")


@pytest.mark.parametrize("token", ["1e308", "-1e308", "1.2e2", "1e-309", "-0.0"])
def test_json_finite_float_parsing_is_preserved(checker, token):
    source = f'```json\n{{"value": {token}}}\n```\n'
    value = checker["_json_blocks"](source)[0][1]["value"]
    assert type(value) is float
    assert value == float(token)


def test_cli_stdin_mutation_returns_nonzero(checker, document, monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(re.sub(r"(?m)^\| G01\s*\|", "| G02 |", document))
    )
    assert checker["main"](["--stdin"]) == 1
    assert "REQ" in capsys.readouterr().err


def test_cli_missing_path_reports_error_without_traceback(checker, capsys):
    assert checker["main"]([str(ROOT / "missing-prd-for-contract-test.md")]) == 1
    output = capsys.readouterr()
    assert "read" in output.err
    assert "Traceback" not in output.err


def test_cli_default_reads_workspace_prd_from_any_cwd(checker):
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=ROOT / "tests",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "REQ=58 endpoints=41 examples=41" in result.stdout


def test_st01_row_is_required_not_just_mentions(checker, document):
    mutated, count = re.subn(r"(?m)^\|\s*ST01\s*\|[^\n]*\n", "", document)
    assert count == 1
    assert "REQ-ST01" in mutated
    report = checker["check_prd"](mutated)
    assert report["req_count"] == 57
    assert any("REQ" in error and "ST01" in error for error in report["errors"])


def test_duplicate_st01_is_rejected(checker, document):
    row = re.search(r"(?m)^\|\s*ST01\s*\|[^\n]*", document).group()
    mutated = document.replace(row, row + "\n" + row, 1)
    assert any("REQ" in error for error in checker["check_prd"](mutated)["errors"])


@pytest.mark.parametrize("spaced", [True, False])
@pytest.mark.parametrize("escaped", [True, False])
def test_markdown_format_variants_preserve_contract(checker, document, spaced, escaped):
    document = re.sub(
        r"(?m)^###[ \t]*(7\.[23])",
        lambda match: ("### " if spaced else "###") + match[1],
        document,
    )
    document = re.sub(
        r"(?m)^####\s*\u7aef\u70b9\s*(\d{2})",
        lambda match: (
            ("#### \u7aef\u70b9 " if spaced else "####\u7aef\u70b9") + match[1]
        ),
        document,
    )
    # Markdown identifiers, not JSON string escapes.
    document = re.sub(
        r"(?m)^(?:\||####).*$",
        lambda match: (
            match[0].replace(r"\_", "_").replace("_", r"\_" if escaped else "_")
        ),
        document,
    )
    assert checker["check_prd"](document)["errors"] == []


@pytest.mark.parametrize("number", range(1, 42))
def test_every_registry_row_is_required(checker, document, number):
    start = document.index("### 7.2")
    end = document.index("### 7.3", start)
    mutated, count = re.subn(
        rf"(?m)^\|\s*{number:02d}\s*\|[^\n]*\n", "", document[start:end]
    )
    assert count == 1
    mutated = document[:start] + mutated + document[end:]
    assert any("endpoint" in error for error in checker["check_prd"](mutated)["errors"])


@pytest.mark.parametrize("number", range(1, 42))
def test_every_example_is_required(checker, document, number):
    mutated, count = re.subn(
        rf"(?m)^####\s*\u7aef\u70b9\s*{number:02d}\b[^\n]*",
        "#### Removed example",
        document,
    )
    assert count == 1
    assert any("example" in error for error in checker["check_prd"](mutated)["errors"])


@pytest.mark.parametrize("method", ["", "PATCH", "DELETE", "get"])
def test_missing_or_unsupported_registry_method_is_rejected(checker, document, method):
    mutated, count = re.subn(
        r"(?m)^(\|\s*35\s*\|)\s*PUT\s*\|", rf"\1 {method} |", document
    )
    assert count == 1
    assert any(
        "endpoint 35" in error for error in checker["check_prd"](mutated)["errors"]
    )


@pytest.mark.parametrize("method", ["", "PATCH", "POST"])
def test_missing_or_wrong_example_method_is_rejected(checker, document, method):
    mutated, count = re.subn(
        r"(?m)^(####\s*\u7aef\u70b9\s*35\s+`)PUT ", rf"\1{method} ", document
    )
    assert count == 1
    assert any(
        "endpoint 35" in error for error in checker["check_prd"](mutated)["errors"]
    )


@pytest.mark.parametrize(
    "path",
    [
        "/api/market/overview",
        "/api/strategies",
        "/api/market/fund-flow-intraday",
        "/api/market/overseas-index",
        "/api/limit-up/ladder-summary",
    ],
)
def test_registry_is_pinned_even_when_example_changes_too(checker, document, path):
    assert path in document
    mutated = document.replace(path, path + "-wrong")
    assert any("endpoint" in error for error in checker["check_prd"](mutated)["errors"])


def test_put_cannot_be_replaced_in_both_registry_and_example(checker, document):
    mutated = re.sub(r"(\|\s*35\s*\|)\s*PUT\s*\|", r"\1 POST |", document)
    mutated = re.sub(r"(####\s*\u7aef\u70b9\s*35\s+`)PUT ", r"\1POST ", mutated)
    assert mutated != document
    assert any(
        "endpoint 35" in error for error in checker["check_prd"](mutated)["errors"]
    )


def test_duplicate_registry_row_is_rejected(checker, document):
    row = re.search(r"(?m)^\|\s*35\s*\|[^\n]*", document).group()
    mutated = document.replace(row, row + "\n" + row, 1)
    assert any("endpoint" in error for error in checker["check_prd"](mutated)["errors"])


def test_last_example_cannot_borrow_json_from_next_section(checker, document):
    start = document.index("#### \u7aef\u70b9 41 ")
    end = document.index("### 7.4", start)
    section, count = re.subn(r"```json\n.*?\n```", "", document[start:end], flags=re.S)
    assert count >= 1
    mutated = document[:start] + section + document[end:] + "\n```json\n{}\n```\n"
    assert any(
        "example 41" in error for error in checker["check_prd"](mutated)["errors"]
    )


def test_req_registry_records_st01_delivery_evidence():
    # Read the literal registry without importing application/database fixtures.
    import ast

    tree = ast.parse(
        (ROOT / "tests/test_reset_full_scope.py").read_text(encoding="utf-8")
    )
    registry = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and node.target.id == "REQ_REGISTRY"
    )
    entries = {
        ast.literal_eval(key): value
        for key, value in zip(registry.keys, registry.values, strict=True)
    }
    assert "ST01" in entries
    entry = entries["ST01"]
    fields = {
        ast.literal_eval(key): value
        for key, value in zip(entry.keys, entry.values, strict=True)
    }
    assert ast.literal_eval(fields["status"]) == "implemented"
    assert ast.literal_eval(fields["research_only"]) is True
    evidence = ast.literal_eval(fields["evidence"])
    assert {
        "tests/test_prd_contracts.py",
        "docs/contracts/prd-v21-api.md",
        "tests/test_strategy_engine.py",
        "tests/test_strategy_structural.py",
        "tests/test_strategy_repository.py",
        "tests/test_strategy_route_integration.py",
        "tests/test_strategy_ai.py",
        "web/tests/e2e/strategies.spec.ts",
    } <= set(evidence)
    assert all((ROOT / path).is_file() for path in evidence)
