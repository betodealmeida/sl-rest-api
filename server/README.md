# Semantic Layer REST API reference server

A Litestar reference implementation of the protocol described in [`SPEC.md`](../SPEC.md). This server speaks for the Pandas semantic layer from [`betodealmeida/pandas-semantic-layer`](https://github.com/betodealmeida/pandas-semantic-layer).

## Run

```bash
git clone https://github.com/apache/superset.git
pip install superset/superset-core

# install the Pandas semantic layer implementation
git clone https://github.com/betodealmeida/pandas-semantic-layer.git
pip install pandas-semantic-layer/backend

git clone https://github.com/betodealmeida/sl-db-engine-spec.git
cd sl-db-engine-spec/server/
pip install -e .

# optional: pass the layer's configuration as JSON
export SEMANTIC_LAYER_CONFIGURATION='{"dataset": "sales"}'

semantic-api
# or
litestar --app semantic_api.app:app run
```

OpenAPI docs are served at `/schema`. Swagger UI at `/schema/swagger`.

## View discovery

The sample views live at two different depths in a three-level hierarchy:

| View | Group | Area | Variant |
| --- | --- | --- | --- |
| `marketing` | `foo` | `bar` | — |
| `sales` | `foo` | `bar` | `baz` |

`marketing` is available at the area level while `sales` is under a variant.
The view names remain
`marketing` and `sales` in `/views` and in query URLs; their discovery
locations can change without changing those identifiers.

Start at the root and send each returned value as the next path element:

```bash
curl localhost:8000/views -H 'content-type: application/json' -d '{"path":[]}'
curl localhost:8000/views -H 'content-type: application/json' -d '{"path":["foo"]}'
curl localhost:8000/views -H 'content-type: application/json' -d '{"path":["foo","bar"]}'
```

The area response includes `marketing` in `views` and `"values": ["baz"]`
for the next level. The final request returns `sales` with `"next": null`:

```bash
curl localhost:8000/views -H 'content-type: application/json' -d '{"path":["foo","bar","baz"]}'
```

## Quick start

```bash
# 1. list views (legacy flat list)
curl localhost:8000/views/list -H 'content-type: application/json' -d '{}'

# 2. inspect a view
curl localhost:8000/views/sales -H 'content-type: application/json' -d '{}'

# 3. query it
curl localhost:8000/views/sales/query \
    -H 'content-type: application/json' \
    -d '{
        "query": {
            "metrics":    ["sales.total_revenue"],
            "dimensions": ["sales.product_category"]
        }
    }'
```

## Run the local PoP implementation

The PoP implementation needs the SDK from the isolated Superset worktree and
the updated Pandas provider. From the `sl-db-engine-spec` repository root,
install all three into the same virtual environment:

```bash
uv pip install --python .venv/bin/python \
    -e /private/tmp/superset-period-over-period/superset-core \
    -e ../pandas-semantic-layer/backend \
    -e ./server
.venv/bin/semantic-api
```

The SDK worktree is on `feat/semantic-period-over-period`; the original
Superset checkout is not used by this environment. Stop any older reference
server before starting this one. The sample data covers January–April 2024.

Inspect the view to see `PERIOD_OVER_PERIOD` and the available date grains:

```bash
curl -sS localhost:8000/views/sales \
    -H 'content-type: application/json' -d '{}'
```

The reporting range belongs in ordinary `query.filters`. Adding PoP only adds
comparison columns: removing it from the following requests preserves every
original metric value and row. PoP requires both lower and upper time bounds;
unbounded comparisons return `400` with `code: "TIME_RANGE_REQUIRED"`.

Request February totals compared with January, including changes:

```bash
curl -sS localhost:8000/views/sales/query \
    -H 'content-type: application/json' \
    -d '{"query": {
        "metrics": ["sales.total_revenue"],
        "filters": [
            {"column": "sales.sale_date", "operator": ">=", "value": "2024-02-01"},
            {"column": "sales.sale_date", "operator": "<", "value": "2024-03-01"}
        ],
        "period_over_period": {
            "time_dimension": "sales.sale_date",
            "comparisons": [{
                "id": "mom",
                "shift": {"count": -1, "unit": "month"},
                "outputs": ["previous", "difference", "relative_change"]
            }]
        }
    }}'
```

Expected values are `total_revenue: 3441.5`,
`total_revenue__pop__mom__previous: 3031.25`,
`total_revenue__pop__mom__difference: 410.25`, and
`total_revenue__pop__mom__relative_change: 0.135340206185567`.

For a monthly time series, select the month grain and expand the range:

```bash
curl -sS localhost:8000/views/sales/query \
    -H 'content-type: application/json' \
    -d '{"query": {
        "metrics": ["sales.total_revenue", "sales.average_price"],
        "dimensions": ["sales.sale_date@P1M"],
        "filters": [
            {"column": "sales.sale_date", "operator": ">=", "value": "2024-02-01"},
            {"column": "sales.sale_date", "operator": "<", "value": "2024-05-01"}
        ],
        "period_over_period": {
            "time_dimension": "sales.sale_date",
            "comparisons": [{
                "id": "mom", "shift": {"count": -1, "unit": "month"}
            }]
        }
    }}'
```

This returns February, March, and April bucket labels with previous-month
values alongside each metric. Averages are recomputed from each interval's
facts. Other supported date grain IDs are `sales.sale_date@P1D`,
`sales.sale_date@P1W`, `sales.sale_date@P3M`, and `sales.sale_date@P1Y`.
Discover these IDs from metadata rather than constructing them in clients.

For a daily series with a week shift:

```bash
curl -sS localhost:8000/views/sales/query \
    -H 'content-type: application/json' \
    -d '{"query": {
        "metrics": ["sales.total_revenue"],
        "dimensions": ["sales.sale_date@P1D"],
        "filters": [
            {"column": "sales.sale_date", "operator": ">=", "value": "2024-02-01"},
            {"column": "sales.sale_date", "operator": "<", "value": "2024-03-01"}
        ],
        "period_over_period": {
            "time_dimension": "sales.sale_date",
            "comparisons": [{
                "id": "wow", "shift": {"count": -1, "unit": "week"}
            }]
        }
    }}'
```

The sample is sparse, so unmatched prior days produce nulls. Add
`"alignment": "matched_dates"` inside `period_over_period` to use additive
daily date matching instead of independent shifted ranges. The latter is the
default; neither mode synthesizes missing current days.

To inspect a semantic validation error, request `matched_dates` for the
non-additive average-price metric:

```bash
curl -i localhost:8000/views/sales/query \
    -H 'content-type: application/json' \
    -d '{"query": {
        "metrics": ["sales.average_price"],
        "filters": [
            {"column": "sales.sale_date", "operator": ">=", "value": "2024-02-01"},
            {"column": "sales.sale_date", "operator": "<", "value": "2024-03-01"}
        ],
        "period_over_period": {
            "time_dimension": "sales.sale_date",
            "alignment": "matched_dates",
            "comparisons": [{
                "id": "mom", "shift": {"count": -1, "unit": "month"}
            }]
        }
    }}'
```

This returns `400 application/problem+json` with `code: "UNSUPPORTED_QUERY"`.
The reference provider supports standard-calendar date comparisons and shared
`GROUP_LIMIT` membership. It rejects modeled calendars, timestamp reporting
axes, and `GROUP_OTHERS`, which it does not advertise. Querying
`/views/sales/row-count` with the same payload counts the result window.
