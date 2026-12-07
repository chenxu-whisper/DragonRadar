import ast
import hashlib
import json
import os
import runpy
import subprocess
import sys
from copy import deepcopy
from dataclasses import FrozenInstanceError, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "verify_reset.py"
VERIFIER = runpy.run_path(str(SCRIPT))
REQUIRED_GATES = tuple(VERIFIER["REQUIRED_GATES"])
GATE_SPECS = VERIFIER["GATE_SPECS"]
RECOVERY_DRILLS = tuple(VERIFIER["RECOVERY_DRILLS"])
C5_GATES = {
    "frontend_five_builds": (".", ["node", "web/scripts/test-five-builds.mjs"]),
    "frontend_contract_c2": ("web", ["npm", "run", "test:contract-c2"]),
    "frontend_contract_c3": ("web", ["npm", "run", "test:contract-c3"]),
}


@pytest.mark.parametrize("parent_name", ["checkout", ".temp"])
def test_c5_c3_collector_matches_actual_producer_parent(
    tmp_path, monkeypatch, parent_name
):
    root = tmp_path / parent_name / "DragonRadar"
    collector = VERIFIER["_contract_parent"]
    monkeypatch.setitem(collector.__globals__, "ROOT", root)
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import {createFixtureIdentity} from "
            "'./web/scripts/contract-synthetic-fixture.mjs';"
            "import {dirname} from 'node:path';"
            "console.log(JSON.stringify(dirname(createFixtureIdentity({root:process.argv[1]}).state)));",
            str(root),
        ],
        cwd=SCRIPT.parents[1],
        capture_output=True,
        text=True,
        check=True,
    )
    assert collector("frontend_contract_c3") == Path(json.loads(result.stdout))


@pytest.fixture(autouse=True)
def c5_read_only_node_dependency_loader(monkeypatch):
    loader = os.environ.get("C5_TEST_NODE_LOADER")
    if not loader:
        return
    original = subprocess.run

    def run(argv, *args, **kwargs):
        if isinstance(argv, list) and argv[:2] == ["node", "--input-type=module"]:
            argv = ["node", "--import", loader, *argv[1:]]
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize("gate", C5_GATES)
def test_c5_required_exact_immutable_graph(gate):
    assert gate in REQUIRED_GATES
    assert gate not in VERIFIER["FOCUSED_GATES"]
    cwd, argv = C5_GATES[gate]
    (spec,) = GATE_SPECS[gate]
    assert spec.cwd == cwd
    assert list(spec.command) == argv
    assert not spec.requires_test_counts
    for earlier in ("performance", "public_no_write", "async_over_five_seconds"):
        assert REQUIRED_GATES.index(earlier) < REQUIRED_GATES.index(gate)
    assert "frontend_contract_runtime" in REQUIRED_GATES


def test_c5_legacy_build_produces_required_manifest_without_dropping_gate():
    assert list(GATE_SPECS["frontend_builds"][0].command) == [
        "npm",
        "run",
        "build",
        "--",
        "--manifest",
    ]
    assert GATE_SPECS["frontend_builds"][0].timeout_seconds == 900


def test_c5_build_exit_zero_does_not_manufacture_test_passes(tmp_path):
    runner = RecordingRunner(
        [
            FakeRunResult(
                started_at=datetime(2026, 11, 20, tzinfo=UTC),
                ended_at=datetime(2026, 11, 20, 0, 0, 1, tzinfo=UTC),
                exit_status=0,
                stdout=b"built\n",
            )
        ]
    )
    command = VERIFIER["_run_command"](
        "frontend_builds",
        1,
        GATE_SPECS["frontend_builds"][0],
        tmp_path,
        runner,
    )
    assert command["observed_counts"]["passed"] == 0


@pytest.mark.parametrize("gate", C5_GATES)
@pytest.mark.parametrize("kind", ["missing", "duplicate", "argv", "cwd"])
def test_c5_manifest_rejects_missing_duplicate_or_polluted_gate(tmp_path, gate, kind):
    assert gate in REQUIRED_GATES
    manifest = evidence_manifest(tmp_path)
    if kind == "missing":
        manifest["records"] = [r for r in manifest["records"] if r["gate_id"] != gate]
    elif kind == "duplicate":
        manifest["records"].append(deepcopy(record(manifest, gate)))
    else:
        record(manifest, gate)["commands"][0][kind] = (
            ["npm", "run", "test:contract-c2", "--", "--grep", "smoke"]
            if kind == "argv"
            else "../DragonRadar"
        )
    report, status = VERIFIER["_validate_manifest"](manifest)
    assert status != 0
    assert report["gates"][gate]["status"] != "pass"


def test_c5_unknown_gate_fails_closed(tmp_path):
    manifest = evidence_manifest(tmp_path)
    manifest["records"].append({"gate_id": "frontend_contract_unknown"})
    report, status = VERIFIER["_validate_manifest"](manifest)
    assert status == 1
    assert any("Unknown gate" in e for e in report["automated_acceptance"]["errors"])


@pytest.mark.parametrize("new_count", [0, 2])
def test_c5_discovery_rejects_reused_or_multiple_runs(tmp_path, monkeypatch, new_count):
    discover = VERIFIER.get("_new_contract_run")
    assert callable(discover), "C5 unique native run discovery is missing"
    old = tmp_path / "old"
    old.mkdir()
    for i in range(new_count):
        (tmp_path / f"new-{i}").mkdir()
    with pytest.raises(ValueError, match="unique|new"):
        discover(tmp_path, {str(old)})


def test_c5_discovery_accepts_only_new_unique_run(tmp_path):
    discover = VERIFIER.get("_new_contract_run")
    assert callable(discover), "C5 unique native run discovery is missing"
    old = tmp_path / "old"
    old.mkdir()
    new = tmp_path / "new"
    new.mkdir()
    assert discover(tmp_path, {str(old)}) == new


@pytest.mark.parametrize("gate", C5_GATES)
def test_c5_exit_zero_without_new_native_run_is_not_evidence(
    tmp_path, monkeypatch, gate
):
    collect = VERIFIER.get("_collect_contract_observations")
    assert callable(collect), "C5 archive collector is missing"
    monkeypatch.setitem(collect.__globals__, "_contract_parent", lambda _: tmp_path)
    old = tmp_path / "old"
    old.mkdir()
    observation = collect(gate, {str(old)}, [], tmp_path / "evidence")
    assert observation["errors"]
    assert VERIFIER["_validate_observations"](gate, observation, None)


def test_c5_collects_only_new_five_archive_and_preserves_snapshots(
    tmp_path, monkeypatch
):
    collect = VERIFIER["_collect_contract_observations"]
    parent = tmp_path / "runs"
    parent.mkdir()
    old = parent / "old"
    old.mkdir()
    new = parent / "new"
    new.mkdir()
    raw, files = five_fixture(new)
    files["run.json"] = json.dumps(raw).encode()
    for path, data in files.items():
        output = new / path
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)
    monkeypatch.setitem(collect.__globals__, "_contract_parent", lambda _: parent)
    monkeypatch.setitem(collect.__globals__, "_source_inventory", lambda: [])
    command = {"started_at": "2026-11-20T00:00:00Z", "ended_at": "2026-11-20T00:00:01Z"}
    observation = collect(
        "frontend_five_builds",
        {str(old)},
        [],
        tmp_path / "snapshots",
        commands=[command],
    )
    assert observation["errors"] == []
    assert not VERIFIER["_validate_observations"](
        "frontend_five_builds", observation, None
    )
    (new / "default/build.stdout.log").write_bytes(b"later source archive changed")
    assert not VERIFIER["_validate_observations"](
        "frontend_five_builds", observation, None
    )
    archived = Path(observation["files"]["default/build.stderr.log"]["path"])
    archived.write_bytes(b"tampered snapshot")
    assert VERIFIER["_validate_observations"]("frontend_five_builds", observation, None)


@pytest.mark.parametrize("gate", ["frontend_contract_c2", "frontend_contract_c3"])
def test_c5_native_dual_stream_snapshot_tampering_fails(tmp_path, gate):
    observation = native_observation_fixture(tmp_path, gate)
    assert not VERIFIER["_validate_observations"](gate, observation, None)
    archived = Path(observation["native_logs"][0]["stderr"]["path"])
    archived.write_bytes(b"1 failed\n")
    assert VERIFIER["_validate_observations"](gate, observation, None)


@pytest.mark.parametrize("gate", C5_GATES)
def test_c5_new_directory_cannot_claim_an_old_run_window(tmp_path, gate):
    observation = native_observation_fixture(tmp_path, gate)
    observation["execution_window"] = {
        "started_at": "2026-11-20T01:00:00Z",
        "ended_at": "2026-11-20T01:10:00Z",
    }
    assert VERIFIER["_validate_observations"](gate, observation, None)


def test_c5_native_counts_are_not_wrapper_status_or_exit_zero():
    counts = VERIFIER.get("_native_contract_counts")
    assert callable(counts), "C5 native archived count parser is missing"
    assert (
        counts([{"status": 0, "stdout": '{"status":"passed"}', "stderr": ""}])["passed"]
        == 0
    )
    assert (
        counts([{"status": 0, "stdout": "Running 7 tests\n7 passed\n", "stderr": ""}])[
            "passed"
        ]
        == 7
    )
    assert (
        counts([{"status": 0, "stdout": "7 passed\n", "stderr": "1 failed\n"}])[
            "failed"
        ]
        == 1
    )


def five_fixture(tmp_path):
    source = {
        "algorithm": "sha256",
        "sha256": hashlib.sha256(b"[]").hexdigest(),
        "files": [],
    }
    files = {}
    builds = []
    for name, bits in [
        ("default", "0000"),
        ("sharing", "0100"),
        ("reset", "1000"),
        ("private", "0010"),
        ("owner", "1011"),
    ]:
        flags = dict(
            zip(
                [
                    "VITE_RESET_WORKBENCH",
                    "VITE_PUBLIC_SHARING",
                    "VITE_PRIVATE_REVIEW",
                    "VITE_PRIVATE_AI",
                ],
                bits,
                strict=True,
            )
        )
        assets = {
            "index.html": b'<script type="module" src="/assets/app.js"></script>',
            "assets/app.js": b"console.log('finite fixture');",
            ".vite/manifest.json": (
                b'{"index.html":{"file":"assets/app.js","isEntry":true}}'
            ),
        }
        inventory = []
        for path, content in assets.items():
            files[f"{name}/dist/{path}"] = content
            inventory.append(
                {
                    "path": path,
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        commands = []
        for stage, args in [
            ("build", ["npm-cli.js", "run", "build", "--", "--manifest"]),
            ("check", ["npm-cli.js", "run", "check:bundle"]),
        ]:
            logs = {}
            for stream in ("stdout", "stderr"):
                path = f"{name}/{stage}.{stream}.log"
                files[path] = b"built\n" if stream == "stdout" else b""
                logs[stream] = {
                    "path": path,
                    "size": len(files[path]),
                    "sha256": hashlib.sha256(files[path]).hexdigest(),
                }
            commands.append(
                {
                    "stage": stage,
                    "command": "node",
                    "args": args,
                    "exitCode": 0,
                    "signal": None,
                    "durationMs": 1,
                    **logs,
                }
            )
        # The checker independently recomputes this report from the archived assets.
        bundle = {
            "flags": flags,
            "entry": "assets/app.js",
            "entries": ["assets/app.js"],
            "entryBytes": len(assets["assets/app.js"]),
            "entryBudget": 320000 if name == "sharing" else 315500,
            "staticAssets": ["assets/app.js"],
            "manifest": ".vite/manifest.json",
            "isolation": {
                rule: {"allowed": allowed, "lazyOnly": lazy, "passed": True, "hits": []}
                for rule, allowed, lazy in [
                    ("local", bits[0] == "1" and bits[1] == "0", False),
                    (
                        "review",
                        (bits[0] == "1" and bits[1] == "0") or bits[2] == "1",
                        False,
                    ),
                    ("owner", bits[2] == "1", False),
                    ("ai", bits[3] == "1" and bits[1] == "0", False),
                    ("query", bits[0] == "1", True),
                    ("sentimentResearch", bits[0] == "1", True),
                    ("ownerResearch", bits[0] == "1" and bits[1] == "0", True),
                    ("ownerStrategies", bits[0] == "1" and bits[1] == "0", True),
                ]
            },
        }
        builds.append(
            {
                "name": name,
                "flags": flags,
                "status": "passed",
                "commands": commands,
                "source": source,
                "files": inventory,
                "bundle": bundle,
                "manifestSha256": hashlib.sha256(
                    assets[".vite/manifest.json"]
                ).hexdigest(),
            }
        )
    raw = {
        "schema": "contract-c4-five-builds-v1",
        "status": "passed",
        "runRoot": str(tmp_path),
        "root": str(SCRIPT.parents[1]),
        "startedAt": "2026-11-20T00:00:00Z",
        "finishedAt": "2026-11-20T00:00:01Z",
        "source": source,
        "builds": builds,
    }
    return raw, files


@pytest.mark.parametrize(
    "mutation",
    [
        "valid",
        "missing",
        "duplicate",
        "flags",
        "budget",
        "duration",
        "source",
        "manifest",
        "asset",
        "stdout",
        "stderr",
        "unknown",
        "args",
    ],
)
def test_c5_five_native_archive_and_pollution(tmp_path, mutation):
    validate = VERIFIER.get("_native_contract_errors")
    assert callable(validate), "C5 strict native archive checker is missing"
    raw, files = five_fixture(tmp_path)
    if mutation == "missing":
        raw["builds"].pop()
    elif mutation == "duplicate":
        raw["builds"][-1] = deepcopy(raw["builds"][0])
    elif mutation == "flags":
        raw["builds"][0]["flags"]["VITE_PRIVATE_AI"] = "1"
    elif mutation == "budget":
        raw["builds"][0]["bundle"]["entryBudget"] = 999999
    elif mutation == "duration":
        raw["builds"][0]["commands"][0]["durationMs"] = 600001
    elif mutation == "source":
        raw["source"]["sha256"] = "f" * 64
    elif mutation in {"manifest", "asset", "stdout", "stderr"}:
        path = {
            "manifest": "default/dist/.vite/manifest.json",
            "asset": "default/dist/assets/app.js",
            "stdout": "default/build.stdout.log",
            "stderr": "default/build.stderr.log",
        }[mutation]
        files[path] += b"polluted"
    elif mutation == "unknown":
        raw["unapproved"] = True
    elif mutation == "args":
        raw["builds"][0]["commands"][0]["args"].append("--mode=daily")
    errors = validate("frontend_five_builds", raw, files, [])
    assert bool(errors) is (mutation != "valid"), errors


def c3_fixture(tmp_path):
    source = {
        "head": git_head(),
        "files": [],
        "dirtyRawDigest": hashlib.sha256(b"[]").hexdigest(),
        "lockfiles": [],
    }
    exact = {
        "task_id": "task",
        "snapshot_id": "snapshot",
        "version": 1,
        "status": "succeeded",
        "verification_status": "passed",
        "human_review_status": "unreviewed",
        "token_usage": 10,
        "decimal_cost": "0.1",
        "provider": "fixture",
        "model_version": "1",
        "prompt_version": "1",
    }
    ai = {
        "actual_http": {
            "requests": 6,
            "peak": 2,
            "active": 0,
            "forbidden": 0,
            "rendezvous_timeouts": 0,
            "receipts": [{"method": "POST", "path": "/approved"}] * 6,
            "approved_target": "http://127.0.0.1:12345/approved",
            "exact_results": [deepcopy(exact), deepcopy(exact)],
        },
        "results": [
            {
                "case": case,
                "status": "failed",
                "failure": (
                    "result_limit_exceeded"
                    if case.endswith("over")
                    else "provider_failed"
                ),
                "requests": [{"method": "POST", "path": "/approved"}],
            }
            for case in ["token-over", "cost-over", "error", "redirect"]
        ]
        + [{"case": "forbidden-target", "status": "failed"}] * 3,
    }
    realtime = {
        "source": "feed",
        "date": "2026-09-08",
        "security": "SYNTH-C1-1",
        "sector": "sector",
        "pit": "2026-09-08T12:00:00Z",
        "quote": "quote",
        "minute": "minute",
        "flow": "flow",
        "old_pit": "2026-09-08T11:00:00Z",
        "gates": {"fixture": True},
        "event_ids": [f"event-{i}" for i in range(111)],
        "duplicate_anomaly_replay": {
            "status": "duplicate",
            "same_payload_hash": True,
            "unique_events_after_replay": 111,
        },
    }
    requests = [
        {
            "method": "POST",
            "path": "/api/owner/v1/pair",
            "host": "localhost:8443",
            "paired": False,
            "status": 200,
            "body": "{}",
        },
        {
            "method": "GET",
            "path": "/api/owner/v1/session",
            "host": "localhost:8443",
            "paired": True,
            "status": 200,
            "body": "{}",
        },
    ]
    for path in [
        "/api/realtime/quotes",
        "/api/realtime/minutes",
        "/api/realtime/anomalies",
        "/api/market/sector-flow/intraday",
    ]:
        for method, suffix, status, body in [
            ("GET", "?source_id=feed", 200, '{"data":{}}'),
            ("POST", "?source_id=feed", 404, ""),
            ("HEAD", "?source_id=feed", 404, ""),
            ("GET", "/extra?source_id=feed", 404, ""),
        ]:
            requests.append(
                {
                    "method": method,
                    "path": path + suffix,
                    "host": "localhost:8443",
                    "paired": True,
                    "status": status,
                    "body": body,
                }
            )
    requests.extend(
        [
            {
                "method": "DELETE",
                "path": "/api/owner/v1/session",
                "host": "localhost:8443",
                "paired": True,
                "status": 200,
                "body": "{}",
            },
            {
                "method": "GET",
                "path": "/api/owner/v1/session",
                "host": "localhost:8443",
                "paired": True,
                "status": 401,
                "body": "{}",
            },
        ]
    )
    owner = {
        "authority": "https://localhost:8443",
        "connectPort": 12345,
        "caSha256": "a" * 64,
        "requests": requests,
        "session": {},
        "caddySha256": "b" * 64,
        "status": "passed",
        "resources": [
            {"container": c * 64, "image": "sha256:" + c * 64, "service": s}
            for c, s in [("a", "owner-api"), ("b", "owner-caddy")]
        ],
    }
    browser = {
        "synthetic": True,
        "actualContainerGateway": True,
        "noRouteMocks": True,
        "uniqueAnomalies": 111,
        "chromium": "153.0.8010.12",
        "responses": [200],
    }
    database = {"database": "dragon_test"}
    proof = {
        "scope": "C3 only; no C4/C5 promotion",
        "ai": ai,
        "realtime": realtime,
        "ownerRealtime": owner,
        "database": database,
        "browser": browser,
    }
    raw = {
        "schema": "contract-c5-native-c3-v1",
        "argv": ["--c3"],
        "startedAt": "2026-11-20T00:00:00Z",
        "finishedAt": "2026-11-20T00:00:01Z",
        "runId": tmp_path.name,
        "project": "dragon-test",
        "status": "passed",
        "scope": "C0 fixture + original runtime probes; C1 pending",
        "database": {"name": "dragon_test", "host": "db"},
        "source": source,
        "browserMode": "browser",
        "tools": {
            "node": "v24.14.0",
            "platform": "linux",
            "docker": {"client": "29", "server": "29"},
            "compose": "2",
            "chromium": {
                "status": "recorded",
                "channel": "chrome",
                "version": "153.0.8010.12",
            },
        },
        "inputs": {"version": "C1 pending", "publications": []},
        "cleanup": {
            "status": "removed",
            "before": {"containers": [], "volumes": [], "networks": []},
            "after": {"containers": [], "volumes": [], "networks": []},
        },
        "secretsRemoved": True,
        "permissions": {},
        "environment": {"inheritedKeys": []},
        "result": {
            "c1": proof,
            "ownerTransport": {
                "authority": "https://localhost:8443",
                "code": "CERT_HAS_EXPIRED",
                "hostHeader": "localhost:8443",
                "publishedMapping": "127.0.0.1:12345->owner-caddy:8443",
                "status": 401,
                "testedFrom": "host",
                "tlsServername": "localhost",
            },
            "project": "dragon-test",
            "public": "http://127.0.0.1:12346",
        },
    }
    objects = {
        "c3-ai.json": ai,
        "c3-realtime-inputs.json": realtime,
        "c3-owner-realtime.json": owner,
        "c3-browser/evidence.json": browser,
        "c3-database.json": database,
    }
    files = {path: json.dumps(value).encode() for path, value in objects.items()}
    files["commands.jsonl"] = (
        json.dumps(
            {
                "command": "node",
                "args": [
                    "playwright",
                    "test",
                    "--config",
                    "playwright.contract-c3.config.ts",
                ],
                "status": 0,
                "durationMs": 1,
                "stdout": "1 passed\n",
                "stderr": "",
            }
        )
        + "\n"
    ).encode()
    return raw, files


@pytest.mark.parametrize(
    "mutation",
    [
        "valid",
        "mock",
        "provider",
        "realtime",
        "owner",
        "cleanup",
        "source",
        "unknown",
        "logs",
        "partial",
        "residual",
        "tokens",
        "resources",
    ],
)
def test_c5_c3_actual_objects_fail_closed(tmp_path, mutation):
    validate = VERIFIER.get("_native_contract_errors")
    assert callable(validate), "C5 strict C3 archive checker is missing"
    raw, files = c3_fixture(tmp_path)
    if mutation == "mock":
        raw["result"]["c1"]["browser"]["noRouteMocks"] = False
    elif mutation == "provider":
        files.pop("c3-ai.json")
    elif mutation == "realtime":
        raw["result"]["c1"]["realtime"]["event_ids"].pop()
    elif mutation == "owner":
        raw["result"]["c1"].pop("ownerRealtime")
    elif mutation == "cleanup":
        raw["cleanup"]["status"] = "failed"
    elif mutation == "source":
        raw["source"]["dirtyRawDigest"] = "f" * 64
    elif mutation == "unknown":
        raw["extra"] = True
    elif mutation == "logs":
        files["commands.jsonl"] = (
            b'{"status":0,"stdout":"{\\"status\\":\\"passed\\"}","stderr":""}\n'
        )
    elif mutation == "partial":
        raw["argv"] = []
    elif mutation == "residual":
        raw["cleanup"]["after"] = {
            "containers": ["remaining"],
            "volumes": [],
            "networks": [],
        }
    elif mutation == "tokens":
        raw["result"]["c1"]["ai"]["actual_http"]["exact_results"][0]["token_usage"] = (
            999
        )
        files["c3-ai.json"] = json.dumps(raw["result"]["c1"]["ai"]).encode()
    elif mutation == "resources":
        raw["result"]["c1"]["ownerRealtime"]["resources"][0]["container"] = "guessed"
        files["c3-owner-realtime.json"] = json.dumps(
            raw["result"]["c1"]["ownerRealtime"]
        ).encode()
    errors = validate("frontend_contract_c3", raw, files, [])
    assert bool(errors) is (mutation != "valid"), errors


@pytest.mark.parametrize(
    "cost",
    ["0.1", "0.100000", "0.10", "1e-1", "0.1000000000000000000000000000000"],
)
def test_c5_c3_exact_cost_accepts_equal_decimal_strings(tmp_path, cost):
    raw, files = c3_fixture(tmp_path)
    ai = raw["result"]["c1"]["ai"]
    for item in ai["actual_http"]["exact_results"]:
        item["decimal_cost"] = cost
    files["c3-ai.json"] = json.dumps(ai).encode()

    errors = VERIFIER["_native_contract_errors"]("frontend_contract_c3", raw, files, [])

    assert errors == []


@pytest.mark.parametrize("result_index", [0, 1])
@pytest.mark.parametrize(
    "cost",
    [
        "",
        "invalid",
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "0.100001",
        "0.10000000000000000000000000000000000000000000000000001",
        "0.09999999999999999999999999999999999999999999999999999",
        "0",
        "-0.1",
        0.1,
        1,
        True,
        None,
        [],
        {},
    ],
)
def test_c5_c3_exact_cost_rejects_invalid_evidence(tmp_path, cost, result_index):
    raw, files = c3_fixture(tmp_path)
    ai = raw["result"]["c1"]["ai"]
    ai["actual_http"]["exact_results"][result_index]["decimal_cost"] = cost
    files["c3-ai.json"] = json.dumps(ai).encode()

    errors = VERIFIER["_native_contract_errors"]("frontend_contract_c3", raw, files, [])

    assert errors == ["C3 actual provider exact result/budget differs."]


@pytest.mark.parametrize(
    "field, value",
    [
        ("status", "failed"),
        ("verification_status", "failed"),
        ("human_review_status", "reviewed"),
        ("token_usage", 11),
        ("task_id", ""),
        ("snapshot_id", ""),
        ("version", ""),
        ("provider", ""),
        ("model_version", ""),
        ("prompt_version", ""),
    ],
)
def test_c5_c3_exact_cost_keeps_other_evidence_constraints(tmp_path, field, value):
    raw, files = c3_fixture(tmp_path)
    ai = raw["result"]["c1"]["ai"]
    for item in ai["actual_http"]["exact_results"]:
        item["decimal_cost"] = "0.100000"
    ai["actual_http"]["exact_results"][0][field] = value
    files["c3-ai.json"] = json.dumps(ai).encode()

    errors = VERIFIER["_native_contract_errors"]("frontend_contract_c3", raw, files, [])

    assert errors == ["C3 actual provider exact result/budget differs."]


def test_c5_c3_exact_cost_keeps_retained_native_binding(tmp_path):
    raw, files = c3_fixture(tmp_path)
    for item in raw["result"]["c1"]["ai"]["actual_http"]["exact_results"]:
        item["decimal_cost"] = "0.100000"

    errors = VERIFIER["_native_contract_errors"]("frontend_contract_c3", raw, files, [])

    assert errors == ["C3 result differs from its retained native object."]


@pytest.mark.parametrize(
    "mutation", ["partial", "grep", "smoke", "host-native", "cells", "zoom", "cleanup"]
)
def test_c5_c2_partial_or_missing_native_objects_never_pass(tmp_path, mutation):
    validate = VERIFIER.get("_native_contract_errors")
    assert callable(validate), "C5 strict C2 archive checker is missing"
    raw = {
        "schema": "contract-c5-native-c2-v1",
        "runId": tmp_path.name,
        "argv": [],
        "startedAt": "2026-11-20T00:00:00Z",
        "finishedAt": "2026-11-20T00:00:01Z",
        "scope": "C2 matrix and lifecycle (mocked HTTP, not C1 TLS or C4)",
        "cells": 320,
        "fullMatrix": True,
        "outcome": "passed",
        "cleanup": {"runId": tmp_path.name, "containerRemoved": True},
    }
    if mutation in {"grep", "smoke", "host-native"}:
        raw["argv"] = ["--" + mutation]
    elif mutation == "partial":
        raw["fullMatrix"] = False
    elif mutation == "cells":
        raw["cells"] = 319
    elif mutation == "cleanup":
        raw["cleanup"]["containerRemoved"] = False
    assert validate("frontend_contract_c2", raw, {}, [])


def c2_fixture(tmp_path):
    # Parser fixture only: no browser, builds, Docker or execution provenance.
    module = (SCRIPT.parents[1] / "web/scripts/contract-c2-support.mjs").as_uri()
    program = f"""
      import * as s from {json.dumps(module)};
      import {{createHash}} from 'node:crypto';
      const hash=b=>createHash('sha256').update(b).digest('hex');
      const files={{}};
      const tools={{node:'v24.14.0',playwright:'1.63.0',
        typescript:'5.9.3',vite:'8.2.0'}};
      const packages=Object.fromEntries(['playwright','typescript','vite']
        .map(n=>['node_modules/'+n,{{version:tools[n]}}]));
      files['web/package-lock.json']=JSON.stringify({{packages}});
      files['web/package.json']='{{}}'; files['web/src/App.tsx']='fixture';
      const item=(path)=>({{path,size:Buffer.byteLength(files[path]),
        sha256:hash(files[path])}});
      const source=Object.keys(files).map(item)
        .sort((a,b)=>a.path.localeCompare(b.path));
      const builds=Object.entries(s.variants).map(([variant,bits])=>{{
        files['builds/'+variant+'/index.html']='fixture';
        files['builds/'+variant+'/app.js']='fixture';
        const assets=['builds/'+variant+'/index.html',
          'builds/'+variant+'/app.js'].map(item);
        return {{variant,flags:{{...Object.fromEntries([
          'RESET_WORKBENCH','PUBLIC_SHARING','PRIVATE_REVIEW','PRIVATE_AI']
          .map((n,i)=>['VITE_'+n,String(bits[i])])),DRAGON_API_PROXY:'http://127.0.0.1:1'}},
          assets,assetsSha256:s.digest(assets),sourceSha256:s.digest(source),lockSha256:source.find(f=>f.path==='web/package-lock.json').sha256,tools}};
      }});
      const cells=s.expectedCells().map(c=>{{
        const identity=c.surface==='review'?{{
          kind:'LOCAL',recordId:'note',revision:1,...s.publication}}:
          {{kind:'PUB',...s.publication,targets:s.targetSets[c.surface]}};
        let download;
        if(c.surface==='review') download={{
          filename:'dragon-radar-review-2026-11-19.json',rowCount:1,verified:true,
          decoded:JSON.stringify({{format_version:1,notes:[{{note_id:'note',current_revision:1,snapshot_id:identity.snapshotId,trade_date:identity.date}}],
            revisions:[{{note_id:'note',revision:1,content:{{title:'title',content:'body'}}}}]}})}};
        else {{
          const headers=[...s.metadataColumns,...s.dataColumns[c.surface]];
          const targets=c.surface==='stock'?Array(22).fill('TEST001'):identity.targets;
          const rows=targets.map(t=>{{
            const r=Object.fromEntries(headers.map(h=>[h,'']));
            Object.assign(r,{{snapshot_id:identity.snapshotId,trade_date:identity.date}});
            if(c.surface==='news') r.article_id=t;
            else if(c.surface==='regulation')
              [r.record_type,r.rule_id,r.security_id]=t.split('/');
            else r.security_id=t; return r;}});
          const scope={{overview:'overview-current-filter',
            news:'news-current-page',leaders:'leaders-current-filter',
            analysis:'analysis-current-page',stock:'stock-current-filter',regulation:'regulation-current-filter'}}[c.surface];
          download={{filename:'dragon-radar-'+scope+'-'+identity.date+'-00000000.csv',rowCount:rows.length,verified:true,
            expectedRows:rows,decoded:[headers.join(','),...rows.map(r=>headers.map(h=>r[h]).join(','))].join('\\r\\n')}};
        }}
      const nativeGeometry={{innerWidth:c.viewport.width,
        innerHeight:c.viewport.height,outerWidth:1600,outerHeight:1200}};
        return {{...c,identity,download,measured:c.viewport,nativeGeometry,
          changedGeometry:{{...nativeGeometry,innerWidth:Math.round(c.viewport.width/c.zoom),innerHeight:Math.round(c.viewport.height/c.zoom)}},
          receipt:{{requested:c.zoom,actual:c.zoom,tabId:7,scope:'chrome.tabs',browser:'153.0.8010.12',
            appUrl:'http://127.0.0.1:'+{{public:4171,local:4172,owner:4173}}[c.variant]+'/'}},
          operation:'parser fixture',outcome:'passed',
          readback:c.surface==='review'?{{
            recordId:'note',revision:1,title:'title',body:'body',reloaded:true
          }}:undefined,
          reading:{{text:'body',color:'black',background:'white',contrast:5,rootWidth:375,rootScroll:375,tables:[],scrollProof:[]}},
          cleanup:{{restored:1,closed:true,profileRemoved:true}},
          build:{{variant:c.variant,assetsSha256:builds.find(b=>b.variant===c.variant).assetsSha256}}}};
      }});
      for(const [path,value] of Object.entries({{
        'source.json':source,'builds.json':builds,
        'matrix.json':cells,'tools.json':tools,
        'zoom-smoke.json':{{outcome:'passed',browser:'153.0.8010.12',
          zoom:{{requested:2,actual:2,tabId:7}},native:{{innerWidth:768,outerWidth:1000}},
          changed:{{innerWidth:384,innerHeight:512,outerWidth:1000}},
          cleanup:{{restored:1,closed:true,profileRemoved:true}}}},
        'public-review-boundary.json':{{outcome:'passed'}}}}))
        files[path]=JSON.stringify(value);
      console.log(JSON.stringify(files));
    """
    output = subprocess.run(
        ["node", "--input-type=module", "-e", program],
        cwd=SCRIPT.parents[1],
        text=True,
        capture_output=True,
        check=True,
    )
    files = {path: value.encode() for path, value in json.loads(output.stdout).items()}
    raw = {
        "schema": "contract-c5-native-c2-v1",
        "runId": tmp_path.name,
        "argv": [],
        "startedAt": "2026-11-20T00:00:00Z",
        "finishedAt": "2026-11-20T00:00:01Z",
        "scope": "C2 matrix and lifecycle (mocked HTTP, not C1 TLS or C4)",
        "cells": 320,
        "fullMatrix": True,
        "outcome": "passed",
        "cleanup": {"runId": tmp_path.name, "id": "a" * 64, "containerRemoved": True},
    }
    files["cleanup.json"] = json.dumps(raw["cleanup"]).encode()
    files["matrix-manifest.json"] = json.dumps(
        {
            "runId": tmp_path.name,
            **{k: k + ".json" for k in ("source", "builds", "matrix")},
            **{
                k + "Sha256": hashlib.sha256(files[k + ".json"]).hexdigest()
                for k in ("source", "builds", "matrix")
            },
        }
    ).encode()
    files["commands.json"] = json.dumps(
        [
            {
                "command": "docker",
                "args": [
                    "exec",
                    "playwright",
                    "test",
                    "--config",
                    "playwright.contract-c2.config.ts",
                ],
                "status": 0,
                "durationMs": 1,
                "stdout": "166 passed\n",
                "stderr": "",
            }
        ]
    ).encode()
    return raw, files


@pytest.mark.parametrize(
    "mutation",
    [
        "valid",
        "zoom",
        "matrix",
        "size",
        "source",
        "counts",
        "stderr",
        "reuse",
        "smoke-receipt",
    ],
)
def test_c5_c2_complete_native_archive(tmp_path, mutation):
    raw, files = c2_fixture(tmp_path)
    if mutation in {"zoom", "matrix"}:
        cells = json.loads(files["matrix.json"])
        if mutation == "zoom":
            cells[1]["receipt"]["actual"] = 1
        else:
            cells.pop()
        files["matrix.json"] = json.dumps(cells).encode()
        manifest = json.loads(files["matrix-manifest.json"])
        manifest["matrixSha256"] = hashlib.sha256(files["matrix.json"]).hexdigest()
        files["matrix-manifest.json"] = json.dumps(manifest).encode()
    elif mutation == "size":
        files["builds/public/app.js"] += b"tampered"
    elif mutation == "source":
        files["web/src/App.tsx"] += b"tampered"
    elif mutation == "counts":
        commands = json.loads(files["commands.json"])
        commands[0]["stdout"] = '{"status":"passed"}'
        files["commands.json"] = json.dumps(commands).encode()
    elif mutation == "stderr":
        commands = json.loads(files["commands.json"])
        commands[0]["stderr"] = "1 failed\n"
        files["commands.json"] = json.dumps(commands).encode()
    elif mutation == "reuse":
        files["build-reuse.json"] = b"{}"
    elif mutation == "smoke-receipt":
        files["zoom-smoke.json"] = b'{"outcome":"passed","browser":"153.0.8010.12"}'
    errors = VERIFIER["_native_contract_errors"](
        "frontend_contract_c2", raw, files, json.loads(files["source.json"])
    )
    assert bool(errors) is (mutation != "valid"), errors


def native_observation_fixture(tmp_path, gate, commands=None):
    base = tmp_path / gate
    base.mkdir(exist_ok=True)
    native = VERIFIER["_contract_parent"](gate) / f"fixture-{gate}"
    if gate == "frontend_five_builds":
        raw, files = five_fixture(native)
        source = []
        raw_name = "run.json"
    elif gate == "frontend_contract_c2":
        raw, files = c2_fixture(native)
        source = json.loads(files["source.json"])
        raw_name = "result.json"
    else:
        raw, files = c3_fixture(native)
        source = []
        raw_name = "manifest.json"
    window = {"started_at": "2026-11-20T00:00:00Z", "ended_at": "2026-11-20T00:00:01Z"}
    if commands:
        window = {
            "started_at": commands[0]["started_at"],
            "ended_at": commands[-1]["ended_at"],
        }
        raw["startedAt"], raw["finishedAt"] = window["started_at"], window["ended_at"]
    files[raw_name] = json.dumps(raw).encode()
    snapshots = {}
    for path, data in files.items():
        target = base / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        snapshots[path] = artifact(target)
    source_paths = {item["path"] for item in source}
    native_commands = VERIFIER["_native_commands"](gate, files)
    logs = []
    for index, command in enumerate(native_commands):
        streams = {}
        for stream in ("stdout", "stderr"):
            path = base / f"native-{index}-{stream}.log"
            path.write_bytes(command[stream].encode())
            streams[stream] = artifact(path)
        logs.append(streams)
    return {
        "run_path": str(native),
        "raw_artifact": snapshots[raw_name],
        "files": {p: a for p, a in snapshots.items() if p not in source_paths},
        "source_before": source,
        "source_after": source,
        "source_artifacts": {p: snapshots[p] for p in source_paths},
        "observed_counts": VERIFIER["_native_contract_counts"](
            VERIFIER["_native_commands"](gate, files)
        ),
        "execution_window": window,
        "native_logs": logs,
        "errors": [],
    }


@dataclass(frozen=True)
class FakeRunResult:
    started_at: datetime
    ended_at: datetime
    exit_status: int
    stdout: bytes
    stderr: bytes = b""
    timed_out: bool = False


class RecordingRunner:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []

    def run(self, *, argv, cwd, environment, timeout_seconds):
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "environment": environment,
                "timeout_seconds": timeout_seconds,
            }
        )
        return next(self.results)


def invoke(tmp_path, *args):
    output = tmp_path / "report.json"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--output", str(output)],
        cwd=SCRIPT.parents[1],
        text=True,
        capture_output=True,
        check=False,
    )
    return result, output


def git_head():
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=SCRIPT.parents[1],
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def artifact(path):
    content = path.read_bytes()
    return {
        "path": str(path),
        "sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
    }


def command_record(tmp_path, gate, index, spec, *, skipped=0, exit_status=0):
    log = tmp_path / f"{gate}-{index}.log"
    log.write_text(f"{gate}: independently generated output\n", encoding="utf-8")
    if gate in C5_GATES:
        stderr = tmp_path / f"{gate}-{index}.stderr.log"
        stderr.write_bytes(b"")
        return {
            "argv": list(spec["command"]),
            "cwd": spec["cwd"],
            "environment_class": spec["environment_class"],
            "started_at": "2026-11-20T00:00:00Z",
            "ended_at": "2026-11-20T00:00:01Z",
            "exit_status": exit_status,
            "timed_out": False,
            "observed_counts": {
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "output_lines": 1,
            },
            "stdout_artifact": artifact(log),
            "stderr_artifact": artifact(stderr),
            "errors": [],
        }
    return {
        "argv": list(spec["command"]),
        "cwd": spec["cwd"],
        "environment_class": spec.get("environment_class", "default"),
        "exit_status": exit_status,
        "timed_out": False,
        "observed_counts": {
            "passed": 0 if gate in VERIFIER["BUILD_GATES"] else int(exit_status == 0),
            "failed": 0 if gate in VERIFIER["BUILD_GATES"] else int(exit_status != 0),
            "skipped": skipped,
            "output_lines": 1,
        },
        "artifact": artifact(log),
    }


def performance_raw():
    buffer_counts = {
        "shared_hit_blocks": 2,
        "shared_read_blocks": 0,
        "shared_dirtied_blocks": 0,
        "shared_written_blocks": 0,
        "local_hit_blocks": 0,
        "local_read_blocks": 0,
        "local_dirtied_blocks": 0,
        "local_written_blocks": 0,
        "temp_read_blocks": 0,
        "temp_written_blocks": 0,
    }
    paths = (
        "/api/snapshots/{id}",
        "/api/market/overview",
        "/api/rank/range",
        "/api/stock/{id}",
    )
    normalized_sql = (
        "SELECT publications.id FROM publications WHERE publications.id = %(id)s",
        "SELECT payload FROM publication_results WHERE publication_id = %(id)s",
        "SELECT source_id FROM source_dependencies WHERE publication_id = %(id)s",
        "SELECT id FROM withdrawal_records WHERE source_id = %(source_id)s",
        "SELECT withdrawal_id FROM withdrawal_dependencies "
        "WHERE archive_id = %(archive_id)s",
    )
    shape_hashes = {
        statement: hashlib.sha256(statement.encode("utf-8")).hexdigest()
        for statement in normalized_sql
    }
    generic_lookup_hash = shape_hashes[normalized_sql[0]]
    projection_hashes = sorted(set(shape_hashes.values()) - {generic_lookup_hash})
    runs = [
        {
            "round": index,
            "cache_condition": ("steady_state_warmup_gc_fenced_caches_uncontrolled"),
            "request_count": 20,
            "concurrency": 20,
            "successful": 20,
            "error_rate": 0.0,
            "p50_seconds": 0.08,
            "p95_seconds": 0.15,
            "max_seconds": 0.25,
            "wall_seconds": 0.35,
            "process_cpu_seconds": 0.15,
            "peak_memory_bytes": 100,
            "rss_bytes": 100,
            "memory_measurement": "test",
            "sql_statement_count": 100,
        }
        for index in range(1, 4)
    ]
    raw = {
        "fixture": {
            "kind": "synthetic",
            "counts": {"securities": 100, "trading_sessions": 61},
            "data_volume": {"market_archive_bytes": 1},
        },
        "environment": {
            "postgresql": "17",
            "os_cold_cache_controlled": False,
            "gc_fenced": True,
            "cache_claim": (
                "multi_wave_warmup_then_gc_fenced_measured_caches_uncontrolled"
            ),
        },
        "warmup": {
            "paths": [
                "/api/snapshots/{id}",
                "/api/market/overview",
                "/api/rank/range",
                "/api/stock/{id}",
            ],
            "wave_count": 3,
            "request_count": 60,
            "concurrency": 20,
            "successful": 60,
        },
        "runs": runs,
        "aggregate": {
            "round_count": 3,
            "request_count": 60,
            "successful": 60,
            "error_rate": 0.0,
            "p50_seconds": 0.08,
            "p95_seconds": 0.15,
            "max_seconds": 0.25,
            "wall_seconds": 1.05,
            "process_cpu_seconds": 0.45,
        },
        "async_work": {
            "synthetic": True,
            "label": "controlled_worker_delay",
            "submission_seconds": 0.1,
            "submitted_status": "queued",
            "worker_elapsed_seconds": 5.1,
            "status": "succeeded",
        },
        "research_concurrent_load": {
            "synthetic": True,
            "label": "real_engine_repeated_until_public_rounds_finish",
            "worker": "ResearchBacktestWorker",
            "submitted_status": "queued",
            "status": "succeeded",
            "config_hash": "a" * 64,
            "result_config_hash": "a" * 64,
            "engine_iterations": 1,
            "checkpoint_count": 183,
            "securities": 100,
            "trading_sessions": 61,
            "runs": [
                {
                    **run,
                    "worker_active_before": True,
                    "worker_active_after": True,
                    "checkpoint_count_before": run["round"],
                    "checkpoint_count_after": run["round"] + 1,
                    "path_metrics": {
                        path: {
                            "request_count": 5,
                            "successful": 5,
                            "p50_seconds": 0.08,
                            "p95_seconds": 0.15,
                            "max_seconds": 0.25,
                        }
                        for path in paths
                    },
                }
                for run in runs
            ],
        },
        "observed_query_shapes": {
            shape_hashes[statement]: {
                "normalized_sql": statement,
                "verb": "SELECT",
                "relations": [
                    statement.split(" FROM ", maxsplit=1)[1].split(maxsplit=1)[0]
                ],
                "plan_role": (
                    "generic_publication_lookup"
                    if shape_hashes[statement] == generic_lookup_hash
                    else "payload_projection_read"
                ),
                "endpoint_observations": {
                    path: {
                        "count": 15,
                        "total_seconds": 0.15,
                        "min_seconds": 0.005,
                        "max_seconds": 0.02,
                    }
                    for path in paths
                },
            }
            for statement in normalized_sql
        },
        "endpoint_shape_hashes": {
            path: sorted(shape_hashes.values()) for path in paths
        },
        "query_attribution_groups": [
            {
                "scope": "shared_repository_projection",
                "endpoints": sorted(paths),
                "sql_hashes": sorted(shape_hashes.values()),
            }
        ],
        "application_state_before": {"table": {"rows": 1, "fingerprint": "a"}},
        "application_state_after": {"table": {"rows": 1, "fingerprint": "a"}},
        "query_plan_evidence": {
            digest: {
                "status": "explained",
                "sql_relations": [
                    statement.split(" FROM ", maxsplit=1)[1].split(maxsplit=1)[0]
                ],
                "plan": {
                    "relations": [
                        statement.split(" FROM ", maxsplit=1)[1].split(maxsplit=1)[0]
                    ],
                    "indexes": [f"{relation}_test_idx"],
                    "nodes": ["Index Scan"],
                    "node_count": 1,
                    "buffers": buffer_counts,
                },
            }
            for statement, digest in shape_hashes.items()
            for relation in [
                statement.split(" FROM ", maxsplit=1)[1].split(maxsplit=1)[0]
            ]
            if digest in projection_hashes
        },
    }
    research = raw["research_concurrent_load"]
    research.update(
        sql_attribution="CURRENT_PUBLIC_PATH",
        worker_sql_context=None,
        stable_state_excluded_tables=[
            "research_backtest_cache",
            "research_backtest_runs",
        ],
        application_state_before={
            **{
                f"stable_{index}": {"rows": 1, "fingerprint": "a" * 32}
                for index in range(9)
            },
            "research_backtest_runs": {"rows": 1, "fingerprint": "b" * 32},
            "research_backtest_cache": {"rows": 0, "fingerprint": "c" * 32},
        },
    )
    research["application_state_after"] = deepcopy(research["application_state_before"])
    research["application_state_after"]["research_backtest_runs"]["fingerprint"] = (
        "d" * 32
    )
    research["application_state_after"]["research_backtest_cache"]["rows"] = 1
    raw["application_state_before"] = deepcopy(research["application_state_before"])
    raw["application_state_after"] = deepcopy(raw["application_state_before"])
    for run in research["runs"]:
        run.update(
            latencies_seconds=[0.08] * 10 + [0.15] * 9 + [0.25],
            sql_write_count=0,
            observed_query_shapes=deepcopy(raw["observed_query_shapes"]),
            endpoint_shape_hashes=deepcopy(raw["endpoint_shape_hashes"]),
            query_attribution_groups=deepcopy(raw["query_attribution_groups"]),
        )
        for shape in run["observed_query_shapes"].values():
            for timing in shape["endpoint_observations"].values():
                timing.update(count=5, total_seconds=0.05)
        for metric in run["path_metrics"].values():
            metric["latencies_seconds"] = [0.08, 0.08, 0.15, 0.15, 0.25]
            metric["p50_seconds"] = 0.15
            metric["p95_seconds"] = 0.25
        # The round latency list is the exact concatenation of its path samples.
        run["latencies_seconds"] = [
            latency
            for metric in run["path_metrics"].values()
            for latency in metric["latencies_seconds"]
        ]
        run["p95_seconds"] = 0.25
        run["p50_seconds"] = 0.15
    return raw


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.pop("sql_attribution"),
        lambda value: value.update(sql_attribution="unattributed"),
        lambda value: value.update(worker_sql_context="/api/stock/{id}"),
        lambda value: value.pop("application_state_after"),
        lambda value: value["application_state_after"]["stable_0"].update(rows=2),
        lambda value: value["application_state_after"].pop("stable_0"),
        lambda value: value["application_state_before"]["stable_0"].update(rows=True),
        lambda value: value["stable_state_excluded_tables"].append("stable_0"),
        lambda value: value["runs"][0].pop("observed_query_shapes"),
        lambda value: value["runs"][0].update(sql_statement_count=999),
        lambda value: value["runs"][0].update(sql_statement_count=0),
        lambda value: value["runs"][0].update(sql_write_count=1),
        lambda value: value["runs"][0].update(sql_write_count=False),
        lambda value: value["runs"][0]["query_attribution_groups"][0][
            "endpoints"
        ].pop(),
        lambda value: value["runs"][0]["endpoint_shape_hashes"].update(
            {"/api/stock/{id}": []}
        ),
        lambda value: next(iter(value["runs"][0]["observed_query_shapes"].values()))[
            "endpoint_observations"
        ].update({"unattributed": {"count": 1}}),
        lambda value: next(
            iter(value["runs"][0]["observed_query_shapes"].values())
        ).update(verb="UPDATE"),
        lambda value: value["runs"][0].pop("latencies_seconds"),
        lambda value: value["runs"][0]["latencies_seconds"].__setitem__(0, 10),
        lambda value: value["runs"][0].update(concurrency=20.0),
        lambda value: value["runs"][0]["path_metrics"]["/api/stock/{id}"].update(
            request_count=5.0
        ),
        lambda value: value["application_state_after"]["stable_0"].update(
            fingerprint="not-an-md5"
        ),
        lambda value: value["runs"][0]["path_metrics"]["/api/stock/{id}"][
            "latencies_seconds"
        ].__setitem__(0, float("nan")),
        lambda value: next(iter(value["runs"][0]["observed_query_shapes"].values()))[
            "endpoint_observations"
        ]["/api/stock/{id}"].update(count=True),
    ],
)
def test_research_sql_and_stable_state_guard_rejects_corruption(mutation):
    value = performance_raw()["research_concurrent_load"]
    assert VERIFIER["_research_load_errors"](value) == []
    mutation(value)
    assert VERIFIER["_research_load_errors"](value)


def test_research_guard_rejects_legacy_unobserved_999_queries():
    value = performance_raw()["research_concurrent_load"]
    for field in (
        "sql_attribution",
        "worker_sql_context",
        "stable_state_excluded_tables",
        "application_state_before",
        "application_state_after",
    ):
        value.pop(field)
    for run in value["runs"]:
        for field in (
            "latencies_seconds",
            "sql_write_count",
            "observed_query_shapes",
            "endpoint_shape_hashes",
            "query_attribution_groups",
        ):
            run.pop(field)
    value["runs"][0]["sql_statement_count"] = 999
    assert VERIFIER["_research_load_errors"](value)


def test_research_guard_rejects_observed_write_even_with_claimed_zero():
    value = performance_raw()["research_concurrent_load"]
    run = value["runs"][0]
    statement = "UPDATE publications SET status = 'withdrawn'"
    digest = hashlib.sha256(statement.encode()).hexdigest()
    run["observed_query_shapes"][digest] = {
        "normalized_sql": statement,
        "verb": "UPDATE",
        "relations": [],
        "plan_role": None,
        "endpoint_observations": {
            "/api/stock/{id}": {
                "count": 1,
                "total_seconds": 0.01,
                "min_seconds": 0.01,
                "max_seconds": 0.01,
            }
        },
    }
    run["endpoint_shape_hashes"]["/api/stock/{id}"].append(digest)
    run["endpoint_shape_hashes"]["/api/stock/{id}"].sort()
    run["query_attribution_groups"] = VERIFIER["_attribution_groups"](
        {path: set(hashes) for path, hashes in run["endpoint_shape_hashes"].items()}
    )
    run["sql_statement_count"] += 1

    assert any(
        "write" in error.lower() for error in VERIFIER["_research_load_errors"](value)
    )


@pytest.mark.parametrize("raise_in_window", [False, True])
def test_public_sql_listener_captures_gets_not_worker_context_and_always_detaches(
    monkeypatch, raise_in_window
):
    from types import SimpleNamespace

    harness = runpy.run_path(
        str(SCRIPT.parents[1] / "tests/performance/test_reset_queries.py")
    )
    capture = harness["_capture_public_sql"]
    current_path = harness["CURRENT_PUBLIC_PATH"]
    assert current_path.get() is None
    listeners = {}
    engine = object()
    captured = []

    def listen(actual_engine, name, callback):
        assert actual_engine is engine
        listeners[name] = callback

    def remove(actual_engine, name, callback):
        assert actual_engine is engine
        assert listeners.pop(name) is callback

    monkeypatch.setattr(harness["event"], "listen", listen)
    monkeypatch.setattr(harness["event"], "remove", remove)

    def emit(statement, path):
        context = SimpleNamespace()
        token = current_path.set(path)
        try:
            listeners["before_cursor_execute"](
                None, None, statement, {}, context, False
            )
        finally:
            current_path.reset(token)
        listeners["after_cursor_execute"](None, None, statement, {}, context, False)

    def exercise():
        with capture(engine, captured):
            emit("UPDATE research_backtest_runs SET status = 'succeeded'", None)
            for path in harness["MEASURED_PATHS"]:
                emit("SELECT id FROM publications", path)
            emit("DELETE FROM publications", "/api/stock/{id}")
            emit("SELECT id FROM publications", "unattributed")
            if raise_in_window:
                raise RuntimeError("request failed")

    if raise_in_window:
        with pytest.raises(RuntimeError, match="request failed"):
            exercise()
    else:
        exercise()
    assert listeners == {}
    assert len(captured) == 6
    assert {item["verb"] for item in captured} == {"SELECT", "DELETE"}
    assert all(item["path"] is not None for item in captured)
    assert all(item["duration_seconds"] >= 0 for item in captured)
    shapes = harness["_observed_query_shapes"](captured)
    assert all(harness["_endpoint_shape_hashes"](shapes).values())


@pytest.mark.parametrize(
    "field",
    [
        "sql_attribution",
        "application_state_after",
        "stable_state_excluded_tables",
        "runs",
    ],
)
def test_full_raw_artifact_binds_concurrent_sql_and_stable_state(tmp_path, field):
    raw = performance_raw()
    path = tmp_path / "performance.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    observations = {
        "raw_artifact": artifact(path),
        **{
            key: deepcopy(raw[key])
            for key in (
                "warmup",
                "runs",
                "aggregate",
                "fixture",
                "environment",
                "research_concurrent_load",
            )
        },
    }
    assert VERIFIER["_raw_performance"](observations)[1] == []
    observations["research_concurrent_load"].pop(field)
    assert any(
        "does not match the raw artifact" in error
        for error in VERIFIER["_raw_performance"](observations)[1]
    )
    raw["research_concurrent_load"].pop(field)
    path.write_text(json.dumps(raw), encoding="utf-8")
    observations["raw_artifact"] = artifact(path)
    assert VERIFIER["_raw_performance"](observations)[1]


def test_concurrent_fingerprints_cannot_omit_a_stable_baseline_table():
    raw = performance_raw()
    for phase in ("before", "after"):
        raw["research_concurrent_load"][f"application_state_{phase}"].pop("stable_0")
    assert any(
        "full public baseline" in error
        for error in VERIFIER["_performance_errors"](raw)
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda raw: raw.pop("research_concurrent_load"),
        lambda raw: raw["research_concurrent_load"].update(status="failed"),
        lambda raw: raw["research_concurrent_load"].update(engine_iterations=0),
        lambda raw: raw["research_concurrent_load"].update(result_config_hash="b" * 64),
        lambda raw: raw["research_concurrent_load"]["runs"][0].update(
            worker_active_after=False
        ),
        lambda raw: raw["research_concurrent_load"]["runs"][0].update(
            checkpoint_count_after=1
        ),
        lambda raw: raw["research_concurrent_load"]["runs"][0].update(concurrency=19),
        lambda raw: raw["research_concurrent_load"]["runs"][0].update(
            p95_seconds=2.01, max_seconds=2.01
        ),
        lambda raw: raw["research_concurrent_load"]["runs"][0]["path_metrics"][
            "/api/stock/{id}"
        ].update(p95_seconds=2.01, max_seconds=2.01),
        lambda raw: raw["research_concurrent_load"].update(
            checkpoint_count=float("nan")
        ),
    ],
)
def test_performance_contract_rejects_missing_or_invalid_concurrent_research(mutation):
    raw = performance_raw()
    mutation(raw)
    validate = VERIFIER["_research_load_errors"]
    assert validate(raw.get("research_concurrent_load"))


def evidence_manifest(tmp_path):
    raw_path = tmp_path / "performance.json"
    raw = performance_raw()
    raw_path.write_text(json.dumps(raw), encoding="utf-8")
    performance_commands = [
        command_record(tmp_path, "performance", index, spec)
        for index, spec in enumerate(GATE_SPECS["performance"], start=1)
    ]
    records = []
    for gate in REQUIRED_GATES:
        specs = GATE_SPECS.get(gate, GATE_SPECS["performance"])
        commands = (
            deepcopy(performance_commands)
            if gate in {"public_no_write", "async_over_five_seconds"}
            else [
                command_record(tmp_path, gate, index, spec)
                for index, spec in enumerate(specs, start=1)
            ]
        )
        observations = {}
        if gate == "performance":
            observations = {
                "raw_artifact": artifact(raw_path),
                "warmup": raw["warmup"],
                "runs": raw["runs"],
                "aggregate": raw["aggregate"],
                "fixture": raw["fixture"],
                "environment": raw["environment"],
                "research_concurrent_load": raw["research_concurrent_load"],
            }
        elif gate == "public_no_write":
            observations = {
                "sql_statement_count": sum(
                    timing["count"]
                    for shape in raw["observed_query_shapes"].values()
                    for timing in shape["endpoint_observations"].values()
                ),
                "sql_write_count": 0,
                "fingerprints_equal": True,
                "application_table_count": len(raw["application_state_before"]),
                "endpoint_shape_hashes": raw["endpoint_shape_hashes"],
                "query_attribution_groups": raw["query_attribution_groups"],
                "query_plan_evidence": raw["query_plan_evidence"],
            }
        elif gate == "async_over_five_seconds":
            observations = raw["async_work"]
        elif gate == "recovery_drills":
            observations = {"drills": list(RECOVERY_DRILLS)}
        elif gate in C5_GATES:
            observations = native_observation_fixture(tmp_path, gate)
        records.append(
            {"gate_id": gate, "commands": commands, "observations": observations}
        )
    return {
        "schema": "dragon-radar.task20-evidence",
        "schema_version": 3,
        "mode": "full",
        "generated_at": "2026-10-08T00:00:00+00:00",
        "tested_commit": git_head(),
        "environment": {
            "platform": "test",
            "python": "3.12",
            "node": "22",
            "postgresql_evidence_available": True,
        },
        "repository": {
            "before": {
                "head": git_head(),
                "tracked_clean": True,
                "disallowed_changes": [],
            },
            "after": {
                "head": git_head(),
                "tracked_clean": True,
                "disallowed_changes": [],
            },
        },
        "records": records,
    }


def write_manifest(tmp_path, manifest):
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_count_parser_uses_test_count_from_ansi_colored_output():
    count_output = VERIFIER["_counts"]
    output = (
        "\x1b[32m1 passed\x1b[39m\n"
        "\x1b[2mTests\x1b[22m \x1b[1m\x1b[32m14 passed\x1b[39m"
    )

    assert count_output(output, 0)["passed"] == 14


def test_count_parser_maps_node_test_tap_block_without_key_error():
    # `npm test` ends with the node:test gates, whose TAP summary emits
    # "# pass" / "# fail" rather than pytest's "passed" / "failed"; the
    # parser must normalize both aliases (regression: KeyError "pass"
    # crashed the harness after the frontend_tests gate).
    count_output = VERIFIER["_counts"]
    output = "\n".join(
        [
            "Test Files  32 passed",
            "Tests  1025 passed",
            "1..10",
            "# tests 10",
            "# pass 10",
            "# fail 0",
            "# cancelled 0",
            "# skipped 0",
            "# todo 0",
            "# duration_ms 88.294201",
        ]
    )

    counts = count_output(output, 0, fallback_from_exit=False)

    assert counts["passed"] == 1025
    assert counts["failed"] == 0
    assert counts["skipped"] == 0


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("passed", {"passed": 1, "failed": 0}),
        ("failed", {"passed": 0, "failed": 1}),
    ],
)
def test_count_parser_uses_machine_readable_status(status, expected):
    count_output = VERIFIER["_counts"]

    counts = count_output(
        json.dumps({"project": "task20", "status": status}),
        0,
        fallback_from_exit=False,
    )

    assert counts["passed"] == expected["passed"]
    assert counts["failed"] == expected["failed"]


def test_allowlisted_command_graph_is_immutable():
    with pytest.raises(TypeError):
        GATE_SPECS["full_backend"] = ()
    with pytest.raises(FrozenInstanceError):
        GATE_SPECS["full_backend"][0].timeout_seconds = 1
    assert isinstance(GATE_SPECS["full_backend"][0]["command"], tuple)


@pytest.mark.parametrize(
    ("status_lines", "expected_changes"),
    [
        ([], []),
        (["?? .temp/acceptance/result.json"], []),
        (["?? .temp/result.json", "?? docs/untracked.md"], ["?? docs/untracked.md"]),
        ([" M src/dragon_radar/api.py"], [" M src/dragon_radar/api.py"]),
        ([" M .temp/tracked.json"], [" M .temp/tracked.json"]),
    ],
)
def test_repository_state_ignores_only_untracked_temp(status_lines, expected_changes):
    classify = VERIFIER["_repository_state_from_status"]

    state = classify("1" * 40, status_lines)

    assert state["tracked_clean"] is (not expected_changes)
    assert state["disallowed_changes"] == expected_changes


def test_repository_evidence_requires_stable_clean_head():
    errors = VERIFIER["_repository_errors"]
    clean = {
        "head": "1" * 40,
        "tracked_clean": True,
        "disallowed_changes": [],
    }

    assert errors(clean, clean) == []
    assert any(
        "HEAD changed" in error for error in errors(clean, {**clean, "head": "2" * 40})
    )
    assert any(
        "not clean" in error
        for error in errors(
            clean,
            {
                **clean,
                "tracked_clean": False,
                "disallowed_changes": [" M README.md"],
            },
        )
    )


def test_execution_refuses_dirty_repository_before_running(tmp_path, monkeypatch):
    run_gates = VERIFIER["_run_gates"]
    monkeypatch.setitem(
        run_gates.__globals__,
        "_repository_state",
        lambda: {
            "head": git_head(),
            "tracked_clean": False,
            "disallowed_changes": [" M README.md"],
        },
    )
    runner = RecordingRunner([])

    with pytest.raises(RuntimeError, match="preflight.*not clean"):
        run_gates("focused", tmp_path, runner)

    assert runner.calls == []


def test_subprocess_runner_resolves_windows_command_shim(monkeypatch, tmp_path):
    runner = VERIFIER["SubprocessRunner"]()
    run = VERIFIER["SubprocessRunner"].run
    calls = []

    monkeypatch.setattr(
        run.__globals__["shutil"],
        "which",
        lambda command: "C:/Program Files/nodejs/npm.cmd",
    )

    def completed(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")

    monkeypatch.setattr(run.__globals__["subprocess"], "run", completed)

    result = runner.run(
        argv=("npm", "--version"),
        cwd=tmp_path,
        environment={},
        timeout_seconds=5,
    )

    assert calls[0][0] == ("C:/Program Files/nodejs/npm.cmd", "--version")
    assert calls[0][1]["shell"] is False
    assert result.exit_status == 0


def test_evidence_artifact_snapshot_is_immutable_and_content_addressed(tmp_path):
    snapshot_artifact = VERIFIER["_snapshot_artifact"]
    source = tmp_path / "performance.json"
    source.write_bytes(b'{"run":"first"}')

    recorded = snapshot_artifact(source, tmp_path / "artifacts")
    source.write_bytes(b'{"run":"overwritten"}')
    snapshot = Path(recorded["path"])

    assert snapshot.read_bytes() == b'{"run":"first"}'
    assert snapshot.name == f"reset-performance-{recorded['sha256']}.json"
    assert recorded["bytes"] == len(b'{"run":"first"}')


def test_performance_contract_requires_realistic_warmed_multi_round_fixture():
    errors = VERIFIER["_performance_errors"]
    valid = performance_raw()

    assert errors(valid) == []

    undersized = deepcopy(valid)
    undersized["fixture"]["counts"]["securities"] = 99
    assert any("100 securities" in error for error in errors(undersized))

    false_cold = deepcopy(valid)
    false_cold["runs"][0]["cache_condition"] = "cold_process"
    assert any("cold" in error.lower() for error in errors(false_cold))

    legacy_run_label = deepcopy(valid)
    legacy_run_label["runs"][0]["cache_condition"] = "post_warmup_caches_uncontrolled"
    assert any("cache claim" in error.lower() for error in errors(legacy_run_label))

    single_wave_warmup = deepcopy(valid)
    single_wave_warmup["warmup"] = {
        "paths": valid["warmup"]["paths"],
        "request_count": 20,
        "concurrency": 20,
        "successful": 20,
    }
    assert any("warmup" in error.lower() for error in errors(single_wave_warmup))

    inconsistent_warmup = deepcopy(valid)
    inconsistent_warmup["warmup"]["request_count"] = 40
    assert any("warmup" in error.lower() for error in errors(inconsistent_warmup))

    missing_gc_fence = deepcopy(valid)
    del missing_gc_fence["environment"]["gc_fenced"]
    assert any("gc" in error.lower() for error in errors(missing_gc_fence))

    disabled_gc_fence = deepcopy(valid)
    disabled_gc_fence["environment"]["gc_fenced"] = False
    assert any("gc" in error.lower() for error in errors(disabled_gc_fence))

    legacy_cache_claim = deepcopy(valid)
    legacy_cache_claim["environment"]["cache_claim"] = (
        "warmup_then_measured_caches_uncontrolled"
    )
    assert any("cache claim" in error.lower() for error in errors(legacy_cache_claim))

    no_aggregate = deepcopy(valid)
    del no_aggregate["aggregate"]
    assert any("aggregate" in error.lower() for error in errors(no_aggregate))


def test_performance_contract_rejects_endpoint_map_not_matching_observed_shapes():
    errors = VERIFIER["_performance_errors"]
    valid = performance_raw()

    hard_coded = deepcopy(valid)
    hard_coded["endpoint_shape_hashes"]["/api/market/overview"] = [
        next(iter(valid["observed_query_shapes"]))
    ]

    assert any("observed shape set" in error.lower() for error in errors(hard_coded))


def test_performance_contract_rejects_legacy_distinct_endpoint_representatives():
    errors = VERIFIER["_performance_errors"]
    legacy = performance_raw()
    hashes = iter(legacy["observed_query_shapes"])
    legacy["measured_path_explains"] = {
        path: {"sql_sha256": next(hashes)} for path in legacy["endpoint_shape_hashes"]
    }

    assert any("legacy" in error.lower() for error in errors(legacy))


def test_performance_contract_rejects_endpoint_plan_representatives():
    errors = VERIFIER["_performance_errors"]
    fabricated = performance_raw()
    hashes = iter(fabricated["observed_query_shapes"])
    fabricated["endpoint_plans"] = {
        path: {"sql_sha256": next(hashes)}
        for path in fabricated["endpoint_shape_hashes"]
    }

    assert any("field" in error.lower() for error in errors(fabricated))


def test_performance_contract_rejects_tampered_attribution_group():
    errors = VERIFIER["_performance_errors"]
    tampered = performance_raw()
    tampered["query_attribution_groups"][0]["endpoints"].pop()

    assert any("attribution groups" in error.lower() for error in errors(tampered))


def test_performance_contract_rejects_missing_shared_shape_plan():
    errors = VERIFIER["_performance_errors"]
    missing = performance_raw()
    missing["query_plan_evidence"].pop(next(iter(missing["query_plan_evidence"])))

    assert any("plan coverage" in error.lower() for error in errors(missing))


def test_performance_contract_rejects_uncaptured_plan_hash():
    errors = VERIFIER["_performance_errors"]
    uncaptured = performance_raw()
    plan = deepcopy(next(iter(uncaptured["query_plan_evidence"].values())))
    uncaptured["query_plan_evidence"]["f" * 64] = plan

    plan_errors = errors(uncaptured)
    assert any("plan coverage" in error.lower() for error in plan_errors)
    assert any("captured payload projection" in error.lower() for error in plan_errors)


def test_performance_contract_rejects_extra_normalized_plan_relation():
    errors = VERIFIER["_performance_errors"]
    fabricated = performance_raw()
    plan = next(iter(fabricated["query_plan_evidence"].values()))["plan"]
    plan["relations"].append("fabricated_relation")
    plan["relations"].sort()

    assert any("plan relations" in error.lower() for error in errors(fabricated))


def test_performance_contract_rejects_endpoint_without_observed_sql():
    errors = VERIFIER["_performance_errors"]
    fabricated = performance_raw()
    missing_path = "/api/stock/{id}"
    reassigned_path = "/api/snapshots/{id}"
    for shape in fabricated["observed_query_shapes"].values():
        shape["endpoint_observations"].pop(missing_path)
        timing = shape["endpoint_observations"][reassigned_path]
        timing["count"] *= 2
        timing["total_seconds"] *= 2
    fabricated["endpoint_shape_hashes"][missing_path] = []
    fabricated["query_attribution_groups"] = VERIFIER["_attribution_groups"](
        {
            path: set(hashes)
            for path, hashes in fabricated["endpoint_shape_hashes"].items()
        }
    )

    assert any("no observed sql" in error.lower() for error in errors(fabricated))


def test_performance_contract_rejects_fabricated_distinct_endpoint_mappings():
    errors = VERIFIER["_performance_errors"]
    fabricated = performance_raw()
    hashes = iter(fabricated["observed_query_shapes"])
    fabricated["endpoint_shape_hashes"] = {
        path: [next(hashes)] for path in fabricated["endpoint_shape_hashes"]
    }

    mapping_errors = errors(fabricated)
    assert (
        len(
            [error for error in mapping_errors if "observed shape set" in error.lower()]
        )
        == 4
    )


def test_default_full_mode_cannot_self_certify_from_performance_json(tmp_path):
    performance = tmp_path / "performance.json"
    performance.write_text('{"runs":[]}', encoding="utf-8")

    result, output = invoke(tmp_path, "--performance-evidence", str(performance))

    assert result.returncode != 0
    assert not output.exists()
    assert "--performance-evidence" in result.stderr


def test_validate_mode_requires_every_task20_gate_and_never_marks_development_pass(
    tmp_path,
):
    manifest = evidence_manifest(tmp_path)
    manifest["records"] = [
        record for record in manifest["records"] if record["gate_id"] != "full_backend"
    ]
    evidence = write_manifest(tmp_path, manifest)

    result, output = invoke(
        tmp_path,
        "--validate-existing",
        str(evidence),
    )

    assert result.returncode != 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["overall_status"] == "blocked"
    assert report["automated_acceptance"]["status"] == "unverified"
    assert report["integrity_validation"]["status"] == "fail"
    assert report["source"]["trust"] == "INTEGRITY_ONLY"
    assert "development_complete" not in report
    assert report["gates"]["full_backend"]["status"] == "missing"
    assert set(report["gates"]) == set(REQUIRED_GATES)


def record(manifest, gate):
    return next(item for item in manifest["records"] if item["gate_id"] == gate)


@pytest.mark.parametrize(
    ("mutation", "gate"),
    [
        (lambda manifest: manifest.update(schema="wrong"), None),
        (lambda manifest: manifest.update(schema_version=1), None),
        (lambda manifest: manifest.update(mode="focused"), None),
        (lambda manifest: manifest.update(tested_commit="0" * 40), None),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0].update(
                argv=["python", "-c", "print('fabricated')"]
            ),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0].update(
                cwd="web"
            ),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0].update(
                environment_class="private-review"
            ),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0][
                "observed_counts"
            ].update(failed=1),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0][
                "observed_counts"
            ].update(passed=0),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0][
                "observed_counts"
            ].update(passed=2),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0][
                "observed_counts"
            ].update(skipped=1),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0][
                "artifact"
            ].update(sha256="0" * 64),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "full_backend")["commands"][0][
                "artifact"
            ].update(sha256=123),
            "full_backend",
        ),
        (
            lambda manifest: Path(
                record(manifest, "full_backend")["commands"][0]["artifact"]["path"]
            ).unlink(),
            "full_backend",
        ),
        (
            lambda manifest: record(manifest, "performance")["observations"]["runs"][
                0
            ].update(p95_seconds=0.9),
            "performance",
        ),
        (
            lambda manifest: record(manifest, "performance")["observations"]["runs"][
                0
            ].update(error_rate=0.1),
            "performance",
        ),
        (
            lambda manifest: record(manifest, "full_backend").update(status="pass"),
            "full_backend",
        ),
        (
            lambda manifest: manifest["records"].append(
                deepcopy(record(manifest, "full_backend"))
            ),
            "full_backend",
        ),
    ],
)
def test_validate_mode_rejects_adversarial_evidence(tmp_path, mutation, gate):
    manifest = evidence_manifest(tmp_path)
    mutation(manifest)
    evidence = write_manifest(tmp_path, manifest)

    result, output = invoke(
        tmp_path,
        "--validate-existing",
        str(evidence),
    )

    assert result.returncode != 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["automated_acceptance"]["status"] != "pass"
    if gate:
        assert report["gates"][gate]["status"] == "fail"


def test_parent_commit_is_allowed_only_for_strict_evidence_only_head():
    approved = VERIFIER["_approved_tested_commit"]
    parent = "1" * 40
    head = "2" * 40

    assert approved(
        parent,
        head=head,
        parent=parent,
        changed_paths=["docs/acceptance/reset-base.md"],
    ) == (True, "HEAD^")
    assert approved(
        parent,
        head=head,
        parent=parent,
        changed_paths=["README.md", "docs/acceptance/reset-base.md"],
    ) == (False, None)


def test_fabricated_all_pass_json_is_integrity_only_and_cannot_pass_acceptance(
    tmp_path,
):
    # Valid native parser fixtures still have no in-process execution provenance.
    report, validation_status = VERIFIER["_validate_manifest"](
        evidence_manifest(tmp_path)
    )
    report, status = VERIFIER["_integrity_only_report"](
        report,
        validation_status,
        None,
    )

    assert status == 3
    assert report["automated_acceptance"]["status"] == "unverified"
    assert report["integrity_validation"]["status"] == "pass"
    assert report["source"]["trust"] == "INTEGRITY_ONLY"
    assert report["overall_status"] == "blocked"
    assert report["real_input"]["status"] == "blocked"
    assert report["official_rules"]["status"] == "blocked"
    assert report["real_model_evaluation"]["status"] == "blocked"
    assert report["public_sharing_permit"]["status"] == "blocked"
    assert report["shadow_run_20_trading_days"]["status"] == "blocked"
    for gate in REQUIRED_GATES:
        assert report["gates"][gate]["status"] == "pass"
        command = report["gates"][gate]["commands"][0]
        assert command["argv"]
        assert command["exit_status"] == 0
        assert command["observed_counts"]["skipped"] == 0
        if gate in C5_GATES:
            assert command["stdout_artifact"]["sha256"]
            assert command["stderr_artifact"]["sha256"]
        else:
            assert command["artifact"]["sha256"]
        assert command["environment_class"]
    assert report["source"]["tested_commit"] == git_head()
    assert report["source"]["commit_relation"] == "HEAD"
    assert "postgresql+psycopg://" not in json.dumps(report)


def test_self_hashed_logs_and_fake_exit_zero_remain_unverified(tmp_path):
    manifest = evidence_manifest(tmp_path)
    for item in manifest["records"]:
        for command in item["commands"]:
            command["exit_status"] = 0
            command["timed_out"] = False
            command["observed_counts"] = {
                "passed": 1,
                "failed": 0,
                "skipped": 0,
                "output_lines": 1,
            }
    evidence = write_manifest(tmp_path, manifest)

    result, output = invoke(tmp_path, "--validate-existing", str(evidence))

    assert result.returncode != 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["automated_acceptance"]["status"] == "unverified"
    assert report["source"]["trust"] == "INTEGRITY_ONLY"


def test_execution_mode_invokes_exact_allowlisted_graph_and_uses_runner_results(
    tmp_path,
):
    execute = VERIFIER["_execute_gates"]
    specs = [
        spec
        for gate in REQUIRED_GATES
        if gate not in {"public_no_write", "async_over_five_seconds"}
        for spec in GATE_SPECS[gate]
    ]
    started = datetime(2026, 10, 8, tzinfo=UTC)
    results = [
        FakeRunResult(
            started_at=started + timedelta(seconds=index),
            ended_at=started + timedelta(seconds=index + 1),
            exit_status=0,
            stdout=b"1 passed\n",
            stderr=f"runner-stderr-{index}\n".encode(),
        )
        for index in range(len(specs))
    ]
    runner = RecordingRunner(results)

    records = execute("full", tmp_path, runner)

    assert [call["argv"] for call in runner.calls] == [
        tuple(spec["command"]) for spec in specs
    ]
    assert len(records) == len(REQUIRED_GATES)
    first = records[0]["commands"][0]
    assert first["started_at"] == started.isoformat()
    assert first["ended_at"] == (started + timedelta(seconds=1)).isoformat()
    assert Path(first["stdout_artifact"]["path"]).read_bytes() == b"1 passed\n"
    assert Path(first["stderr_artifact"]["path"]).read_bytes() == b"runner-stderr-0\n"


def test_execution_rejects_omitted_command_result(tmp_path):
    execute = VERIFIER["_execute_gates"]
    runner = RecordingRunner([])

    with pytest.raises(RuntimeError, match="did not execute"):
        execute("full", tmp_path, runner)


def test_execution_rejects_exit_zero_with_failed_native_output(tmp_path):
    validate_result = VERIFIER["_command_result_errors"]
    result = FakeRunResult(
        started_at=datetime(2026, 10, 8, tzinfo=UTC),
        ended_at=datetime(2026, 10, 8, 0, 0, 1, tzinfo=UTC),
        exit_status=0,
        stdout=b"1 failed\n",
    )

    errors = validate_result(result, requires_test_counts=True)

    assert any("native output" in error for error in errors)


def test_execution_rejects_exit_zero_without_native_output():
    validate_result = VERIFIER["_command_result_errors"]
    result = FakeRunResult(
        started_at=datetime(2026, 10, 8, tzinfo=UTC),
        ended_at=datetime(2026, 10, 8, 0, 0, 1, tzinfo=UTC),
        exit_status=0,
        stdout=b"",
    )

    errors = validate_result(result, requires_test_counts=True)

    assert any("native output" in error for error in errors)


def test_performance_isolation_factory_is_off_without_explicit_marker():
    factory = VERIFIER["_performance_isolation"]

    assert factory({}) is None
    assert factory({"DRAGON_TASK20_COMPOSE_PROJECT": "dragon-radar-task20-1-1"}) is None


def test_performance_isolation_factory_fails_closed_without_project_or_state(
    tmp_path, monkeypatch
):
    factory = VERIFIER["_performance_isolation"]
    marker = VERIFIER["PERF_ISOLATION_ENV"]
    project_env = VERIFIER["TASK20_COMPOSE_PROJECT_ENV"]
    state_file = tmp_path / "compose.env"
    monkeypatch.setitem(
        VERIFIER["_performance_isolation"].__globals__,
        "TASK20_STACK_ENV_FILE",
        state_file,
    )

    with pytest.raises(RuntimeError, match=project_env):
        factory({marker: "1"})

    with pytest.raises(RuntimeError, match="compose.env"):
        factory({marker: "1", project_env: "dragon-radar-task20-1-1"})

    state_file.write_text("DRAGON_DB_PASSWORD=secret\n", encoding="utf-8")
    isolation = factory({marker: "1", project_env: "dragon-radar-task20-1-1"})
    assert isinstance(isolation, VERIFIER["PrivateStackIsolation"])


def test_private_stack_isolation_runs_compose_stop_and_wait_up_bypassing_runner(
    tmp_path,
):
    root = VERIFIER["ROOT"]
    invoked = []

    def invoke(argv, *, cwd, env, timeout):
        invoked.append({"argv": argv, "cwd": cwd, "env": env, "timeout": timeout})
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    state_file = tmp_path / "compose.env"
    state_file.write_text("DRAGON_DB_PASSWORD=secret\n", encoding="utf-8")
    isolation = VERIFIER["PrivateStackIsolation"](
        project="dragon-radar-task20-7-2",
        env_file=state_file,
        invoke=invoke,
    )

    isolation.suspend()
    isolation.resume()

    expected_prefix = (
        "docker",
        "compose",
        "--project-name",
        "dragon-radar-task20-7-2",
        "--project-directory",
        str(root),
        "--env-file",
        str(state_file),
        "-f",
        str(root / "compose.yaml"),
        "-f",
        str(root / ".temp/acceptance-stack/compose.override.yaml"),
    )
    assert invoked[0]["argv"] == expected_prefix + ("stop",)
    assert invoked[1]["argv"] == expected_prefix + (
        "up",
        "--detach",
        "--wait",
    )
    assert invoked[0]["timeout"] < invoked[1]["timeout"]
    assert all(call["cwd"] == root for call in invoked)
    assert all(isinstance(call["env"], dict) for call in invoked)


def test_acceptance_stack_uses_only_unified_compose_and_renamed_state():
    root = VERIFIER["ROOT"]
    assert VERIFIER["TASK20_STACK_ENV_FILE"] == (
        root / ".temp" / "acceptance-stack" / "compose.env"
    )
    assert VERIFIER["TASK20_COMPOSE_FILES"] == (
        "compose.yaml",
        ".temp/acceptance-stack/compose.override.yaml",
    )
    harness = root / "scripts" / "acceptance-stack.sh"
    assert harness.is_file()
    helper = (root / "scripts/acceptance_stack.py").read_text(encoding="utf-8")
    source = harness.read_text(encoding="utf-8") + helper
    assert "compose.private.yaml" not in source
    assert '.temp/acceptance-stack"' in source
    assert 'compose("build")' in source
    assert "public-api migrate" not in source
    commands = (
        ("up", "--detach", "--wait", "db"),
        ("run", "--rm", "--no-deps", "analysis-worker", "migrate"),
        ("up", "--detach", "owner-caddy"),
        ("run", "--rm", "owner-api", "owner-init"),
        ("up", "--detach", "--wait"),
        (
            "exec",
            "-T",
            "owner-caddy",
            "cat",
            "/data/caddy/pki/authorities/local/root.crt",
        ),
    )
    start = next(
        node
        for node in ast.walk(ast.parse(helper))
        if isinstance(node, ast.FunctionDef) and node.name == "start"
    )
    calls = sorted(
        (
            node
            for node in ast.walk(start)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "compose"
        ),
        key=lambda node: node.lineno,
    )
    assert (
        tuple(tuple(ast.literal_eval(arg) for arg in call.args) for call in calls)
        == commands
    )
    assert "compose up --detach --wait owner-caddy" not in source
    assert '"DRAGON_OWNER_PORT"' in source
    assert '"DRAGON_PUBLIC_PORT": "0"' in source
    assert "::add-mask::" in source
    assert "--skip-build" in source
    assert 'compose("down", "--volumes", "--remove-orphans")' in source
    assert not (root / "scripts" / "task20-private-tls.sh").exists()


def test_ci_preserves_acceptance_gates_with_three_renamed_harness_calls():
    workflow = (VERIFIER["ROOT"] / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    assert workflow.count("bash ./scripts/acceptance-stack.sh") == 3
    assert "task20-private-tls.sh" not in workflow
    assert "runs-on: ubuntu-24.04" in workflow
    assert "timeout-minutes: 90" in workflow
    assert "DRAGON_TASK20_PERF_ISOLATION" in workflow
    assert "npx playwright install --with-deps chromium" in workflow
    assert "scripts/verify_reset.py --mode full" in workflow
    job = workflow.split("\n  task20_acceptance:", 1)[1].split("\n  web_quality:", 1)[0]
    commands = [
        "uv sync --locked",
        "npx playwright install --with-deps chromium",
        "acceptance-stack.sh build",
        "acceptance-stack.sh setup --skip-build",
        "scripts/verify_reset.py --mode full",
        "acceptance-stack.sh teardown",
        "actions/upload-artifact@v4",
    ]
    positions = [job.index(command) for command in commands]
    assert positions == sorted(positions)
    assert job.count("if: always()") == 2
    assert 'node-version: "22.23.5"' in job
    assert "DRAGON_TOPIC_CURSOR_SECRET" in job
    assert "DRAGON_REALTIME_CURSOR_SECRET" in job
    assert ".temp/acceptance-stack/cleanup.json" in job
    assert ".temp/five-builds/" in job
    assert ".temp/acceptance/frontend_contract_c2/" in job
    assert ".temp/acceptance/frontend_contract_c3/" in job
    assert '"127.0.0.1:5432:5432"' in job


def test_stack_isolation_clears_compose_owned_environment(tmp_path, monkeypatch):
    invoked = []
    owned = {
        "DRAGON_DB_PASSWORD": "inherited",
        "DRAGON_OWNER_PORT": "8031",
        "DRAGON_PUBLIC_PORT": "8080",
        "DRAGON_PUBLIC_BIND": "0.0.0.0",
        "DRAGON_OWNER_SECRETS_DIR": "/shared",
        "DRAGON_AI_TOKEN": "live-token",
        "DRAGON_AI_PROVIDER": "live-provider",
        "COMPOSE_FILE": "compose.private.yaml",
        "COMPOSE_PROFILES": "inherited",
        "COMPOSE_ENV_FILES": "/shared/env",
    }
    for key, value in owned.items():
        monkeypatch.setenv(key, value)

    def invoke(argv, *, cwd, env, timeout):
        invoked.append(env)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    isolation = VERIFIER["PrivateStackIsolation"](
        project="dragon-radar-task20-7-2",
        env_file=tmp_path / "compose.env",
        invoke=invoke,
    )
    isolation.resume()

    assert not (owned.keys() & invoked[0].keys())


def test_private_stack_isolation_raises_when_compose_reports_failure(tmp_path):
    def invoke(argv, *, cwd, env, timeout):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="docker denied")

    isolation = VERIFIER["PrivateStackIsolation"](
        project="dragon-radar-task20-7-2",
        env_file=tmp_path / "compose.env",
        invoke=invoke,
    )

    with pytest.raises(RuntimeError, match="suspend"):
        isolation.suspend()


class ScriptedIsolation:
    def __init__(self, events):
        self.events = events

    def suspend(self):
        self.events.append("suspend")

    def resume(self):
        self.events.append("resume")


def test_performance_gate_suspends_before_command_and_resumes_after(tmp_path):
    execute = VERIFIER["_execute_gates"]
    specs = [
        spec
        for gate in REQUIRED_GATES
        if gate not in {"public_no_write", "async_over_five_seconds"}
        for spec in GATE_SPECS[gate]
    ]
    started = datetime(2026, 11, 2, tzinfo=UTC)
    results = [
        FakeRunResult(
            started_at=started + timedelta(seconds=index),
            ended_at=started + timedelta(seconds=index + 1),
            exit_status=0,
            stdout=b"1 passed\n",
        )
        for index in range(len(specs))
    ]
    events = []

    class EventRunner(RecordingRunner):
        def run(self, *, argv, cwd, environment, timeout_seconds):
            self.calls.append(
                {
                    "argv": argv,
                    "cwd": cwd,
                    "environment": environment,
                    "timeout_seconds": timeout_seconds,
                }
            )
            events.append(("command", argv))
            return next(self.results)

    runner = EventRunner(results)

    records = execute("full", tmp_path, runner, isolation=ScriptedIsolation(events))

    performance_index = next(
        index
        for index, event in enumerate(events)
        if isinstance(event, tuple)
        and event[0] == "command"
        and event[1][-1] == "tests/performance/test_reset_queries.py"
    )
    assert events.index("suspend") < performance_index < events.index("resume")
    # Full mode isolates two heavyweight windows from the resumed private
    # stack: the P95 measurement and the full backend coverage suite.
    assert events.count("suspend") == 2
    assert events.count("resume") == 2
    assert [call["argv"] for call in runner.calls] == [
        tuple(spec["command"]) for spec in specs
    ]
    assert len(records) == len(REQUIRED_GATES)


def test_performance_isolation_resumes_even_when_performance_command_raises(tmp_path):
    execute = VERIFIER["_execute_gates"]
    events = []

    class RaisingRunner:
        def __init__(self, results):
            self.results = iter(results)
            self.calls = []

        def run(self, *, argv, cwd, environment, timeout_seconds):
            self.calls.append(argv)
            if argv[-1] == "tests/performance/test_reset_queries.py":
                raise RuntimeError("runner exploded")
            return next(self.results)

    runner = RaisingRunner(
        [
            FakeRunResult(
                started_at=datetime(2026, 11, 2, tzinfo=UTC),
                ended_at=datetime(2026, 11, 2, 0, 0, 1, tzinfo=UTC),
                exit_status=0,
                stdout=b"1 passed\n",
            )
            for _ in range(4)
        ]
    )

    with pytest.raises(RuntimeError, match="runner exploded"):
        execute("focused", tmp_path, runner, isolation=ScriptedIsolation(events))

    assert events == ["suspend", "resume"]


def test_full_backend_gateway_command_runs_against_live_stack_before_suspend():
    gateway_spec, bulk_spec = GATE_SPECS["full_backend"]

    # The live TLS gateway checks (DRAGON_TEST_PRIVATE_CA gated) must hit the
    # running private edge, so this command runs with the stack up.
    assert tuple(gateway_spec["command"]) == (
        "uv",
        "run",
        "pytest",
        "-q",
        "-rs",
        "tests/test_private_https.py",
    )
    assert gateway_spec.get("suspend_private_stack") is False

    # The bulk suite is the contention-sensitive window: it suspends the
    # stack and must not re-run the live gateway checks it just executed.
    bulk_command = tuple(bulk_spec["command"])
    assert bulk_command[:5] == ("uv", "run", "pytest", "-q", "-rs")
    assert bulk_command.count("--deselect") == 2
    assert "tests/performance/test_reset_queries.py" in bulk_command
    assert "tests/test_private_https.py" in bulk_command
    assert bulk_spec.get("suspend_private_stack") is True
    assert bulk_spec["timeout_seconds"] == 2400

    (performance_spec,) = GATE_SPECS["performance"]
    assert performance_spec.get("suspend_private_stack") is True


def test_full_backend_gateway_command_runs_with_stack_up(tmp_path):
    execute = VERIFIER["_execute_gates"]
    specs = [
        spec
        for gate in REQUIRED_GATES
        if gate not in {"public_no_write", "async_over_five_seconds"}
        for spec in GATE_SPECS[gate]
    ]
    started = datetime(2026, 11, 3, tzinfo=UTC)
    results = [
        FakeRunResult(
            started_at=started + timedelta(seconds=index),
            ended_at=started + timedelta(seconds=index + 1),
            exit_status=0,
            stdout=b"1 passed\n",
        )
        for index in range(len(specs))
    ]
    events = []

    class EventRunner(RecordingRunner):
        def run(self, *, argv, cwd, environment, timeout_seconds):
            events.append(("command", argv))
            return next(self.results)

    execute("full", tmp_path, EventRunner(results), isolation=ScriptedIsolation(events))

    gateway_command = tuple(GATE_SPECS["full_backend"][0]["command"])
    gateway_index = next(
        index
        for index, event in enumerate(events)
        if isinstance(event, tuple)
        and event[0] == "command"
        and tuple(event[1]) == gateway_command
    )
    suspend_indices = [
        index for index, event in enumerate(events) if event == "suspend"
    ]
    # The live gateway command must complete during the stack-up window that
    # follows the performance resume, before the bulk suite suspends it again.
    assert gateway_index < suspend_indices[1]


def test_full_backend_gateway_failure_propagates_without_suspending_stack(tmp_path):
    execute = VERIFIER["_execute_gates"]
    gateway_command = tuple(GATE_SPECS["full_backend"][0]["command"])
    events = []

    class RaisingRunner:
        def __init__(self, results):
            self.results = iter(results)

        def run(self, *, argv, cwd, environment, timeout_seconds):
            if tuple(argv) == gateway_command:
                raise RuntimeError("gateway unreachable")
            return next(self.results)

    runner = RaisingRunner(
        [
            FakeRunResult(
                started_at=datetime(2026, 11, 3, tzinfo=UTC),
                ended_at=datetime(2026, 11, 3, 0, 0, 1, tzinfo=UTC),
                exit_status=0,
                stdout=b"1 passed\n",
            )
            for _ in range(40)
        ]
    )

    with pytest.raises(RuntimeError, match="gateway unreachable"):
        execute("full", tmp_path, runner, isolation=ScriptedIsolation(events))

    # Only the performance window isolated the stack; the full_backend bulk
    # suspend never starts when the live gateway command fails fail-closed.
    assert events == ["suspend", "resume"]


def test_full_backend_gate_suspends_private_stack_and_resumes_after(tmp_path):
    execute = VERIFIER["_execute_gates"]
    specs = [
        spec
        for gate in REQUIRED_GATES
        if gate not in {"public_no_write", "async_over_five_seconds"}
        for spec in GATE_SPECS[gate]
    ]
    started = datetime(2026, 11, 3, tzinfo=UTC)
    results = [
        FakeRunResult(
            started_at=started + timedelta(seconds=index),
            ended_at=started + timedelta(seconds=index + 1),
            exit_status=0,
            stdout=b"1 passed\n",
        )
        for index in range(len(specs))
    ]
    events = []

    class EventRunner(RecordingRunner):
        def run(self, *, argv, cwd, environment, timeout_seconds):
            events.append(("command", argv))
            return next(self.results)

    runner = EventRunner(results)

    execute("full", tmp_path, runner, isolation=ScriptedIsolation(events))

    full_backend_command = tuple(GATE_SPECS["full_backend"][1]["command"])
    full_backend_index = next(
        index
        for index, event in enumerate(events)
        if isinstance(event, tuple)
        and event[0] == "command"
        and tuple(event[1]) == full_backend_command
    )
    suspend_indices = [
        index for index, event in enumerate(events) if event == "suspend"
    ]
    resume_indices = [index for index, event in enumerate(events) if event == "resume"]
    assert len(suspend_indices) == 2
    assert len(resume_indices) == 2
    assert suspend_indices[1] < full_backend_index < resume_indices[1]


def test_full_backend_isolation_resumes_even_when_suite_command_raises(tmp_path):
    execute = VERIFIER["_execute_gates"]
    full_backend_command = tuple(GATE_SPECS["full_backend"][1]["command"])
    events = []

    class RaisingRunner:
        def __init__(self, results):
            self.results = iter(results)

        def run(self, *, argv, cwd, environment, timeout_seconds):
            if tuple(argv) == full_backend_command:
                raise RuntimeError("suite timed out externally")
            return next(self.results)

    runner = RaisingRunner(
        [
            FakeRunResult(
                started_at=datetime(2026, 11, 3, tzinfo=UTC),
                ended_at=datetime(2026, 11, 3, 0, 0, 1, tzinfo=UTC),
                exit_status=0,
                stdout=b"1 passed\n",
            )
            for _ in range(40)
        ]
    )

    with pytest.raises(RuntimeError, match="suite timed out externally"):
        execute("full", tmp_path, runner, isolation=ScriptedIsolation(events))

    assert events.count("suspend") == 2
    assert events.count("resume") == 2
    assert events[-1] == "resume"


def test_perf_isolation_marker_is_stripped_from_gate_command_environments(
    tmp_path, monkeypatch
):
    execute = VERIFIER["_execute_gates"]
    marker = VERIFIER["PERF_ISOLATION_ENV"]
    monkeypatch.setenv(marker, "1")
    monkeypatch.setenv("DRAGON_TASK20_COMPOSE_PROJECT", "dragon-radar-task20-1-1")
    focused_specs = [
        spec
        for gate in VERIFIER["FOCUSED_GATES"]
        if gate not in {"public_no_write", "async_over_five_seconds"}
        for spec in GATE_SPECS[gate]
    ]
    started = datetime(2026, 11, 2, tzinfo=UTC)
    runner = RecordingRunner(
        [
            FakeRunResult(
                started_at=started + timedelta(seconds=index),
                ended_at=started + timedelta(seconds=index + 1),
                exit_status=0,
                stdout=b"1 passed\n",
            )
            for index in range(len(focused_specs))
        ]
    )

    execute("focused", tmp_path, runner)

    assert runner.calls
    assert all(marker not in call["environment"] for call in runner.calls)


def test_full_execution_manifest_passes_only_in_execution_context(
    tmp_path, monkeypatch
):
    run_gates = VERIFIER["_run_gates"]
    validate_execution = VERIFIER["_validate_execution"]
    performance_path = tmp_path / "reset-performance.json"
    performance_path.write_text(json.dumps(performance_raw()), encoding="utf-8")
    monkeypatch.setitem(
        run_gates.__globals__,
        "PERFORMANCE_ARTIFACT",
        performance_path,
    )
    clean_repository = {
        "head": git_head(),
        "tracked_clean": True,
        "disallowed_changes": [],
    }
    monkeypatch.setitem(
        run_gates.__globals__,
        "_repository_state",
        lambda: deepcopy(clean_repository),
    )
    # Mock integration of the command graph only, not real C5 acceptance.
    monkeypatch.setitem(
        run_gates.__globals__,
        "_collect_contract_observations",
        lambda gate, *args, **kwargs: native_observation_fixture(
            tmp_path, gate, kwargs.get("commands")
        ),
    )
    command_count = sum(
        len(GATE_SPECS[gate])
        for gate in REQUIRED_GATES
        if gate not in {"public_no_write", "async_over_five_seconds"}
    )
    started = datetime(2026, 10, 8, tzinfo=UTC)
    runner = RecordingRunner(
        [
            FakeRunResult(
                started_at=started + timedelta(seconds=index),
                ended_at=started + timedelta(seconds=index + 1),
                exit_status=0,
                stdout=b"1 passed\n",
            )
            for index in range(command_count)
        ]
    )

    execution = run_gates("full", tmp_path, runner)
    report, exit_status = validate_execution(execution)

    assert exit_status == 0
    assert report["automated_acceptance"]["status"] == "pass"
    assert report["source"]["trust"] == "EXECUTED"
    assert all(item["status"] == "pass" for item in report["gates"].values())
