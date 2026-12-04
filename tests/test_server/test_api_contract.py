"""Stable HTTP-contract snapshot for the fully wired API router set."""

from __future__ import annotations

import hashlib
import json

from soulbot.server.api_server import create_app

# 2026-09-06 (04 series doc 09 §2): +2 paths / +2 operations for the read-only Execute Engine
# B-mode view (…/engine/runs, …/engine/runs/{cache_name}/view).
# Installed a148 already has 57 paths/60 operations. a149 changes no HTTP route.
# Independently compared installed/candidate normalized contracts: evidence/157_alpha149/api-snapshot-comparison.json.
# SoulRun 08: exactly two optional source/trace selectors on the existing view
# and report GETs. All other operations and response contracts are unchanged;
# see 05SoulRun/codex/evidence/08_source_binding/http-contract-diff.json.
# docs/05SoulRun 80 C1: +1 path / +1 operation, the read-only GET /agents/load-errors (the agents left out at startup and
# why); every other path is unchanged (compared before and after: only that path added).
# SoulBot161: the existing Session-list GET gains optional bounded limit/cursor
# selectors. Exact normalized diff preserves all prior operations and responses.
EXPECTED_PATHS = 58
EXPECTED_OPERATIONS = 61
EXPECTED_CONTRACT_SHA256 = (
    "eec372d60c7c13297e2d1d13d67f3e649f15956b7c684cdd1fe5dca3bae21fd1"
)


def _normalized_http_contract() -> dict:
    app = create_app(
        agents={},
        dev_ui=False,
        schedule_service=object(),
        message_service=object(),
        heartbeat_store=object(),
        bus=object(),
    )
    contract: dict[str, dict] = {}
    for path, path_item in app.openapi()["paths"].items():
        operations = {}
        for method, operation in path_item.items():
            if method.lower() not in {"get", "post", "put", "delete", "patch"}:
                continue
            operations[method] = {
                "operationId": operation.get("operationId"),
                "parameters": operation.get("parameters", []),
                "responses": operation.get("responses", {}),
                "requestBody": operation.get("requestBody"),
            }
        contract[path] = operations
    return contract


def test_fully_wired_openapi_contract_snapshot():
    contract = _normalized_http_contract()
    payload = json.dumps(
        contract,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()

    assert len(contract) == EXPECTED_PATHS
    assert sum(len(operations) for operations in contract.values()) == (
        EXPECTED_OPERATIONS
    )
    assert hashlib.sha256(payload).hexdigest() == EXPECTED_CONTRACT_SHA256

    operation = contract['/apps/{app_name}/users/{user_id}/sessions']['get']
    selectors = {parameter['name']: parameter for parameter in operation['parameters']
                 if parameter['in'] == 'query'}
    assert set(selectors) == {'limit', 'cursor'}
    assert all(parameter['required'] is False for parameter in selectors.values())
    assert {'type': 'integer', 'minimum': 1, 'maximum': 500} in selectors['limit']['schema']['anyOf']
    assert {'type': 'string', 'maxLength': 4096} in selectors['cursor']['schema']['anyOf']


def test_history_selectors_are_optional_and_read_only():
    found = []
    for path, methods in _normalized_http_contract().items():
        for method, operation in methods.items():
            selectors = [p for p in operation['parameters'] if p['in'] == 'query' and p['name'] in {'source_id', 'trace_id'}]
            if not selectors:
                continue
            assert method == 'get'
            assert path.endswith(('/engine/runs/{cache_name}/view', '/engine/runs/{cache_name}/reports/{digest}'))
            assert {p['name'] for p in selectors} == {'source_id', 'trace_id'}
            assert all(p['in'] == 'query' and p['required'] is False for p in selectors)
            found.append(path)
    assert len(found) == 2
