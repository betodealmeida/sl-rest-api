"""Map REST grain-variant IDs to the SDK's catalog/selection separation."""

from __future__ import annotations

from collections.abc import Iterable

from superset_core.semantic_layers.types import Dimension, DimensionSelection


def dimension_selections(
    dimensions: Iterable[Dimension],
) -> dict[str, DimensionSelection]:
    selections: dict[str, DimensionSelection] = {}
    for dimension in dimensions:
        variants = []
        if dimension.allows_default_grain:
            variants.append((dimension.id, DimensionSelection(dimension)))
        variants.extend(
            (
                f"{dimension.id}@{grain.representation}",
                DimensionSelection(dimension, grain),
            )
            for grain in sorted(dimension.grains, key=lambda item: item.representation)
        )
        for id_, selection in variants:
            if id_ in selections:
                raise ValueError("Ambiguous REST dimension variant identifier")
            selections[id_] = selection
    return selections
