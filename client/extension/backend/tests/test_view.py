# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from betodealmeida.semantic_layer_api.client import APIClientError
from betodealmeida.semantic_layer_api.view import APISemanticView, _semantic_result
from superset_core.semantic_layers.errors import SemanticQueryRejectedError
from superset_core.semantic_layers.types import (
    DimensionSelection,
    Filter,
    GrainDefault,
    Grains,
    GroupLimit,
    Operator,
    OrderDirection,
    OrFilter,
    PredicateType,
    SemanticQuery,
)


class FakeClient:
    def __init__(self) -> None:
        self.query_payload: dict[str, Any] | None = None
        self.allowed_ids: set[str] | None = None
        self.compatibility_payload: tuple[list[str], list[str]] | None = None
        self.values_payload: tuple[str, list[dict[str, Any]]] | None = None
        self.metadata: dict[str, Any] | None = None

    def get_view(self, name: str) -> dict[str, Any]:
        if self.metadata is not None:
            return self.metadata
        return {
            "name": name,
            "uid": f"api.{name}",
            "features": ["GROUP_LIMIT"],
            "dimensions": [
                {
                    "id": "sales.day",
                    "name": "day",
                    "type": "date",
                    "definition": "day",
                    "description": "Sales day",
                    "grain": {"name": "Day", "representation": "P1D"},
                    "metadata": {"display_name": "Sales day"},
                }
            ],
            "metrics": [
                {
                    "id": "sales.revenue",
                    "name": "revenue",
                    "type": "floating",
                    "definition": "SUM(revenue)",
                    "description": "Revenue",
                    "aggregation": "SUM",
                    "metadata": {
                        "display_name": "Revenue",
                        "extensions": {"superset": {"d3format": "$,.2f"}},
                    },
                }
            ],
        }

    def compatible(
        self, name: str, kind: str, metrics: list[str], dimensions: list[str]
    ) -> list[dict[str, Any]]:
        self.compatibility_payload = (metrics, dimensions)
        return [
            item
            for item in self.get_view(name)[kind]
            if self.allowed_ids is None or item["id"] in self.allowed_ids
        ]

    def row_count(self, name: str, query: dict[str, Any]) -> dict[str, Any]:
        self.query_payload = query
        return {
            "results": {
                "schema": [{"name": "rowcount", "type": "int64"}],
                "rows": [{"rowcount": 1}],
            }
        }

    def values(
        self, name: str, dimension: str, filters: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.values_payload = (dimension, filters)
        return {
            "results": {
                "schema": [{"name": "day", "type": "date"}],
                "rows": [{"day": "2026-09-28"}],
            }
        }

    def query(self, name: str, query: dict[str, Any]) -> dict[str, Any]:
        self.query_payload = query
        return {
            "requests": [{"type": "api", "definition": "request-id"}],
            "results": {
                "schema": [
                    {"name": "day", "type": "date"},
                    {"name": "revenue", "type": "floating"},
                ],
                "rows": [{"day": "2026-09-28", "revenue": 42.5}],
            },
        }


def test_metadata_and_query_results_are_adapted() -> None:
    client = FakeClient()
    view = APISemanticView("sales", client)  # type: ignore[arg-type]
    dimension = next(iter(view.get_dimensions()))
    metric = next(iter(view.get_metrics()))

    assert view.uid() == "api.sales"
    assert dimension.verbose_name == "Sales day"
    assert dimension.grains == frozenset({Grains.get("P1D")})
    assert not dimension.allows_default_grain
    assert dimension.omitted_grain == Grains.get("P1D")
    assert dimension.ungrained_filter == Grains.get("P1D")
    assert metric.verbose_name == "Revenue"
    assert metric.d3format == "$,.2f"

    result = view.get_table(
        SemanticQuery(
            metrics=[metric],
            dimensions=[DimensionSelection(dimension, Grains.get("P1D"))],
            limit=10,
        )
    )

    assert client.query_payload == {
        "metrics": ["sales.revenue"],
        "dimensions": ["sales.day"],
        "filters": [],
        "order": [],
        "limit": 10,
        "offset": None,
    }
    assert result.requests[0].definition == "request-id"
    assert result.results.to_pylist() == [{"day": date(2026, 9, 28), "revenue": 42.5}]


def test_query_results_accept_canonical_arrow_type_names() -> None:
    result = _semantic_result(
        {
            "results": {
                "schema": [
                    {"name": "count", "type": "int64"},
                    {"name": "label", "type": "large_utf8"},
                ],
                "rows": [{"count": 42, "label": 7}],
            }
        }
    )

    assert result.results.schema.field("count").type == "int64"
    assert result.results.to_pylist() == [{"count": 42, "label": "7"}]


def variant_client() -> FakeClient:
    """Expose native and bucketed variants with unrelated opaque IDs."""
    client = FakeClient()
    client.metadata = client.get_view("sales")
    base = client.metadata["dimensions"][0]
    client.metadata["dimensions"] = [
        {**base, "id": "opaque-native", "grain": None},
        {**base, "id": "opaque-day"},
        {**base, "id": "opaque-month", "grain": {"representation": "P1M"}},
    ]
    return client


def test_variants_form_one_catalog_member_and_compatibility_preserves_identity() -> (
    None
):
    client = variant_client()
    view = APISemanticView("sales", client)  # type: ignore[arg-type]
    dimensions = view.get_dimensions()
    assert len(dimensions) == 1
    dimension = next(iter(dimensions))
    assert dimension.grains == frozenset({Grains.get("P1D"), Grains.get("P1M")})
    assert dimension.allows_default_grain
    assert dimension.omitted_grain is GrainDefault.NATIVE
    assert dimension.ungrained_filter is GrainDefault.NATIVE

    client.allowed_ids = {"opaque-month"}
    narrowed = next(
        iter(view.get_compatible_dimensions(set(), {DimensionSelection(dimension)}))
    )
    assert client.compatibility_payload == ([], ["opaque-native"])
    assert narrowed.id == dimension.id
    assert narrowed.name == dimension.name
    assert narrowed.grains == frozenset({Grains.get("P1M")})
    assert not narrowed.allows_default_grain
    assert narrowed.omitted_grain == Grains.get("P1M")
    assert narrowed.ungrained_filter == Grains.get("P1M")

    client.allowed_ids = {"opaque-month", "opaque-day"}
    narrowed = next(iter(view.get_compatible_dimensions(set(), set())))
    assert narrowed.omitted_grain is GrainDefault.REJECT
    assert narrowed.ungrained_filter is GrainDefault.REJECT
    assert view.get_dimensions() == dimensions


@pytest.mark.parametrize(
    "grain, remote_id",
    [(None, "opaque-native"), ("P1D", "opaque-day"), ("P1M", "opaque-month")],
)
def test_all_query_operands_and_values_use_exact_wire_ids(
    grain: str | None, remote_id: str
) -> None:
    client = variant_client()
    view = APISemanticView("sales", client)  # type: ignore[arg-type]
    dimension = next(iter(view.get_dimensions()))
    metric = next(iter(view.get_metrics()))
    selected = DimensionSelection(dimension, Grains.get(grain) if grain else None)
    predicate = Filter(PredicateType.WHERE, selected, Operator.EQUALS, date(2026, 9, 1))
    expected_filter = {
        "type": "WHERE",
        "column": remote_id,
        "operator": "=",
        "value": date(2026, 9, 1),
    }
    query = SemanticQuery(
        metrics=[metric],
        dimensions=[selected],
        filters={predicate},
        order=[(selected, OrderDirection.ASC), (metric, OrderDirection.DESC)],
        limit=10,
        offset=2,
        group_limit=GroupLimit([selected], 5, metric, filters={predicate}),
    )
    view.get_table(query)
    assert client.query_payload == {
        "metrics": [metric.id],
        "dimensions": [remote_id],
        "filters": [expected_filter],
        "order": [
            {"by": remote_id, "direction": "ASC"},
            {"by": metric.id, "direction": "DESC"},
        ],
        "limit": 10,
        "offset": 2,
        "group_limit": {
            "dimensions": [remote_id],
            "top": 5,
            "metric": metric.id,
            "direction": "DESC",
            "group_others": False,
            "filters": [expected_filter],
        },
    }
    table_payload = client.query_payload
    assert view.get_row_count(query).results.to_pylist() == [{"rowcount": 1}]
    assert client.query_payload == table_payload
    assert view.get_values(selected, {predicate}).results.to_pylist() == [
        {"day": date(2026, 9, 28)}
    ]
    assert client.values_payload == (remote_id, [expected_filter])
    assert view.get_compatible_metrics({metric}, {selected}) == {metric}
    assert client.compatibility_payload == ([metric.id], [remote_id])


def test_contextual_support_and_catalog_identity_are_authoritative() -> None:
    client = variant_client()
    view = APISemanticView("sales", client)  # type: ignore[arg-type]
    dimension = next(iter(view.get_dimensions()))
    metric = next(iter(view.get_metrics()))
    selected = DimensionSelection(dimension, Grains.get("P1D"))
    client.allowed_ids = {"opaque-month"}
    with pytest.raises(SemanticQueryRejectedError):
        view.get_table(SemanticQuery([metric], [selected]))
    assert client.query_payload is None
    # Range leaves retain catalog support and compare the raw member value.
    predicate = Filter(
        PredicateType.WHERE, selected, Operator.GREATER_THAN, date(2026, 9, 15)
    )
    view.get_table(SemanticQuery([metric], [], filters={predicate}))
    assert client.query_payload is not None
    assert client.query_payload["filters"][0]["column"] == "opaque-day"
    with pytest.raises(SemanticQueryRejectedError):
        view.get_values(DimensionSelection(replace(dimension, id="forged")))
    with pytest.raises(SemanticQueryRejectedError):
        view.get_values(
            DimensionSelection(
                replace(dimension, grains=frozenset({Grains.get("P1Y")})),
                Grains.get("P1Y"),
            )
        )


def test_unsupported_boolean_groups_are_refused_before_querying() -> None:
    client = variant_client()
    view = APISemanticView("sales", client)  # type: ignore[arg-type]
    dimension = DimensionSelection(next(iter(view.get_dimensions())))
    group = OrFilter(
        frozenset(
            {
                Filter(
                    PredicateType.WHERE, dimension, Operator.EQUALS, date(2026, 9, 1)
                ),
                Filter(PredicateType.WHERE, dimension, Operator.IS_NULL, None),
            }
        )
    )
    with pytest.raises(SemanticQueryRejectedError) as error:
        view.get_table(SemanticQuery([], [dimension], filters={group}))
    assert error.value.code.value == "UNSUPPORTED_QUERY"
    assert client.query_payload is None


def test_failed_metadata_parse_can_be_retried() -> None:
    client = variant_client()
    assert client.metadata is not None
    client.metadata["dimensions"].append(dict(client.metadata["dimensions"][0]))
    view = APISemanticView("sales", client)  # type: ignore[arg-type]
    with pytest.raises(APIClientError, match="ambiguous dimension"):
        view.get_dimensions()
    client.metadata["dimensions"].pop()
    assert len(view.get_dimensions()) == 1
    assert len(view.get_metrics()) == 1
