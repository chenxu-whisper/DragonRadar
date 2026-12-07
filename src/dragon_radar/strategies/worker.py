"""Bounded subprocess evaluation and lease-fenced, transactional publication."""

import json
import multiprocessing
from decimal import Decimal, localcontext
from functools import cmp_to_key

from dragon_radar.analytics.metrics import _decimal_context
from dragon_radar.storage.repository import Conflict, Forbidden, NotFound
from dragon_radar.strategies import STRATEGY_RULE_VERSION
from dragon_radar.strategies.catalog import get_strategy
from dragon_radar.strategies.conditions import ConditionSet, evaluate_conditions
from dragon_radar.strategies.engine import evaluate_pool, factor_snapshot
from dragon_radar.strategies.inputs import assemble_inputs
from dragon_radar.strategies.repository import COMPUTE_VERSION, bounded, stored_time


def evaluate_run(run, bundles):
    if run["kind"] == "builtin":
        results = [
            r.model_dump(mode="json")
            for r in evaluate_pool(
                run["strategy_id"], bundles, run["config"]["parameters"]
            )
        ]
    else:
        rules = ConditionSet.model_validate_json(
            json.dumps(run["config"]["conditions"])
        )
        results = []
        for bundle in bundles:
            snapshot = factor_snapshot(bundle)
            factors = {o.factor: o.value for o in snapshot.observations}
            result = evaluate_conditions(rules, factors)
            used = tuple(dict.fromkeys(c.factor for c in rules.conditions))
            missing = len(result.missing_inputs)
            results.append(
                {
                    "identity": bundle.identity.model_dump(mode="json"),
                    "strategy_id": run["strategy_id"],
                    "security_id": bundle.security_id,
                    "status": result.status,
                    "score": None,
                    "coverage": {
                        "expected": len(used),
                        "valid": len(used) - missing,
                        "missing": missing,
                    },
                    "missing_inputs": list(result.missing_inputs),
                    "reasons": [],
                    "evidence": [
                        {
                            "name": name,
                            "value": str(factors[name]),
                            "unit": next(
                                c.unit for c in rules.conditions if c.factor == name
                            ),
                        }
                        for name in used
                        if factors[name] is not None
                    ],
                    "factor_snapshot": snapshot.model_dump(mode="json"),
                }
            )
    by_security = {b.security_id: b for b in bundles}
    for result in results:
        bundle = by_security[result["security_id"]]
        prepared = assemble_inputs(bundle)
        security = prepared.security
        bar = (
            prepared.candles[-1]
            if prepared.candles and "candles" not in dict(prepared.problems)
            else None
        )
        result["code"] = security.code if security else None
        result["name"] = security.name if security else None
        result["factor_snapshot"] = factor_snapshot(bundle).model_dump(mode="json")
        result.update(close=None, change_pct=None, amount=None, turnover=None)
        if bar:
            with localcontext(_decimal_context()):
                result.update(
                    close=str(bar.close),
                    change_pct=str((bar.close / bar.previous_close - 1) * 100)
                    if bar.previous_close is not None
                    else None,
                    amount=str(bar.amount) if bar.amount is not None else None,
                    turnover=str(bar.turnover) if bar.turnover is not None else None,
                )
    return sort_results(run["strategy_id"], results, builtin=run["kind"] == "builtin")


def sort_results(strategy_id, results, *, builtin):
    fields = get_strategy(strategy_id).sort_fields if builtin else ()

    def compare(a, b):
        for field in fields:
            if field.field == "security_id":
                continue

            def value(row, field=field):
                if field.field == "score":
                    return Decimal(row["score"]) if row["score"] is not None else None
                evidence = next(
                    (e for e in row["evidence"] if e["name"] == field.field), None
                )
                if evidence is None:
                    return None
                return (
                    evidence["value"]
                    if evidence["unit"] in ("text", "timestamp")
                    else Decimal(evidence["value"])
                )

            left, right = value(a), value(b)
            if left is None or right is None:
                order = (left is None) - (right is None)
            else:
                order = (left > right) - (left < right)
                if field.direction == "desc":
                    order = -order
            if order:
                return order
        return (a["security_id"] > b["security_id"]) - (
            a["security_id"] < b["security_id"]
        )

    return sorted(results, key=cmp_to_key(compare))


def _compute_child(sender, run, bundles):
    try:
        sender.send(("ok", evaluate_run(run, bundles)))
    except Exception:
        # Never transfer arbitrary exception text, input payloads or credentials.
        sender.send(("error", None))
    finally:
        sender.close()


class StrategyWorker:
    def __init__(self, repository, *, worker_id, lease_seconds=60):
        self.repository = repository
        self.worker_id = worker_id
        self.lease_seconds = bounded(lease_seconds, 1, 300, "lease_seconds")

    def run_once(self):
        repo = self.repository
        claim = repo.claim(worker_id=self.worker_id, lease_seconds=self.lease_seconds)
        if claim is None:
            return None
        run_id, token = claim["run_id"], claim["lease_token"]
        try:
            run, bundles = repo.load_claim(run_id, token)
            if run["identity"]["strategy_rule_version"] != STRATEGY_RULE_VERSION or (
                run["identity"]["compute_version"] != COMPUTE_VERSION
            ):
                return self._failed(run_id, token, "rule_version_unavailable")
            remaining = min(
                (stored_time(run["lease_until"]) - repo.now()).total_seconds(),
                (stored_time(run["deadline_at"]) - repo.now()).total_seconds(),
            )
            result = self._compute(run, bundles, max(0, remaining - 0.2))
            if result is None:
                return self._failed(run_id, token, "execution_timeout")
            if repo.complete(run_id, token, result):
                return {"run_id": run_id, "state": "succeeded"}
        except Forbidden:
            return self._failed(run_id, token, "source_forbidden")
        except NotFound:
            return self._failed(run_id, token, "input_unavailable")
        except Conflict:
            return {"run_id": run_id, "state": "lease_lost"}
        except Exception:
            return self._failed(run_id, token, "evaluation_failed")

    @staticmethod
    def _compute(run, bundles, timeout):
        if timeout <= 0:
            return None
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(
            target=_compute_child, args=(sender, run, bundles), daemon=True
        )
        try:
            process.start()
            sender.close()
            if not receiver.poll(timeout):
                return None
            status, results = receiver.recv()
            if status != "ok":
                raise ValueError("strategy evaluation failed")
            return results
        finally:
            receiver.close()
            sender.close()
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
                process.close()

    def _failed(self, run_id, token, reason):
        changed = self.repository.fail(run_id, token, reason)
        return {
            "run_id": run_id,
            "state": "failed" if changed else "lease_lost",
            "failure_reason": reason,
        }
