"""HTTP route handlers for view discovery and queries."""

from __future__ import annotations

from typing import Any

from litestar import Controller, post
from litestar.exceptions import NotFoundException
from litestar.status_codes import HTTP_200_OK
from superset_core.semantic_layers.errors import SemanticQueryRejectedError

from semantic_api import registry
from semantic_api.auth import require_bearer
from semantic_api.dimensions import dimension_selections
from semantic_api.discovery import browse
from semantic_api.schemas import (
    BrowseViewsRequest,
    CompatibilityRequest,
    ListViewsRequest,
    QueryPayload,
    QueryRequest,
    ValuesRequest,
    ViewRequest,
)
from semantic_api.serialization import (
    dimension_to_payload,
    metric_to_payload,
    result_to_payload,
)
from semantic_api.service import build_query, fetch_view, query_problem


def _view_summary_payload(view) -> dict[str, Any]:  # noqa: ANN001 - SemanticView
    payload = {
        "name": view.name,
        "uid": view.uid(),
        "features": sorted(f.value for f in view.features),
    }
    display_name = getattr(view, "display_name", None)
    if isinstance(display_name, str) and display_name:
        payload["display_name"] = display_name
    return payload


def _view_payload(view) -> dict[str, Any]:  # noqa: ANN001 - SemanticView
    return {
        **_view_summary_payload(view),
        "dimensions": _dimension_payloads(view.get_dimensions()),
        "metrics": [metric_to_payload(m) for m in view.get_metrics()],
    }


def _dimension_payloads(dimensions) -> list[dict[str, Any]]:
    return [
        dimension_to_payload(selection, selection_id=id_)
        for id_, selection in sorted(dimension_selections(dimensions).items())
    ]


def _execute_query(view, payload: QueryPayload, *, row_count: bool = False):
    try:
        query = build_query(view, payload)
        result = view.get_row_count(query) if row_count else view.get_table(query)
        return result_to_payload(result)
    except SemanticQueryRejectedError as exc:
        detail = {
            "TIME_RANGE_REQUIRED": "Period comparisons require lower and upper WHERE time bounds on time_dimension in query.filters.",
            "UNSUPPORTED_QUERY": "The provider does not support this calendar, alignment, metric, or query combination.",
            "INVALID_FILTER": "A filter is invalid or conflicts with the reporting axis.",
            "UNALIGNED_TIME_RANGE": "The reporting bounds must align with the supported time grain.",
        }.get(exc.code.value, "The provider rejected this semantic query.")
        raise query_problem(
            detail,
            exc.code.value,
            field="/query/filters"
            if exc.code.value == "TIME_RANGE_REQUIRED"
            else (
                "/query/period_over_period" if payload.period_over_period else "/query"
            ),
        ) from exc


class ViewsController(Controller):
    path = "/views"
    tags = ["views"]
    guards = [require_bearer]

    @post("/", status_code=HTTP_200_OK)
    async def browse_views(self, data: BrowseViewsRequest) -> dict[str, Any]:
        views = registry.layer().get_semantic_views(data.runtime_configuration)
        hierarchy, direct_views = browse(views, data.path)
        return {
            "hierarchy": hierarchy,
            "views": [_view_summary_payload(view) for view in direct_views],
        }

    @post("/list", status_code=HTTP_200_OK)
    async def list_views_legacy(self, data: ListViewsRequest) -> list[dict[str, Any]]:
        views = registry.layer().get_semantic_views(data.runtime_configuration)
        return [_view_summary_payload(view) for view in views]

    @post("/{view_name:str}", status_code=HTTP_200_OK)
    async def get_view(self, view_name: str, data: ViewRequest) -> dict[str, Any]:
        view = fetch_view(view_name, data.additional_configuration)
        return _view_payload(view)

    @post("/{view_name:str}/query", status_code=HTTP_200_OK)
    async def query(self, view_name: str, data: QueryRequest) -> dict[str, Any]:
        view = fetch_view(view_name, data.additional_configuration)
        return _execute_query(view, data.query)

    @post("/{view_name:str}/row-count", status_code=HTTP_200_OK)
    async def row_count(self, view_name: str, data: QueryRequest) -> dict[str, Any]:
        view = fetch_view(view_name, data.additional_configuration)
        return _execute_query(view, data.query, row_count=True)

    @post("/{view_name:str}/values", status_code=HTTP_200_OK)
    async def values(self, view_name: str, data: ValuesRequest) -> dict[str, Any]:
        view = fetch_view(view_name, data.additional_configuration)
        dimension = dimension_selections(view.get_dimensions()).get(data.dimension)
        if dimension is None:
            raise NotFoundException(detail=f"Unknown dimension {data.dimension!r}.")
        filters = build_query(view, QueryPayload(filters=data.filters)).filters
        return result_to_payload(view.get_values(dimension, filters))

    @post("/{view_name:str}/compatible-metrics", status_code=HTTP_200_OK)
    async def compatible_metrics(
        self,
        view_name: str,
        data: CompatibilityRequest,
    ) -> list[dict[str, Any]]:
        view = fetch_view(view_name, data.additional_configuration)
        selected_metrics, selected_dimensions = _resolve_selection(view, data)
        metrics = view.get_compatible_metrics(selected_metrics, selected_dimensions)
        return [metric_to_payload(m) for m in metrics]

    @post("/{view_name:str}/compatible-dimensions", status_code=HTTP_200_OK)
    async def compatible_dimensions(
        self,
        view_name: str,
        data: CompatibilityRequest,
    ) -> list[dict[str, Any]]:
        view = fetch_view(view_name, data.additional_configuration)
        selected_metrics, selected_dimensions = _resolve_selection(view, data)
        dimensions = view.get_compatible_dimensions(
            selected_metrics, selected_dimensions
        )
        return _dimension_payloads(dimensions)


def _resolve_selection(view, data: CompatibilityRequest):
    metrics_by_id = {m.id: m for m in view.get_metrics()}
    dimensions_by_id = dimension_selections(view.get_dimensions())
    return (
        {metrics_by_id[m] for m in data.selected_metrics if m in metrics_by_id},
        {
            dimensions_by_id[d]
            for d in data.selected_dimensions
            if d in dimensions_by_id
        },
    )
