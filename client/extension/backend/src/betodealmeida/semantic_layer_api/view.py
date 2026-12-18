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

"""Semantic-view adapter for the Semantic Layer REST API."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import pyarrow as pa
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
)
from superset_core.semantic_layers.types import (
    AggregationType,
    Dimension,
    DimensionSelection,
    Filter,
    FilterExpression,
    Grain,
    GrainDefault,
    Grains,
    Metric,
    Operator,
    SemanticQuery,
    SemanticRequest,
    SemanticResult,
    catalog_selection,
)
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature

from .client import APIClient, APIClientError

_TYPE_MAP: dict[str, pa.DataType] = {
    "bool": pa.bool_(),
    "boolean": pa.bool_(),
    "int": pa.int64(),
    "int8": pa.int8(),
    "int16": pa.int16(),
    "int32": pa.int32(),
    "int64": pa.int64(),
    "integer": pa.int64(),
    "uint8": pa.uint8(),
    "uint16": pa.uint16(),
    "uint32": pa.uint32(),
    "uint64": pa.uint64(),
    "halffloat": pa.float16(),
    "floating": pa.float64(),
    "float": pa.float64(),
    "float16": pa.float16(),
    "float32": pa.float32(),
    "float64": pa.float64(),
    "double": pa.float64(),
    "utf8": pa.string(),
    "string": pa.string(),
    "large_string": pa.large_string(),
    "large_utf8": pa.large_string(),
    "binary": pa.binary(),
    "large_binary": pa.large_binary(),
    "date": pa.date32(),
    "date32": pa.date32(),
    "date64": pa.date64(),
    "time": pa.time64("us"),
    "time32": pa.time32("s"),
    "time64": pa.time64("us"),
    "timestamp": pa.timestamp("us"),
    "decimal": pa.decimal128(38, 9),
    "duration": pa.duration("us"),
    "null": pa.null(),
}


class APISemanticView(SemanticView):
    """A semantic view whose operations are forwarded to an API service."""

    def __init__(
        self,
        name: str,
        client: APIClient,
        summary: Mapping[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.display_name = (
            str(summary["display_name"])
            if summary and summary.get("display_name")
            else name
        )
        self._client = client
        self._payload: dict[str, Any] | None = None
        self._uid = str(summary.get("uid", name)) if summary else name
        self.features = (
            _features(summary.get("features", [])) if summary else frozenset()
        )
        self._dimensions: set[Dimension] | None = None
        self._metrics: set[Metric] | None = None
        self._selection_ids: dict[tuple[str, Grain | None], str] = {}

    def uid(self) -> str:
        return self._uid

    def get_dimensions(self) -> set[Dimension]:
        self._load_metadata()
        return set(self._dimensions or set())

    def get_metrics(self) -> set[Metric]:
        self._load_metadata()
        return set(self._metrics or set())

    def get_values(
        self,
        dimension: DimensionSelection,
        filters: set[Filter] | None = None,
    ) -> SemanticResult:
        payload = self._client.values(
            self.name,
            self._member_id(dimension),
            [self._filter_payload(item) for item in filters or set()],
        )
        return _semantic_result(payload)

    def get_table(self, query: SemanticQuery) -> SemanticResult:
        return _semantic_result(
            self._client.query(self.name, self._query_payload(query))
        )

    def get_row_count(self, query: SemanticQuery) -> SemanticResult:
        return _semantic_result(
            self._client.row_count(self.name, self._query_payload(query))
        )

    def get_compatible_metrics(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Metric]:
        metrics = {metric.id: metric for metric in self.get_metrics()}
        payloads = self._client.compatible(
            self.name,
            "metrics",
            [self._member_id(metric) for metric in selected_metrics],
            [self._member_id(dimension) for dimension in selected_dimensions],
        )
        return {metrics[item["id"]] for item in payloads if item.get("id") in metrics}

    def get_compatible_dimensions(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Dimension]:
        dimensions = self.get_dimensions()
        payloads = self._client.compatible(
            self.name,
            "dimensions",
            [self._member_id(metric) for metric in selected_metrics],
            [self._member_id(dimension) for dimension in selected_dimensions],
        )
        allowed_ids = {str(item["id"]) for item in payloads if "id" in item}
        narrowed = set()
        for dimension in dimensions:
            variants = {
                grain
                for (name, grain), remote_id in self._selection_ids.items()
                if name == dimension.name and remote_id in allowed_ids
            }
            if variants:
                narrowed.add(_with_support(dimension, variants))
        return narrowed

    def _member_id(
        self,
        member: object,
        dimensions: set[Dimension] | None = None,
    ) -> str:
        """Resolve only provider-owned members to opaque REST selection IDs."""
        if isinstance(member, DimensionSelection):
            selected = catalog_selection(
                member, self.get_dimensions() if dimensions is None else dimensions
            )
            return self._selection_ids[(selected.name, selected.grain)]
        if isinstance(member, Metric):
            for metric in self.get_metrics():
                if (metric.name, metric.id) == (member.name, member.id):
                    return metric.id
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)

    def _filter_payload(
        self, filter_: FilterExpression, dimensions: set[Dimension] | None = None
    ) -> dict[str, Any]:
        """Translate supported predicates without changing their boolean meaning."""
        if not isinstance(filter_, Filter) or filter_.operator is Operator.ADHOC:
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.UNSUPPORTED_QUERY)
        if filter_.operator in {
            Operator.GREATER_THAN,
            Operator.GREATER_THAN_OR_EQUAL,
            Operator.LESS_THAN,
            Operator.LESS_THAN_OR_EQUAL,
        }:
            dimensions = None
        return {
            "type": filter_.type.value,
            "column": self._member_id(filter_.column, dimensions)
            if filter_.column
            else None,
            "operator": filter_.operator.value,
            "value": filter_.value,
        }

    def _query_payload(self, query: SemanticQuery) -> dict[str, Any]:
        """Bind query operands to contextual support and serialize REST IDs."""
        self.validate_selection_version(query.selection_identity_version)
        dimensions = self.get_compatible_dimensions(
            set(query.metrics), set(query.dimensions)
        )
        payload: dict[str, Any] = {
            "metrics": [self._member_id(metric) for metric in query.metrics],
            "dimensions": [
                self._member_id(item, dimensions) for item in query.dimensions
            ],
            "filters": [
                self._filter_payload(item, dimensions)
                for item in query.filters or set()
            ],
            "order": [
                {
                    "by": self._member_id(element, dimensions),
                    "direction": direction.value,
                }
                for element, direction in query.order or []
            ],
            "limit": query.limit,
            "offset": query.offset,
        }
        if query.group_limit is not None:
            group = query.group_limit
            payload["group_limit"] = {
                "dimensions": [
                    self._member_id(item, dimensions) for item in group.dimensions
                ],
                "top": group.top,
                "metric": self._member_id(group.metric) if group.metric else None,
                "direction": group.direction.value,
                "group_others": group.group_others,
                "filters": [
                    self._filter_payload(item, dimensions)
                    for item in group.filters or set()
                ],
            }
        return payload

    def _load_metadata(self) -> None:
        if self._payload is not None:
            return
        payload = self._client.get_view(self.name)
        dimensions, selection_ids = _dimensions(payload.get("dimensions", []))
        metrics = {
            _metric(item)
            for item in payload.get("metrics", [])
            if isinstance(item, Mapping)
        }
        if len({metric.name for metric in metrics}) != len(metrics) or (
            {metric.name for metric in metrics}
            & {dimension.name for dimension in dimensions}
        ):
            raise APIClientError("The API returned ambiguous member names.")
        self._uid = str(payload.get("uid", self._uid))
        if payload.get("display_name"):
            self.display_name = str(payload["display_name"])
        self.features = _features(payload.get("features", []))
        self._dimensions = dimensions
        self._selection_ids = selection_ids
        self._metrics = metrics
        self._payload = payload


def _features(values: Any) -> frozenset[SemanticViewFeature]:
    known = {feature.value: feature for feature in SemanticViewFeature}
    return frozenset(
        known[value]
        for value in values
        if value in known and value != "ADHOC_EXPRESSIONS_IN_ORDERBY"
    )


def _with_support(dimension: Dimension, variants: set[Grain | None]) -> Dimension:
    """Derive defaults within the support exposed by the remote variants."""
    grains = frozenset(grain for grain in variants if grain is not None)
    default = (
        GrainDefault.NATIVE
        if None in variants
        else next(iter(grains))
        if len(grains) == 1
        else GrainDefault.REJECT
    )
    return replace(
        dimension,
        grains=grains,
        allows_default_grain=None in variants,
        omitted_grain=default,
        ungrained_filter=default,
    )


def _dimensions(
    payloads: list[Mapping[str, Any]],
) -> tuple[set[Dimension], dict[tuple[str, Grain | None], str]]:
    """Coalesce wire variants by stable name, retaining their opaque IDs."""
    members: dict[str, Dimension] = {}
    selection_ids: dict[tuple[str, Grain | None], str] = {}
    remote_ids: set[str] = set()
    for payload in sorted(payloads, key=lambda item: str(item["id"])):
        dimension = _dimension(payload)
        raw_grain = payload.get("grain")
        grain = None
        if raw_grain is not None:
            if not isinstance(raw_grain, Mapping) or not raw_grain.get(
                "representation"
            ):
                raise APIClientError(
                    "The API returned invalid dimension grain metadata."
                )
            grain = Grains.get(
                str(raw_grain["representation"]),
                str(raw_grain.get("name") or raw_grain["representation"]),
            )
        key = (dimension.name, grain)
        if key in selection_ids or dimension.id in remote_ids:
            raise APIClientError("The API returned ambiguous dimension variants.")
        previous = members.setdefault(dimension.name, dimension)
        if (previous.type, previous.definition) != (
            dimension.type,
            dimension.definition,
        ):
            raise APIClientError("The API returned inconsistent dimension variants.")
        selection_ids[key] = dimension.id
        remote_ids.add(dimension.id)
    dimensions = {
        _with_support(
            member, {grain for name, grain in selection_ids if name == member.name}
        )
        for member in members.values()
    }
    return dimensions, selection_ids


def _dimension(payload: Mapping[str, Any]) -> Dimension:
    metadata, display_name = _metadata(payload)
    return Dimension(
        id=str(payload["id"]),
        name=str(payload["name"]),
        type=_arrow_type(str(payload.get("type", "utf8"))),
        definition=(
            str(payload["definition"])
            if payload.get("definition") is not None
            else None
        ),
        description=(
            str(payload["description"])
            if payload.get("description") is not None
            else None
        ),
        verbose_name=display_name,
        metadata=metadata,
    )


def _metric(payload: Mapping[str, Any]) -> Metric:
    metadata, display_name = _metadata(payload)
    aggregation_value = payload.get("aggregation")
    try:
        aggregation = (
            AggregationType(str(aggregation_value))
            if aggregation_value is not None
            else None
        )
    except ValueError:
        aggregation = AggregationType.OTHER
    return Metric(
        id=str(payload["id"]),
        name=str(payload["name"]),
        type=_arrow_type(str(payload.get("type", "floating"))),
        definition=str(payload.get("definition") or payload["name"]),
        description=(
            str(payload["description"])
            if payload.get("description") is not None
            else None
        ),
        aggregation=aggregation,
        verbose_name=display_name,
        d3format=_d3format(metadata),
        metadata=metadata,
    )


def _metadata(payload: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    raw = payload.get("metadata")
    metadata = deepcopy(dict(raw)) if isinstance(raw, Mapping) else {}
    display_name = metadata.pop("display_name", None)
    return metadata, str(display_name) if display_name is not None else None


def _d3format(metadata: Mapping[str, Any]) -> str | None:
    extensions = metadata.get("extensions")
    if isinstance(extensions, Mapping):
        superset = extensions.get("superset")
        if isinstance(superset, Mapping) and isinstance(superset.get("d3format"), str):
            return str(superset["d3format"])
    return None


def _arrow_type(value: str) -> pa.DataType:
    return _TYPE_MAP.get(value.split("[", maxsplit=1)[0].lower(), pa.string())


def _semantic_result(payload: Mapping[str, Any]) -> SemanticResult:
    requests_payload = payload.get("requests", [])
    requests_ = [
        SemanticRequest(
            type=str(item.get("type", "semantic-layer-api")),
            definition=str(item.get("definition", "")),
        )
        for item in requests_payload
        if isinstance(item, Mapping)
    ]
    results = payload.get("results")
    if not isinstance(results, Mapping):
        return SemanticResult(requests=requests_, results=pa.table({}))
    schema = results.get("schema", [])
    rows = results.get("rows", [])
    columns: dict[str, pa.Array] = {}
    for field in schema:
        if not isinstance(field, Mapping) or "name" not in field:
            continue
        name = str(field["name"])
        type_name = str(field.get("type", "utf8"))
        arrow_type = _arrow_type(type_name)
        values = [
            _coerce_value(row.get(name), arrow_type)
            for row in rows
            if isinstance(row, Mapping)
        ]
        try:
            columns[name] = pa.array(values, type=arrow_type)
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError) as ex:
            value_types = sorted(
                {type(value).__name__ for value in values if value is not None}
            )
            raise ValueError(
                f"Could not convert API column {name!r} with declared type "
                f"{type_name!r} to Arrow {arrow_type}; received value types "
                f"{value_types or ['null']}"
            ) from ex
    return SemanticResult(requests=requests_, results=pa.table(columns))


def _coerce_value(value: Any, arrow_type: pa.DataType) -> Any:
    if value is None:
        return value

    if pa.types.is_string(arrow_type) or pa.types.is_large_string(arrow_type):
        return value if isinstance(value, str) else str(value)
    if pa.types.is_binary(arrow_type) or pa.types.is_large_binary(arrow_type):
        return value.encode() if isinstance(value, str) else value
    if not isinstance(value, str):
        return value
    if pa.types.is_date(arrow_type):
        return date.fromisoformat(value)
    if pa.types.is_time(arrow_type):
        return time.fromisoformat(value)
    if pa.types.is_timestamp(arrow_type):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    if pa.types.is_decimal(arrow_type):
        return Decimal(value)
    if pa.types.is_integer(arrow_type):
        return int(value)
    if pa.types.is_floating(arrow_type):
        return float(value)
    if pa.types.is_boolean(arrow_type):
        normalized = value.casefold()
        if normalized in {"true", "1"}:
            return True
        if normalized in {"false", "0"}:
            return False
    return value
