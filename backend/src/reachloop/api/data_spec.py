"""The data API's own OpenAPI document: the contract workspaces' systems are built against.

It holds only /v1/data, so it can be handed to an integrator (or loaded into Postman or a client
generator) without the console's routes. DOCS/reference/data-api.openapi.json is this document;
`reachloop data-api-spec` writes it, and a test fails when the file and the code disagree.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI

from reachloop.api.data_routes import router

DESCRIPTION = (
    "Read-only access to one workspace's data for its own systems (CRM, ERP, data warehouse). "
    "Authenticate with a data key (`Authorization: Bearer rld_...`) created by a workspace owner or admin "
    "in the console under Settings > Data sharing. Each key reads only what its scopes allow. "
    "Lists page with an opaque cursor; /v1/data/events says what changed since. "
    "Guide: DOCS/guides/data-api.md."
)


def data_api_openapi() -> dict[str, Any]:
    app = FastAPI(title="ReachLoop Data API", version="1.0.0", description=DESCRIPTION)
    app.include_router(router)
    spec = app.openapi()
    spec["servers"] = [
        {"url": "https://api.reachloop.example", "description": "Replace with your API's address"}
    ]
    spec.setdefault("components", {})["securitySchemes"] = {
        "DataKey": {
            "type": "http",
            "scheme": "bearer",
            "description": "A data key, rld_..., from Settings > Data sharing. Never use it in a browser.",
        }
    }
    spec["security"] = [{"DataKey": []}]
    # The authorization header is declared by the security scheme, not per operation.
    for path in spec["paths"].values():
        for operation in path.values():
            params = [p for p in operation.get("parameters", []) if p.get("name") != "authorization"]
            if params:
                operation["parameters"] = params
            else:
                operation.pop("parameters", None)
    return spec


def render() -> str:
    return json.dumps(data_api_openapi(), indent=2, sort_keys=False, ensure_ascii=False) + "\n"
