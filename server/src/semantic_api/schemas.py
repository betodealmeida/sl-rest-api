"""Pydantic request models for the REST API.

These mirror :class:`SemanticQuery` and friends with metric and dimension
references collapsed to their stable string ids; the service layer resolves
those ids against the live view.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from superset_core.semantic_layers.types import (
    Operator,
    OrderDirection,
    PeriodAlignment,
    PeriodOutput,
    PeriodShiftUnit,
    PredicateType,
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListViewsRequest(_Model):
    runtime_configuration: dict[str, Any] = Field(default_factory=dict)


class BrowseViewsRequest(ListViewsRequest):
    path: list[str | None]


class ViewRequest(_Model):
    """Common base for any endpoint that needs to materialise a view."""

    additional_configuration: dict[str, Any] = Field(default_factory=dict)


class FilterPayload(_Model):
    type: PredicateType = PredicateType.WHERE
    column: str | None
    operator: Operator
    value: Any = None


class OrderPayload(_Model):
    by: str
    direction: OrderDirection = OrderDirection.ASC


class GroupLimitPayload(_Model):
    dimensions: list[str]
    top: int
    metric: str | None = None
    direction: OrderDirection = OrderDirection.DESC
    group_others: bool = False
    filters: list[FilterPayload] | None = None


class PeriodShiftPayload(_Model):
    count: StrictInt
    unit: PeriodShiftUnit

    @field_validator("count", mode="before")
    @classmethod
    def nonzero_count(cls, value: int) -> int:
        if type(value) is not int or value == 0:
            raise ValueError("Shift count must be a nonzero integer")
        return value


class PeriodComparisonPayload(_Model):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    shift: PeriodShiftPayload
    outputs: list[PeriodOutput] = Field(
        default_factory=lambda: [PeriodOutput.PREVIOUS], min_length=1
    )

    @field_validator("outputs")
    @classmethod
    def unique_outputs(cls, value: list[PeriodOutput]) -> list[PeriodOutput]:
        if len(set(value)) != len(value):
            raise ValueError("Comparison outputs must be unique")
        return value


class PeriodOverPeriodPayload(_Model):
    time_dimension: str = Field(min_length=1)
    comparisons: list[PeriodComparisonPayload] = Field(min_length=1)
    timezone: str = Field(default="UTC", min_length=1)
    calendar: str = Field(default="standard", min_length=1)
    alignment: PeriodAlignment = PeriodAlignment.SHIFTED_RANGE


class QueryPayload(_Model):
    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    filters: list[FilterPayload] = Field(default_factory=list)
    order: list[OrderPayload] = Field(default_factory=list)
    limit: int | None = None
    offset: int | None = None
    group_limit: GroupLimitPayload | None = None
    period_over_period: PeriodOverPeriodPayload | None = None


class QueryRequest(ViewRequest):
    query: QueryPayload


class ValuesRequest(ViewRequest):
    dimension: str
    filters: list[FilterPayload] = Field(default_factory=list)


class CompatibilityRequest(ViewRequest):
    selected_metrics: list[str] = Field(default_factory=list)
    selected_dimensions: list[str] = Field(default_factory=list)
