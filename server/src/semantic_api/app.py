"""Litestar application factory."""

from __future__ import annotations

import json
import os
from typing import Any

from litestar import Litestar, Request, Response
from litestar.exceptions import ValidationException
from litestar.openapi import OpenAPIConfig
from litestar.plugins.problem_details import ProblemDetailsPlugin

from semantic_api import registry
from semantic_api.auth import AuthController
from semantic_api.controllers import ViewsController


def _validation_problem(request: Request, exc: ValidationException) -> Response:
    errors = exc.extra if isinstance(exc.extra, list) else []
    is_pop = any(
        str(item.get("key", "")).startswith("query.period_over_period")
        for item in errors
    )
    status = 422 if is_pop else 400
    return Response(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": "https://semantic-layer.example/problems/invalid-query",
            "title": "Invalid request payload",
            "status": status,
            "detail": exc.detail,
            "code": "INVALID_QUERY",
            "invalid_params": [
                {
                    "name": "/" + str(item.get("key", "")).replace(".", "/"),
                    "reason": str(item.get("message", "Invalid value")),
                }
                for item in errors
            ],
        },
    )


def _read_configuration() -> dict[str, Any]:
    raw = os.environ.get("SEMANTIC_LAYER_CONFIGURATION")
    return json.loads(raw) if raw else {}


def create_app() -> Litestar:
    registry.configure(_read_configuration())

    return Litestar(
        route_handlers=[AuthController, ViewsController],
        openapi_config=OpenAPIConfig(
            title="Semantic Layer API",
            version="0.1.0",
            description="REST interface for a Superset semantic layer.",
        ),
        plugins=[ProblemDetailsPlugin()],
        exception_handlers={ValidationException: _validation_problem},
        logging_config=None,
    )


app = create_app()
