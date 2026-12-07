"""Repeatable structural and arithmetic checks for the reset PRD."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PRD = ROOT / "docs" / "DragonRadar_开发需求PRD.md"
EXPECTED_REQS = {
    *(f"G{number:02d}" for number in range(1, 5)),
    *(f"M{number:02d}" for number in range(1, 3)),
    *(f"N{number:02d}" for number in range(1, 4)),
    *(f"L{number:02d}" for number in range(1, 4)),
    *(f"P{number:02d}" for number in range(1, 3)),
    "S01",
    "ST01",
    *(f"U{number:02d}" for number in range(1, 5)),
    *(f"R{number:02d}" for number in range(1, 5)),
    *(f"Q{number:02d}" for number in range(1, 5)),
    *(f"D{number:02d}" for number in range(1, 5)),
    *(f"A{number:02d}" for number in range(1, 6)),
    *(f"E{number:02d}" for number in range(1, 6)),
    *(f"B{number:02d}" for number in range(1, 3)),
    *(f"X{number:02d}" for number in range(1, 4)),
    *(f"V{number:02d}" for number in range(1, 12)),
}

# Product registry, including four browser repositories; not the app route inventory.
EXPECTED_ENDPOINTS = {
    f"{number:02d}": (method, path)
    for number, (method, path) in enumerate(
        [
            ("GET", "/api/market/overview"),
            ("GET", "/api/market/sector-flow"),
            ("GET", "/api/market/sentiment"),
            ("GET", "/api/market/heatmap"),
            ("GET", "/api/limit-up/ladder"),
            ("GET", "/api/limit-up/continuity"),
            ("GET", "/api/role/candidates"),
            ("GET", "/api/role/evidence"),
            ("GET", "/api/news"),
            ("GET", "/api/news/{article_id}"),
            ("GET", "/api/stock/{security_id}"),
            ("GET", "/api/stock/{security_id}/kline"),
            ("GET", "/api/rank/range"),
            ("GET", "/api/compare/curves"),
            ("GET", "/api/regulation/status"),
            ("GET", "/api/regulation/events"),
            ("GET", "/api/snapshots/list"),
            ("GET", "/api/search"),
            ("POST", "/api/ai/summarize"),
            ("POST", "/api/ai/topic-suggest"),
            ("POST", "/api/ai/explain-stock"),
            ("POST", "/api/ai/daily-review"),
            ("GET", "/api/ai/task/{task_id}"),
            ("POST", "/api/ai/task/{task_id}/cancel"),
            ("POST", "/api/ai/task/{task_id}/review"),
            ("Repo", "listNotes"),
            ("Repo", "putNote"),
            ("Repo", "listWatchlist"),
            ("Repo", "putWatchlist"),
            ("GET", "/api/strategies"),
            ("POST", "/api/strategies/{id}/run"),
            ("POST", "/api/strategies/reload-all"),
            ("GET", "/api/strategies/{id}/results"),
            ("GET", "/api/strategies/{id}/config"),
            ("PUT", "/api/strategies/{id}/config"),
            ("POST", "/api/strategies/custom"),
            ("POST", "/api/strategies/ai-create"),
            ("GET", "/api/stock/{code}/factor-detail"),
            ("GET", "/api/market/fund-flow-intraday"),
            ("GET", "/api/market/overseas-index"),
            ("GET", "/api/limit-up/ladder-summary"),
        ],
        start=1,
    )
}

# Canonical parsed JSON from 0d3f67540345a30c8056b471a1549d29a5cbc6ae:
# the common envelope followed by endpoint payloads 01..29. No Git at runtime.
ORIGINAL_PAYLOAD_HASHES = dict(
    zip(
        ["envelope", *(f"{number:02d}" for number in range(1, 30))],
        [
            "faff115964305efaba2c14b7cf788708cf99a40ca75573d97fd06242aac83989",
            "3c6fd1cf630b50e62dc208011a9fad2aac9e6f559799257224f3199cda4aa4e6",
            "2a62b3731f4c8c767301df93d0eef9e8ce91819182426fd20d7c2842d403cd6a",
            "acf60a9d9aaa67f2291a7228e4f55599c4ecbb3f97a47ae600e2975bab3514df",
            "c8fbe7b781bd840acd83d664da2d9567a341908c74ee2a26a5a5834ae3f60ffd",
            "10f73398a2b10e8417fa40e23b279138ee58a73d686903fa58eb596e8af91bb7",
            "a8712277556fbf15dfabfc7c93bb0218d8e67973916dce91e575015b8dd5cb26",
            "f3c97c9d48bc1b2f25478d51f7485bbbb643b48428b21886dcd7daacce4407dd",
            "a6dc6b07edc10484f9db2a44adf071d0a929e07524a0bed481f61d2cff8e4661",
            "6fa7250af6083cb4fd0cde499b972bcc15ebc2b8b7c9f3ddd105e0384da6e611",
            "28702e40079dd78703f98e92fe923d6e78ddee6c221999a9a197bf538fb24a43",
            "b40fdbe2f17fb1b06601ae45a7b3d1df23601c1e9c5c1d5bf3f75e1d40133594",
            "4e44ada92e2ef15286a52fd3d235da1755f5052ba10e9e37ba37f1ac05bdf9e5",
            "aad3840296fa69fb3300a5a7d8ad5ee280b02cf9fb86926be2b450d350bdcac2",
            "6c174a78c4280bcec6491eb36e53ca99b349ae6a902ea0584fc623ab3ce72b96",
            "d20647b9f588667b84752e7079b6f5551c87140aeaf21209f4c85d78371230c0",
            "5ba13654916dba855c077779aadd3861d742db5e1bb4ca92d0f5966f7195c569",
            "66f458d880d06c6d0ca2727f5f2cc8f2cb057fa3104c3f45b3629042901eb177",
            "b9e0f27f1bef76c9a6782127b7424b2b1ab994ae4ca225e05ab9290cb44573aa",
            "abb1c16fc5782800538e0f887232191bd6d4d8cdaabc647a3d0504f2b1d18d02",
            "55d4771be87dff236cacd542845b9b0e2e59e904084ebc7afef7add3118ee4de",
            "8a4e5a77d1846784e7eed4bcf2159f71dd97ce36f8f97a44e1047fd74cfe9d6d",
            "7508c15955850b64e38cd986e74757cda6c705948396e4323ec4b002d8ea18c0",
            "5def8a07abeaa51fa7f95a1d6d64699ea3714b41fb33b862d3109f2bf9e57171",
            "1553c4812ed94df81669c3596c397f71b761b91a9185b660542143fe1f4c5b3d",
            "8adf21027140f6a1af7ab5a94727aceac183e6a580ede36d2ccf782821616d3c",
            "010bf10a12b0756a3f67318d4804aa3973490e106c81e63a5b7086c8c697d9d9",
            "14ebe1c27e5d81ab764d66c19bb05e546d44f718cb0ef1817f7083eefff908d4",
            "3848073ffcfd28d415f972415f2b0e4568fcf27ed7cd5986e44af9ecaeaf0bed",
            "d515fb0513c611c7e48ffa6a51bcac035200630b310a2f1030f5ca7e0fad11de",
        ],
        strict=True,
    )
)

EXPECTED_FAILURES = {
    "F01": ("HTTP 400", "INVALID_PARAM"),
    "F02": ("HTTP 403", "FORBIDDEN_GUEST"),
    "F03": ("HTTP 404", "NOT_FOUND"),
    "F04": ("HTTP 409", "IDEMPOTENCY_CONFLICT"),
    "F05": ("HTTP 409", "VERSION_CONFLICT"),
    "F06": ("HTTP 429", "RATE_LIMITED"),
    "F07": ("HTTP 502", "UPSTREAM_ERROR"),
    "F08": ("HTTP 409", "REVIEW_REQUIRED"),
    "F09": ("HTTP 403", "FORBIDDEN"),
    "F10": ("Repo", "STORAGE_UNAVAILABLE"),
    "F11": ("Repo", "VERSION_CONFLICT"),
    "F12": ("Repo", "READBACK_FAILED"),
}
EXPECTED_FAILURE_MAPPING = {
    f"{number:02d}": set(references.split(","))
    for number, references in enumerate(
        [
            "F01,F03,F07",  # 01
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F09,F03",  # 10
            "F01,F03",
            "F01,F03",
            "F01,F03",
            "F01,F09,F03",
            "F01,F03",
            "F01,F03",
            "F07",
            "F01",
            "F02,F06",
            "F02,F06",  # 20
            "F02,F06",
            "F02,F06",
            "F03",
            "F02,F03,F04,F05",
            "F02,F03,F04,F05",
            "F10",
            "F10,F11,F12",
            "F10",
            "F10,F11,F12",
            "F01,F03",  # 30
            "F01,F02,F03,F04",
            "F01,F02,F04",
            "F01,F03",
            "F01,F03",
            "F01,F02,F03,F04,F05",
            "F01,F02,F04,F08",
            "F01,F02,F06",
            "F01,F03",
            "F01,F03",
            "F01,F09",  # 40: unavailable archives are 200/null; revoked source is 403
            "F01,F03",
        ],
        start=1,
    )
}


def _section(document: str, number: str) -> str:
    match = re.search(
        rf"^###[ \t]*{re.escape(number)}[ \t]+[^\n]*\n"
        r"(.*?)(?=^#{1,3}(?!#)|\Z)",
        document,
        flags=re.M | re.S,
    )
    return match.group(1) if match else ""


def _identifier(value: str) -> str:
    # Unescape Markdown identifiers only; JSON escapes remain strictly validated.
    return re.sub(r"\\([_{}*`])", r"\1", value).strip().strip("`")


def _pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in values:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"nonfinite JSON number: {token}")
    return value


def _json_blocks(document: str) -> list[tuple[int, dict[str, Any]]]:
    blocks = []
    start = None
    for match in re.finditer(r"^```(json)?[ \t]*\r?$", document, flags=re.M):
        if match.group(1):
            if start is not None:
                raise ValueError("unmatched JSON opening fence")
            start = match.end()
            continue
        if start is None:
            continue
        number = len(blocks) + 1
        value = json.loads(
            document[start : match.start()],
            object_pairs_hook=_pairs,
            parse_float=_finite_float,
            parse_constant=lambda token: (_ for _ in ()).throw(
                ValueError(f"nonfinite JSON token: {token}")
            ),
        )
        if not isinstance(value, dict):
            raise ValueError(f"JSON block {number} must contain an object")
        blocks.append((number, value))
        start = None
    if start is not None:
        raise ValueError("unmatched JSON opening fence")
    return blocks


def _walk(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _endpoint_rows(document: str) -> list[tuple[str, str, str]]:
    rows = []
    # Capture invalid/missing methods too, so they cannot disappear from the gate.
    pattern = re.compile(r"^\|[ \t]*(\d{2})[ \t]*\|([^|\n]*)\|([^|\n]*)\|", re.M)
    for number, method, raw_path in pattern.findall(_section(document, "7.2")):
        path = _identifier(raw_path).split("（", 1)[0].strip()
        rows.append((number, _identifier(method), path))
    return rows


def _examples(document: str) -> list[tuple[str, str, str, str]]:
    document = _section(document, "7.3")
    headings = list(
        re.finditer(
            r"^####[ \t]*端点[ \t]*(\d{2})[ \t]+`?([^`\n（]*)",
            document,
            flags=re.M,
        )
    )
    result = []
    for index, heading in enumerate(headings):
        end = (
            headings[index + 1].start() if index + 1 < len(headings) else len(document)
        )
        tokens = _identifier(heading.group(2)).split(maxsplit=1)
        method = tokens[0] if tokens else ""
        path = tokens[1] if len(tokens) > 1 else ""
        boundary = re.search(r"^#{1,4}(?!#)", document[heading.end() : end], re.M)
        if boundary:
            end = heading.end() + boundary.start()
        result.append(
            (
                heading.group(1),
                method,
                path,
                document[heading.end() : end],
            )
        )
    return result


def _example_payload(examples: list[tuple[str, str, str, str]], number: str) -> dict:
    section = next(section for item, _, _, section in examples if item == number)
    blocks = _json_blocks(section)
    if not blocks:
        raise ValueError(f"example {number} has no JSON block")
    return blocks[0][1]


def _path_matches(template: str, example: str) -> bool:
    route = example.split("?", 1)[0]
    pattern = re.sub(r"\\{[^/{}]+\\}", r"[^/]+", re.escape(template))
    pattern = pattern.replace(r"\[\^/\]\+", "[^/]+")
    return re.fullmatch(pattern, route) is not None


def _ratio(errors: list[str], label: str, value: Any) -> None:
    if not isinstance(value, dict):
        errors.append(f"{label} must be an object")
        return
    numerator = value.get(
        "numerator", value.get("closed_limit_up", value.get("today_sealed"))
    )
    denominator = value.get("denominator", value.get("touched", value.get("tradable")))
    ratio = value.get("value", value.get("rate"))
    if type(numerator) is not int or type(denominator) is not int or denominator <= 0:
        errors.append(f"{label} numerator/denominator invalid")
        return
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool):
        errors.append(f"{label} value invalid")
        return
    if round(numerator / denominator, 4) != ratio:
        errors.append(f"{label} value does not match numerator/denominator")


def _check_original_payloads(document: str, examples: list, errors: list[str]) -> int:
    preserved = 0
    for label, expected in ORIGINAL_PAYLOAD_HASHES.items():
        sections = (
            [_section(document, "7.1")]
            if label == "envelope"
            else [section for number, _, _, section in examples if number == label]
        )
        try:
            payloads = _json_blocks(sections[0]) if len(sections) == 1 else []
            if len(payloads) != 1:
                raise ValueError("expected exactly one JSON payload")
            canonical = json.dumps(
                payloads[0][1],
                sort_keys=True,
                ensure_ascii=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            if hashlib.sha256(canonical.encode()).hexdigest() != expected:
                raise ValueError("differs from baseline")
        except ValueError as error:
            errors.append(f"original payload {label}: {error}")
        else:
            preserved += 1
    return preserved


def _check_failures(document: str, errors: list[str]) -> tuple[int, int]:
    section = _section(document, "7.5")
    rows = re.findall(r"^\|[ \t]*(\d{2})[ \t]*\|([^|\n]*)\|", section, re.M)
    if [number for number, _ in rows] != list(EXPECTED_ENDPOINTS):
        errors.append("failure mapping must contain items 01..41 exactly once")
    for number, raw_refs in rows:
        references = [_identifier(ref) for ref in raw_refs.split(",")]
        if len(references) != len(set(references)) or set(
            references
        ) != EXPECTED_FAILURE_MAPPING.get(number):
            errors.append(f"failure mapping {number} differs from required scenarios")

    headings = list(re.finditer(r"^####[ \t]*(F\d{2})[ \t]+([^\n]*)", section, re.M))
    if [heading[1] for heading in headings] != list(EXPECTED_FAILURES):
        errors.append("failure examples must contain F01..F12 exactly once")
    for index, heading in enumerate(headings):
        number, transport = heading[1], heading[2].strip()
        expected = EXPECTED_FAILURES.get(number)
        if expected is None or transport != expected[0]:
            errors.append(f"failure {number} has incorrect transport/status")
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else len(section)
        body = section[heading.end() : end]
        boundary = re.search(r"^#{1,4}(?!#)", body, re.M)
        if boundary:
            body = body[: boundary.start()]
        try:
            payloads = _json_blocks(body)
            if len(payloads) != 1:
                raise ValueError("expected exactly one JSON error object")
            value = payloads[0][1]
            if (
                set(value) != {"code", "message"}
                or value["code"] != expected[1]
                or not isinstance(value["message"], str)
                or not value["message"].strip()
            ):
                raise ValueError("expected error code and nonempty safe message only")
        except ValueError as error:
            errors.append(f"failure {number}: {error}")
    return len(rows), len(headings)


def check_prd(document: str) -> dict[str, Any]:
    errors: list[str] = []
    reqs = re.findall(r"^\|[ \t]*([A-Z]+\d{2})[ \t]*\|", document, flags=re.M)
    if len(reqs) != len(EXPECTED_REQS) or set(reqs) != EXPECTED_REQS:
        missing = sorted(EXPECTED_REQS - set(reqs))
        extra = sorted(set(reqs) - EXPECTED_REQS)
        errors.append(
            "REQ rows must contain the 58 expected unique IDs; "
            f"missing={missing}, extra={extra}"
        )

    endpoints = _endpoint_rows(document)
    endpoint_numbers = [number for number, _, _ in endpoints]
    if endpoint_numbers != list(EXPECTED_ENDPOINTS):
        errors.append("endpoint rows must be numbered 01..41 exactly once")

    examples = _examples(document)
    example_numbers = [number for number, _, _, _ in examples]
    if example_numbers != list(EXPECTED_ENDPOINTS):
        errors.append("example sections must be numbered 01..41 exactly once")

    for number, method, path in endpoints:
        if (method, path) != EXPECTED_ENDPOINTS.get(number):
            errors.append(f"endpoint {number} differs from the product registry")
        matches = [example for example in examples if example[0] == number]
        if len(matches) != 1:
            continue
        _, example_method, example_path, section = matches[0]
        expected_method = method if method != "Repo" else path.split("（", 1)[0].strip()
        if example_method != expected_method:
            errors.append(f"endpoint {number} method differs from its example")
        route = path.split(" ", 1)[0].split("（", 1)[0]
        if method in {"GET", "POST", "PUT"} and not _path_matches(route, example_path):
            errors.append(f"endpoint {number} path differs from its example")
        try:
            if not _json_blocks(section):
                errors.append(f"example {number} has no JSON block")
        except ValueError as error:
            errors.append(f"example {number} JSON parse failed: {error}")

    try:
        blocks = _json_blocks(document)
    except (json.JSONDecodeError, ValueError) as error:
        errors.append(f"JSON parse failed: {error}")
        blocks = []

    preserved_count = _check_original_payloads(document, examples, errors)
    failure_item_count, failure_example_count = _check_failures(document, errors)

    for number, payload in blocks:
        for value in _walk(payload):
            coverage_keys = {"expected", "valid", "excluded", "missing"}
            if not coverage_keys.intersection(value):
                continue
            if not coverage_keys <= value.keys():
                errors.append(f"coverage in JSON block {number} lacks required fields")
                continue
            counts = tuple(
                value[key] for key in ("expected", "valid", "excluded", "missing")
            )
            if any(type(count) is not int or count < 0 for count in counts):
                errors.append(
                    f"coverage in JSON block {number} must use nonnegative integers"
                )
            elif counts[0] != sum(counts[1:]):
                errors.append(f"coverage identity failed in JSON block {number}")

    try:
        overview = _example_payload(examples, "01")["data"]
        breadth = overview["breadth"]
        if breadth["up"] + breadth["down"] + breadth["flat"] != breadth["valid_total"]:
            errors.append("breadth up+down+flat must equal valid_total")
        _ratio(errors, "seal_rate", breadth["seal_rate"])
        _ratio(errors, "promote_rate", overview["sentiment"]["promote_rate"])

        heatmap = _example_payload(examples, "04")["data"]
        heatmap_total = sum(
            cell["count"]
            for cell in heatmap["cells"]
            if cell["trade_date"] == overview.get("trade_date", "2026-09-18")
        )
        if heatmap_total != overview["sentiment"]["limit_up_count"]:
            errors.append("heatmap latest-day count must equal overview limit_up_count")

        ladder = _example_payload(examples, "05")["data"]
        if sum(cell["count"] for cell in ladder["cells"]) != ladder["total"]:
            errors.append("ladder cell counts must equal total")
        if any(cell["count"] != len(cell["stocks"]) for cell in ladder["cells"]):
            errors.append("ladder cell count must equal its stock list")
        if sorted(cell["boards"] for cell in ladder["cells"]) != sorted(
            ladder["columns"]
        ):
            errors.append("ladder boards must match columns")
        _ratio(errors, "promote_rate", ladder["promote_rate"])

        candidates = _example_payload(examples, "07")["data"]
        if candidates["total"] != len(candidates["candidates"]):
            errors.append("candidates total must equal candidate rows")
    except (KeyError, StopIteration, TypeError, ValueError) as error:
        errors.append(f"example arithmetic could not be checked: {error}")

    return {
        "errors": errors,
        "req_count": len(reqs),
        "endpoint_count": len(endpoints),
        "example_count": len(examples),
        "json_count": len(blocks),
        "preserved_count": preserved_count,
        "failure_item_count": failure_item_count,
        "failure_example_count": failure_example_count,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_PRD)
    parser.add_argument("--stdin", action="store_true")
    args = parser.parse_args(argv)
    try:
        document = (
            sys.stdin.read() if args.stdin else args.path.read_text(encoding="utf-8")
        )
        report = check_prd(document)
    except (OSError, UnicodeError) as error:
        print(f"Could not read PRD: {error}", file=sys.stderr)
        return 1
    if report["errors"]:
        print("\n".join(report["errors"]), file=sys.stderr)
        return 1
    print(
        f"REQ={report['req_count']} endpoints={report['endpoint_count']} "
        f"examples={report['example_count']} JSON={report['json_count']} "
        f"preserved={report['preserved_count']} "
        f"failure_items={report['failure_item_count']} "
        f"failure_examples={report['failure_example_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
