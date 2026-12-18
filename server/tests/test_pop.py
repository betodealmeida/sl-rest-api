from __future__ import annotations

from copy import deepcopy

import pytest
from litestar.testing import TestClient
from semantic_api.app import create_app


@pytest.fixture
def client():
    with TestClient(create_app()) as client:
        yield client


def _query():
    return {
        "metrics": ["sales.total_revenue"],
        "filters": [
            {"column": "sales.sale_date", "operator": ">=", "value": "2024-02-01"},
            {"column": "sales.sale_date", "operator": "<", "value": "2024-03-01"},
        ],
        "period_over_period": {
            "time_dimension": "sales.sale_date",
            "comparisons": [
                {
                    "id": "mom",
                    "shift": {"count": -1, "unit": "month"},
                    "outputs": ["previous", "difference", "relative_change"],
                }
            ],
        },
    }


def test_discovery_exposes_pop_and_rest_grain_variants(client) -> None:
    view = client.post("/views/sales", json={}).json()
    assert "PERIOD_OVER_PERIOD" in view["features"]
    dimensions = {item["id"]: item for item in view["dimensions"]}
    assert dimensions["sales.sale_date"]["grain"] is None
    assert dimensions["sales.sale_date@P1M"]["name"] == "sale_date"
    assert dimensions["sales.sale_date@P1M"]["grain"]["representation"] == "P1M"


def test_totals_return_current_and_comparison_values(client) -> None:
    response = client.post("/views/sales/query", json={"query": _query()})
    assert response.status_code == 200
    payload = response.json()
    row = payload["results"]["rows"][0]
    assert row["total_revenue"] == 3441.5
    assert row["total_revenue__pop__mom__previous"] == 3031.25
    assert row["total_revenue__pop__mom__difference"] == 410.25
    assert row["total_revenue__pop__mom__relative_change"] == pytest.approx(
        410.25 / 3031.25
    )
    assert len(payload["requests"]) == 1
    assert "shifted_range" in payload["requests"][0]["definition"]


@pytest.mark.parametrize("alignment", ["shifted_range", "matched_dates"])
@pytest.mark.parametrize("shape", ["bounded", "timeseries", "ranked", "window"])
def test_pop_only_adds_columns_and_preserves_current_values_and_rows(
    client, alignment, shape
) -> None:
    query = _query()
    query["period_over_period"]["alignment"] = alignment
    if shape in ("timeseries", "window"):
        query["dimensions"] = ["sales.sale_date@P1M", "sales.region"]
        query["filters"][1]["value"] = "2024-05-01"
        query["order"] = [{"by": "sales.total_revenue", "direction": "DESC"}]
        if shape == "window":
            query.update(limit=2, offset=1)
    elif shape == "ranked":
        query["dimensions"] = ["sales.region"]
        query["group_limit"] = {
            "dimensions": ["sales.region"],
            "top": 2,
            "metric": "sales.total_revenue",
        }
    ordinary = deepcopy(query)
    ordinary.pop("period_over_period")
    plain = client.post("/views/sales/query", json={"query": ordinary})
    compared = client.post("/views/sales/query", json={"query": query})
    assert plain.status_code == compared.status_code == 200
    base = plain.json()["results"]
    enriched = compared.json()["results"]
    original_names = [field["name"] for field in base["schema"]]
    assert [
        {key: row[key] for key in original_names} for row in enriched["rows"]
    ] == base["rows"]
    assert [
        field for field in enriched["schema"] if field["name"] in original_names
    ] == base["schema"]
    assert (
        client.post("/views/sales/row-count", json={"query": query}).json()["results"]
        == client.post("/views/sales/row-count", json={"query": ordinary}).json()[
            "results"
        ]
    )


def test_timeseries_labels_and_pagination_and_row_count(client) -> None:
    query = _query()
    query["dimensions"] = ["sales.sale_date@P1M"]
    query["filters"][1]["value"] = "2024-05-01"
    query["order"] = [{"by": "sales.sale_date@P1M", "direction": "DESC"}]
    query["limit"], query["offset"] = 1, 1
    response = client.post("/views/sales/query", json={"query": query})
    assert response.status_code == 200
    assert response.json()["results"]["rows"][0]["sale_date"] == "2024-03-01"
    assert (
        response.json()["results"]["rows"][0]["total_revenue__pop__mom__previous"]
        == 3441.5
    )
    count = client.post("/views/sales/row-count", json={"query": query})
    assert count.json()["results"]["rows"] == [{"COUNT": 1}]
    query["offset"] = 100
    empty = client.post("/views/sales/query", json={"query": query}).json()["results"]
    assert empty["rows"] == []
    assert {item["name"]: item["type"] for item in empty["schema"]}[
        "total_revenue__pop__mom__previous"
    ] == "floating"


@pytest.mark.parametrize(
    "filters",
    [
        [],
        [{"column": "sales.sale_date", "operator": ">=", "value": "2024-02-01"}],
        [{"column": "sales.sale_date", "operator": "<", "value": "2024-03-01"}],
    ],
)
def test_pop_requires_bounded_query_time_filters(client, filters) -> None:
    query = _query()
    query["filters"] = filters
    response = client.post("/views/sales/query", json={"query": query})
    assert response.status_code == 400
    assert response.json()["code"] == "TIME_RANGE_REQUIRED"
    ordinary = deepcopy(query)
    ordinary.pop("period_over_period")
    assert (
        client.post("/views/sales/query", json={"query": ordinary}).status_code == 200
    )


def test_matched_dates_executes_and_rejects_nonadditive_metrics(client) -> None:
    query = _query()
    query["period_over_period"]["alignment"] = "matched_dates"
    assert client.post("/views/sales/query", json={"query": query}).status_code == 200
    query["metrics"] = ["sales.average_price"]
    response = client.post("/views/sales/query", json={"query": query})
    assert response.status_code == 400
    assert response.json()["code"] == "UNSUPPORTED_QUERY"


@pytest.mark.parametrize(
    "change",
    [
        {"time_dimension": "sales.sale_date@P1D"},
        {"calendar": "unknown"},
        {"timezone": "Unknown/Zone"},
    ],
)
def test_semantic_errors_are_problem_details(client, change) -> None:
    query = _query()
    query["period_over_period"].update(change)
    response = client.post("/views/sales/query", json={"query": query})
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["status"] == 400
    assert response.json()["invalid_params"][0]["name"].startswith(
        "/query/period_over_period"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"comparisons": []},
        {"alignment": "unknown"},
        {"range": None},
        {"extra_field": True},
        {"comparisons": [{"id": "mom", "shift": {"count": 0, "unit": "month"}}]},
        {"comparisons": [{"id": "mom", "shift": {"count": True, "unit": "month"}}]},
        {
            "comparisons": [
                {
                    "id": "mom",
                    "shift": {"count": -1, "unit": "month"},
                    "outputs": ["previous", "previous"],
                }
            ]
        },
    ],
)
def test_structural_errors_are_422_problem_details(client, change) -> None:
    query = _query()
    query["period_over_period"].update(change)
    response = client.post("/views/sales/query", json={"query": query})
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["invalid_params"]


def test_duplicate_comparison_ids_are_rejected(client) -> None:
    query = _query()
    query["period_over_period"]["comparisons"] *= 2
    assert client.post("/views/sales/query", json={"query": query}).status_code == 400


def test_omitted_and_null_pop_preserve_ordinary_queries_and_grain_values(
    client,
) -> None:
    query = {"metrics": ["sales.total_revenue"], "dimensions": ["sales.sale_date@P1M"]}
    ordinary = client.post("/views/sales/query", json={"query": query})
    explicit_null = deepcopy(query)
    explicit_null["period_over_period"] = None
    assert ordinary.status_code == 200
    assert (
        ordinary.json()
        == client.post("/views/sales/query", json={"query": explicit_null}).json()
    )
    values = client.post(
        "/views/sales/values", json={"dimension": "sales.sale_date@P1M"}
    )
    assert {row["sale_date"] for row in values.json()["results"]["rows"]} == {
        "2024-01-01",
        "2024-02-01",
        "2024-03-01",
        "2024-04-01",
    }
