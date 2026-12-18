# Semantic Layer REST API

This specification describes a simple REST API for accessing a semantic layer and associated semantic views (models/cubes/etc., depending on the terminology used). It was built in order to integrate [Apache Superset](https://superset.apache.org/) with [DataJunction](https://datajunction.io/), but is generic enough to be implemented in other semantic layers and accessed by other clients.

Because it was built with Superset as its first client, it maps the Python interface 1:1 with the REST calls:

## Concepts

| Python                  | REST resource                               |
| ----------------------- | ------------------------------------------- |
| `SemanticView`          | `/views/{view_name}`                        |
| `Dimension`, `Metric`   | Embedded objects, keyed by stable `id`      |
| `SemanticQuery`         | Request body of `/views/{view_name}/query`  |
| `SemanticResult`        | Response wrapping `requests` + tabular data |

The API assumes the semantic layer is already properly configured. Some semantic layers, like Snowflake, might require additional runtime configuration. For example, Snowflake might have been configured without a default schema, so when listing semantic views it's necessary to pass additional configuration specifying the schema. This information is usually provided through a sidechannel. For Snowflake the Superset semantic layer extension uses the stored credentials and stored configuration to figure out which schemas are available, and prompts the user to choose one when browsing available views. I assume most semantic layers will ignore the extra configuration until the day additional complexity makes it necessary.

The extra configuration payload is called `runtime_configuration` when exploring views (since the configuration is transient), and `additional_configuration` when querying a specific semantic view (since the information is likely stored in the client). In retrospect, from the point of view of the semantic layer the difference is inconsequential, and we should have used `extra_configuration` for both. We might simplify it in the future.

## Media types

All payloads are JSON (`application/json`). Tabular results use:

```json
{
    "schema": [{"name": "<col>", "type": "<arrow-type-name>"}],
    "rows":   [{"<col>": <value>, ...}]
}
```

Arrow types are reported using the Arrow JSON type object's `name` value (`int`, `floating`, `utf8`, `date`, `timestamp`, …), without precision or unit parameters. Temporal values are serialised as ISO 8601 strings.

## Errors

Errors follow [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) Problem Details for HTTP APIs. Error responses should use the `application/problem+json` media type and include a JSON object with these members:

| Member | Required | Meaning |
| ------ | -------- | ------- |
| `type` | Yes | URI reference identifying the problem type. Use `about:blank` when no more specific type is available. |
| `title` | Yes | Short, stable, human-readable summary of the problem type. |
| `status` | Yes | HTTP status code for this occurrence. It must match the HTTP response status. |
| `detail` | Yes | Human-readable explanation specific to this occurrence. Clients must not parse this field for structured information. |
| `instance` | No | URI reference identifying this specific occurrence. |

Problem-specific extension members are allowed. This specification reserves `code` for a stable machine-readable error code and `invalid_params` for request validation failures. `invalid_params` is an array of objects with `name` and `reason` fields; `name` should use a JSON Pointer when the invalid value is in a JSON request body.

Examples:

```json
{
    "type": "https://semantic-layer.example/problems/view-not-found",
    "title": "Semantic view not found",
    "status": 404,
    "detail": "Semantic view 'foo' does not exist.",
    "code": "VIEW_NOT_FOUND"
}
```

```json
{
    "type": "https://semantic-layer.example/problems/invalid-query",
    "title": "Invalid semantic query",
    "status": 400,
    "detail": "Metric 'sales.revenue' is not part of semantic view 'inventory'.",
    "code": "UNKNOWN_METRIC",
    "invalid_params": [
        {
            "name": "/query/metrics/0",
            "reason": "Unknown metric id for this semantic view."
        }
    ]
}
```

| Status | Meaning                                            |
| ------ | -------------------------------------------------- |
| 400    | Malformed payload, unknown metric/dimension id, …  |
| 404    | View does not exist                                |
| 422    | The request body failed schema validation          |
| 500    | Layer raised an unexpected exception               |

## Endpoints

### `POST /views/list` (deprecated)

Lists all matching semantic views as a flat array for existing clients. This
endpoint does not accept `path`; including it, even as `null` or `[]`, is a
request validation error. Runtime configuration continues to filter the list
as supported by the producer.

Request:

```json
{"runtime_configuration": {}}
```

Response:

```json
[
    {
        "name": "sales",
        "display_name": "Sales overview",
        "uid": "pandas.sales",
        "features": ["GROUP_LIMIT"]
    }
]
```

### `POST /views`

Browses semantic views at a location in the discovery hierarchy. `POST` is used
because the runtime configuration is a free-form JSON object. The `path` array
is required; use `[]` to browse the root. An omitted or `null` path is a request
validation error. This endpoint always returns an object with `hierarchy` and
`views`, including when the path is empty.

Request:

```json
{"runtime_configuration": {}, "path": []}
```

Each path element is an opaque value returned in the preceding response's
`hierarchy.values`; clients must not split values on punctuation. The JSON
value `null` inside the array is distinct from every string, including
`"null"`, and represents an absent value at that level. An unknown selection
returns `404`; a path beyond the final level returns `400`.

The response describes the current location, its immediate child choices, and
views at the current location. For example:

```json
{"runtime_configuration": {}, "path": ["example.area"]}
```

```json
{
    "hierarchy": {
        "next": {"id": "version", "display_name": "Version"},
        "values": ["main", "preview", null]
    },
    "views": [{"name": "sales", "uid": "pandas.sales", "features": []}]
}
```

At a terminal path, `next` is `null` and `values` is omitted. Each non-null
level has an `id` and `display_name`. When `next` is non-null, `values` is
required and lists choices for `next`, in stable order; it may be empty or
include JSON `null`. A view can exist at a partial path that also has child
choices. Servers without a hierarchy return `{"next": null}` and their views
at `path: []`. Both hierarchy choices and views must respect the caller's
access.

`name` is the stable identifier used in endpoint paths. The optional `display_name` is a human-readable label for presentation and may be a string or `null`. Clients should fall back to `name` when `display_name` is absent, `null`, or empty. Including it in this lightweight response lets clients render view pickers without fetching every view's full metadata.

Superset has the concept of [features](https://github.com/apache/superset/blob/97eafd6140085f81ec3e70c85215cd5e6a5608fb/superset-core/src/superset_core/semantic_layers/view.py#L33-L40) for semantic layers. This specification includes:

- `ADHOC_EXPRESSIONS_IN_ORDERBY`
- `GROUP_LIMIT`
- `GROUP_OTHERS`
- `PERIOD_OVER_PERIOD`

`GROUP_LIMIT` is a feature that allows specifying separate filter constraints for the group limit subquery. This is useful when you want to determine the top N groups using different criteria (e.g., a different time range) than the main query. For example, you might want to find the top 10 products by sales over the last 30 days, but then show daily sales for those products over the last 7 days. `GROUP_OTHERS` is an additional feature that allows the remaining categories to be grouped together in an "others" bucket. Since the implementation of these features is not trivial, they are considered optional.

For `group_limit.filters`, an omitted field or `null` inherits the outer query's `filters`. An empty list ranks without filters. A nonempty list replaces the outer filters for ranking; the outer query still uses its own filters.

`PERIOD_OVER_PERIOD` allows computing prior metric values and optional changes at query time through `query.period_over_period`. It is optional and independent of `GROUP_LIMIT` and `GROUP_OTHERS`. Clients must check the view's features before requesting it; servers must reject unsupported requests rather than silently omit comparisons. See [Period-over-period comparisons](#period-over-period-comparisons) for the request schema and semantics.

(`ADHOC_EXPRESSIONS_IN_ORDERBY` should be self-explanatory.)

### `POST /views/{view_name}`

Returns a view's metadata. The body carries any `additional_configuration` the view needs to materialise (often `{}`).

Request:

```json
{"additional_configuration": {}}
```

Response:

```json
{
    "name": "sales",
    "display_name": "Sales overview",
    "uid": "pandas.sales",
    "features": ["GROUP_LIMIT"],
    "dimensions": [
        {
            "id": "sales.product_category",
            "name": "product_category",
            "type": "utf8",
            "metadata": {
                "display_name": "Product category",
                "semantic_type": "category",
                "filter": {
                    "kind": "select",
                    "operators": ["=", "!=", "IN", "NOT IN", "IS NULL", "IS NOT NULL"],
                    "default_operator": "IN",
                    "multi": true
                }
            },
            "definition": "product_category",
            "description": "The product category dimension.",
            "grain": null
        }
    ],
    "metrics": [
        {
            "id": "sales.total_revenue",
            "name": "total_revenue",
            "type": "floating",
            "metadata": {
                "display_name": "Total revenue",
                "semantic_type": "currency",
                "unit": {"kind": "currency", "code": "USD"},
                "attributes": ["certified", "core"],
                "format": {
                    "preset": "currency",
                    "precision": 2,
                    "scale": 1
                },
                "filter": {
                    "kind": "range",
                    "operators": ["=", "!=", ">", ">=", "<", "<=", "between"],
                    "default_operator": "between"
                },
                "extensions": {
                    "superset": {"d3format": "$,.2f"},
                    "google_sheets": {
                        "numberFormat": {
                            "type": "CURRENCY",
                            "pattern": "$#,##0.00"
                        }
                    }
                }
            },
            "definition": "SUM(revenue)",
            "description": "Total sales revenue.",
            "aggregation": null
        }
    ]
}
```

The full metadata response repeats the optional, nullable `display_name` from the list response. When it is a non-empty string here, it is authoritative for the materialised view.

The `metadata` attribute is optional and omitted when empty. Top-level metadata is strict: servers must emit only the documented keys below. Producer-specific, experimental, and client-native annotations belong under `extensions`.

| Key | Meaning |
| --- | ------- |
| `display_name` | Human-readable label for the column. |
| `semantic_type` | Optional business classification. Known values are `currency`, `percentage`, `proportion`, `count`, `duration`, `data_size`, `date`, `timestamp`, `identifier`, `category`, `url`, `boolean`, `number`, and `string`. |
| `unit` | Semantic unit object. |
| `attributes` | String tags or classifications associated with the column. |
| `format` | Presentation hints for clients that render values. |
| `filter` | UI hints for building filter controls; query semantics still use the `filters` request payload. |
| `extensions` | Namespaced objects for producer-specific, experimental, or client-native metadata. |

### Metadata Schema

This JSON Schema describes the portable metadata contract. Producers may omit any optional field. Consumers must tolerate absent `metadata`, absent nested objects, and unknown extension namespaces.

```json
{
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$defs": {
        "ColumnMetadata": {
            "type": "object",
            "additionalProperties": false,
            "properties": {
                "display_name": {"type": "string"},
                "semantic_type": {
                    "type": "string",
                    "enum": [
                        "currency",
                        "percentage",
                        "proportion",
                        "count",
                        "duration",
                        "data_size",
                        "date",
                        "timestamp",
                        "identifier",
                        "category",
                        "url",
                        "boolean",
                        "number",
                        "string"
                    ]
                },
                "unit": {"$ref": "#/$defs/Unit"},
                "attributes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "uniqueItems": true
                },
                "format": {"$ref": "#/$defs/FormatMetadata"},
                "filter": {"$ref": "#/$defs/FilterMetadata"},
                "extensions": {"$ref": "#/$defs/Extensions"}
            }
        },
        "Unit": {
            "oneOf": [
                {"$ref": "#/$defs/AtomicUnit"},
                {"$ref": "#/$defs/CompoundUnit"}
            ]
        },
        "AtomicUnit": {
            "type": "object",
            "additionalProperties": false,
            "required": ["kind"],
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [
                        "currency",
                        "time",
                        "data_size",
                        "percentage",
                        "proportion",
                        "count",
                        "unitless"
                    ]
                },
                "code": {"type": "string", "minLength": 1}
            }
        },
        "CompoundUnit": {
            "type": "object",
            "additionalProperties": false,
            "required": ["numerator", "denominator"],
            "properties": {
                "numerator": {"$ref": "#/$defs/AtomicUnit"},
                "denominator": {"$ref": "#/$defs/AtomicUnit"}
            }
        },
        "FormatMetadata": {
            "type": "object",
            "additionalProperties": false,
            "properties": {
                "preset": {
                    "type": "string",
                    "enum": [
                        "smart_number",
                        "number",
                        "currency",
                        "percentage",
                        "duration",
                        "data_size"
                    ]
                },
                "precision": {"type": "integer", "minimum": 0},
                "scale": {"type": "number"}
            }
        },
        "FilterMetadata": {
            "type": "object",
            "additionalProperties": false,
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [
                        "text",
                        "number",
                        "range",
                        "date",
                        "datetime",
                        "boolean",
                        "select"
                    ]
                },
                "operators": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "=",
                            "!=",
                            ">",
                            ">=",
                            "<",
                            "<=",
                            "IN",
                            "NOT IN",
                            "IS NULL",
                            "IS NOT NULL",
                            "between",
                            "contains",
                            "starts_with",
                            "ends_with"
                        ]
                    },
                    "uniqueItems": true
                },
                "default_operator": {
                    "type": "string",
                    "enum": [
                        "=",
                        "!=",
                        ">",
                        ">=",
                        "<",
                        "<=",
                        "IN",
                        "NOT IN",
                        "IS NULL",
                        "IS NOT NULL",
                        "between",
                        "contains",
                        "starts_with",
                        "ends_with"
                    ]
                },
                "multi": {"type": "boolean"}
            }
        },
        "Extensions": {
            "type": "object",
            "additionalProperties": {
                "type": "object"
            }
        }
    },
    "$ref": "#/$defs/ColumnMetadata"
}
```

### Units

Units support atomic units and compound rate units:

```json
{"kind": "currency", "code": "USD"}
{"kind": "percentage"}
{"kind": "time", "code": "ms"}
{"kind": "count", "code": "clicks"}
{
    "numerator": {"kind": "data_size", "code": "MB"},
    "denominator": {"kind": "time", "code": "s"}
}
```

Known atomic unit kinds are `currency`, `time`, `data_size`, `percentage`, `proportion`, `count`, and `unitless`. `code` is optional for `currency` and `count`, required for `time` and `data_size`, and omitted for `percentage`, `proportion`, and `unitless`. Currency codes should use ISO 4217 values such as `USD`. Time unit codes should use common short unit symbols such as `ns`, `us`, `ms`, `s`, `min`, `h`, and `d`. Data size codes should use common byte unit symbols such as `B`, `KB`, `MB`, `GB`, and `TB`. Consumers that do not understand structured units may fall back to displaying the `code` if present, otherwise the `kind`.

### Formats

The `metadata.format` attribute is portable and contains only `preset`, `precision`, and `scale`. `format.preset` is one of `smart_number`, `number`, `currency`, `percentage`, `duration`, or `data_size`. `format.precision` is a non-negative integer describing decimal places. `format.scale` is a numeric multiplier applied to raw values before display; omitted means no scaling. For example, a value of `42` with `scale: 0.001` is displayed as `0.042` before precision and preset formatting are applied.

The `percentage` preset assumes raw values are ratios. A raw value of `0.42` with `preset: "percentage"` is displayed as `42%` by clients that follow the portable hint. Use a client-native extension when the target client needs different behavior.

Native client formats live under `metadata.extensions`, for example `extensions.superset.d3format` for Superset and `extensions.google_sheets.numberFormat` for Google Sheets/Coefficient:

```json
{
    "extensions": {
        "superset": {"d3format": "$,.2f"},
        "google_sheets": {
            "numberFormat": {
                "type": "CURRENCY",
                "pattern": "$#,##0.00"
            }
        }
    }
}
```

### Filters

The `metadata.filter` attribute is advisory metadata for query builders. Query semantics still use the `filters` request payload. Initial filter hints describe controls only; dynamic value loading is intentionally outside the metadata payload. Clients that need selectable values should call `POST /views/{view_name}/values`.

Known filter `kind` values are `text`, `number`, `range`, `date`, `datetime`, `boolean`, and `select`. Common fields are `operators`, `default_operator`, and `multi`. When present, `default_operator` must be one of `operators`; `multi` is only meaningful for `select`.

The initial portable operator vocabulary is:

| Operator | Meaning |
| -------- | ------- |
| `=` | Equal to a scalar value. |
| `!=` | Not equal to a scalar value. |
| `>` | Greater than a scalar value. |
| `>=` | Greater than or equal to a scalar value. |
| `<` | Less than a scalar value. |
| `<=` | Less than or equal to a scalar value. |
| `IN` | In a list of values. |
| `NOT IN` | Not in a list of values. |
| `IS NULL` | Value is null; `value` should be `null`. |
| `IS NOT NULL` | Value is not null; `value` should be `null`. |
| `between` | Between two boundary values; `value` should be a two-element list. |
| `contains` | Text contains a substring. |
| `starts_with` | Text starts with a substring. |
| `ends_with` | Text ends with a substring. |

### Extensions

Extension namespaces are objects keyed by stable producer or client names. Known examples are `superset`, `google_sheets`, `datajunction`, `quiver`, and `custom`. Servers must move unknown top-level producer metadata under an extension namespace instead of emitting it at the metadata top level. Clients must ignore unknown extension namespaces and unknown fields inside known extension namespaces.

### `POST /views/{view_name}/query`

Run a semantic query and return the resulting table.

Request mirrors `SemanticQuery`, identifying metrics and dimensions by stable id:

```json
{
    "additional_configuration": {},
    "query": {
        "metrics":    ["sales.total_revenue"],
        "dimensions": ["sales.product_category"],
        "filters": [
            {
                "type":     "WHERE",
                "column":   "sales.region",
                "operator": "=",
                "value":    "North"
            }
        ],
        "order": [{"by": "sales.total_revenue", "direction": "DESC"}],
        "limit":  100,
        "offset": 0,
        "group_limit": {
            "dimensions":   ["sales.product_category"],
            "top":          5,
            "metric":       "sales.total_revenue",
            "direction":    "DESC",
            "group_others": false,
            "filters":      []
        }
    }
}
```

In this example, `group_limit.filters: []` ranks product categories across all regions while the outer query returns only rows from the North region. Omit `group_limit.filters` or set it to `null` to rank within North instead.

Filter `column` is an id; if `type` is `HAVING` it references a metric, if `WHERE` it references a dimension. `value` is a literal, a list (for `IN` / `NOT IN`), or `null` (for `IS NULL` / `IS NOT NULL`).

The response is a `SemanticResult`:

```json
{
    "requests": [{"type": "pandas", "definition": "SELECT METRICS ..."}],
    "results": {
        "schema": [
            {"name": "product_category", "type": "utf8"},
            {"name": "total_revenue", "type": "floating"}
        ],
        "rows": [
            {"product_category": "Electronics", "total_revenue": 5126.5}
        ]
    }
}
```

Result schemas intentionally include only `name` and `type`; column metadata is discoverable from `POST /views/{view_name}`.

#### Period-over-period comparisons

Views declaring `PERIOD_OVER_PERIOD` accept an optional `period_over_period` object in the query. Omitting it or setting it to `null` preserves existing query behavior. Each comparison applies to every selected metric, and the response contains current values alongside the requested comparison outputs. Adding or removing `period_over_period` must not change any original result column, row membership, ordering, pagination, or row count. At least one metric and bounded time filters on the reporting axis are required for comparisons.

For example, this query requests daily revenue by region and its value, difference, and fractional change compared with the preceding week:

```json
{
    "additional_configuration": {},
    "query": {
        "metrics": ["sales.total_revenue"],
        "dimensions": ["sales.order_date@day", "sales.region"],
        "filters": [
            {"column": "sales.order_date", "operator": ">=", "value": "2026-03-01"},
            {"column": "sales.order_date", "operator": "<", "value": "2026-04-01"}
        ],
        "period_over_period": {
            "time_dimension": "sales.order_date",
            "timezone": "UTC",
            "calendar": "standard",
            "alignment": "shifted_range",
            "comparisons": [
                {
                    "id": "wow",
                    "shift": {"count": -1, "unit": "week"},
                    "outputs": ["previous", "difference", "relative_change"]
                }
            ]
        }
    }
}
```

`sales.order_date@day` illustrates an opaque dimension ID returned by view metadata, not an ID syntax clients may construct. The raw and day-grain variants share the same dimension `name`, with `grain: null` and `grain: {"name": "Day", "representation": "P1D"}` respectively. A server must expose distinct IDs for the variants it supports. Clients select a grouping grain by using the corresponding ID from metadata. SDKs that separate catalog dimensions from grain selections can expose these variants through their REST adapter without duplicating their catalog members.

**Reporting axis and grouping.** `time_dimension` identifies the raw date or timestamp axis used to filter and shift periods. For a time series, select that axis or a supported grain variant in `query.dimensions`; the server groups by current reporting time at that grain and by the other selected dimensions. Prior values are aligned to the current reporting bucket, not returned under their original dates. For example, revenue from March 1 appears as the previous-week value on the March 8 row. The comparison date remains internal to the calculation and does not add an output grouping dimension.

For a totals comparison, omit the reporting axis from `query.dimensions`. The same range and shifts still apply, but results are grouped only by the remaining dimensions (or form one aggregate row if none are selected). A query may select at most one variant of the reporting axis. Other temporal dimensions retain their ordinary grouping semantics and are not shifted.

The following JSON Schema defines a non-null `period_over_period` object. Defaults apply when fields are omitted; fields inside the object do not accept `null`.

```json
{
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": false,
    "required": ["time_dimension", "comparisons"],
    "properties": {
        "time_dimension": {"type": "string", "minLength": 1},
        "timezone": {"type": "string", "minLength": 1, "default": "UTC"},
        "calendar": {"type": "string", "minLength": 1, "default": "standard"},
        "alignment": {
            "enum": ["shifted_range", "matched_dates"],
            "default": "shifted_range"
        },
        "comparisons": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": false,
                "required": ["id", "shift"],
                "properties": {
                    "id": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_]*$"},
                    "shift": {
                        "type": "object",
                        "additionalProperties": false,
                        "required": ["count", "unit"],
                        "properties": {
                            "count": {"type": "integer", "not": {"const": 0}},
                            "unit": {"enum": ["day", "week", "month", "quarter", "year"]}
                        }
                    },
                    "outputs": {
                        "type": "array",
                        "minItems": 1,
                        "uniqueItems": true,
                        "items": {"enum": ["previous", "difference", "relative_change"]},
                        "default": ["previous"]
                    }
                }
            }
        }
    }
}
```

**Query time filters and calendars.** The reporting range comes exclusively from ordinary `query.filters`; there is no separate PoP range. The original query computes current metrics, groups, and ranked membership exactly as it would without comparisons. For example, a February comparison uses the same `>= February 1` and `< March 1` filters as an ordinary February query.

This version requires finite lower and upper `WHERE` range bounds on `time_dimension` (or its grain variants), combined with the other query filters by AND. Supported bound operators are `>`, `>=`, `<`, and `<=`; use `>= start` and `< end` for a half-open range. Range predicates compare raw values regardless of grouping grain. A missing bound is a `400` semantic error with `code: "TIME_RANGE_REQUIRED"`; producers must not infer reporting bounds from the available facts. An unbounded ordinary query remains valid without PoP.

Bound literals follow the reporting dimension's ordinary filter types. For DATE comparisons, normalize exclusive lower and inclusive upper bounds to equivalent half-open day boundaries before shifting. Preserve all original filters when computing current values. `timezone` must be a valid IANA timezone name and governs comparison calendar arithmetic; it does not override the original query's grouping conventions.

Negative shift counts select earlier periods; positive counts select later periods. In the `standard` calendar, shifts use local calendar arithmetic, not fixed elapsed seconds. A week is seven calendar days, a quarter is three calendar months, and standard week buckets start on Monday. Invalid destination days are clamped to the destination month's last day: March 31 shifted by one month earlier is February 28 in a non-leap year. Apply the requested count directly, rather than repeatedly shifting by one unit. Calendar arithmetic preserves local wall-clock time across daylight-saving changes; a nonexistent local time advances by the transition gap, and an ambiguous local time uses its earlier occurrence. Timestamp bucket labels must retain their UTC offset or be normalized to UTC so repeated wall-clock times remain distinguishable.

The `standard` calendar is reserved and supports both alignments. Other calendar IDs identify producer-configured business or fiscal calendars. This version supports modeled calendars with `matched_dates` only. Their supported shifts and date mappings are configured by the producer, not supplied as SQL by the client; servers must reject unknown calendars, unsupported shifts, and modeled-calendar `shifted_range` requests. Configuration and calendar discovery are producer-specific and may be documented under namespaced metadata `extensions`. A producer must not silently substitute standard-calendar arithmetic for a modeled mapping. A modeled reporting axis may use an encoded date key, such as an integer `YYYYMMDD`, if the producer declares its date interpretation; query date bounds remain ISO dates.

**Alignment.** The two modes intentionally answer different questions:

| Alignment | Calculation |
| --- | --- |
| `shifted_range` | Aggregate the current reporting interval and each shifted interval independently. For a time series, intersect each current bucket with the reporting range, shift both endpoints of that clipped interval, and aggregate that comparison interval under the current bucket label. An empty shifted interval has no previous value. |
| `matched_dates` | Aggregate at daily grain with the other selected dimensions, map each current date to its comparison date, left-join prior daily aggregates, then sum to the requested output grain. Repeated mappings contribute once per current date; a missing current date contributes neither its current value nor a mapped prior value. |

`shifted_range` must evaluate the metric's definition independently in each interval, including its normal distinct-count, average, or ratio semantics. It must not obtain those metrics by summing finished daily values. Because interval endpoints are shifted independently, month-end clamping can make the sum of time-series prior values differ from a separately requested prior-period total.

`matched_dates` preserves the daily self-join and reaggregation semantics of pre-authored additive growth metrics. In this version it accepts only metrics that can be summed over the daily reporting axis at the requested grouping. Servers must reject unsupported metrics, including non-additive daily averages, distinct counts, and ratios, rather than reinterpret them. Its finest reporting grain is one day; reject finer grains and partial-day date bounds. Modeled calendars require a unique anchor row per reporting date and at most one mapped comparison date per shift. Missing calendar mappings produce null prior values for the affected dates.

**Filters and group membership.** In `shifted_range`, shift the reporting-axis range bounds only for comparison evaluation, retaining each bound's inclusion semantics. Other `WHERE` predicates apply to both periods without shifting. Implementations may reject additional reporting-axis predicate shapes they cannot shift correctly, but must not silently reinterpret them. Query `HAVING` filters select current-period groups after aggregation and do not independently filter out prior values. In `matched_dates`, use the dates admitted by the original query filters as anchors; apply non-time constraints to the mapped facts.

Current-period groups and time buckets determine the result rows. Do not add prior-only groups, synthesize empty time buckets, or replace missing values with zero. Match non-time grouping keys with null-safe equality. For aggregate-only queries, preserve the metric's ordinary empty-input behavior. In `matched_dates`, current-date presence is evaluated for each metric's daily aggregate before comparison joins. Missing prior daily values follow normal SQL `SUM` behavior at coarser grains: ignore nulls, with null if there are no non-null contributions.

When combined with `GROUP_LIMIT`, choose ranked membership once and apply the same membership to every period. Omitted or null `group_limit.filters` inherits the outer query filters unchanged. An explicit filter list replaces those ranking constraints; `[]` ranks without filters. PoP never shifts ranking filters or changes ranked membership. The ranking metric is evaluated as an ordinary metric, without PoP transformation.

With `GROUP_OTHERS`, bucket all non-ranked categories into the same Others group in every period, before computing each period's metric. This includes prior-only categories in the prior Others aggregate when a current Others row exists. Compute changes from the resulting aggregates; do not sum per-category percentages. Only combinations of features declared by the view may be requested.

**Result columns.** Preserve selected dimensions and current metric columns. For every requested metric, comparison, and output, add a column named `{metric.name}__pop__{comparison.id}__{output}`. Use the metric's `name` from view metadata, not its ID or display name. Comparison IDs must be unique in the request. Reject generated names that collide with any other result column; do not silently rename them.

| Output | Value |
| --- | --- |
| `previous` | The aligned comparison-period metric value. Positive shifts still use this output name. |
| `difference` | `current - previous`. |
| `relative_change` | `(current - previous) / NULLIF(previous, 0)`, using fractional arithmetic. |

`relative_change` is a fraction: `0.15` means a 15% increase. Its denominator is the signed previous value, not its absolute value. A null operand produces a null change, and a zero denominator produces a null relative change. The current value and prior value are computed internally even when only a change output is requested. Report actual Arrow result types; fractional changes must not use integer division.

For the example above, result columns include `order_date`, `region`, `total_revenue`, `total_revenue__pop__wow__previous`, `total_revenue__pop__wow__difference`, and `total_revenue__pop__wow__relative_change`. Empty results must still describe all requested output columns in `results.schema`. Presentation metadata for prior values and differences follows the source metric; relative changes have fractional percentage semantics. No generated metric needs to be permanently registered in view metadata.

Ordering, offset, and limit apply after comparisons are assembled. Generated comparison columns cannot be filter, order, or ranking targets in this version; those references continue to identify existing view members. The row-count endpoint accepts the same PoP configuration and counts rows of the same result window, not comparison columns or underlying period rows.

**Execution and errors.** Clients submit all comparisons in one semantic query; they do not need to fetch and join periods themselves. SQL producers should compile them into one SQL statement with shared aggregation and calendar joins where possible. Equivalent SQL is sufficient; this contract does not require particular aliases, CTE names, or SQL text. Preserve all actual backend requests in `requests`.

Return RFC 9457 problem details for unsupported capabilities, alignment/metric combinations, calendars, shifts, or execution dialects. Invalid references, malformed time bounds, duplicate comparison IDs, and output-name collisions are invalid semantic queries. Structural validation failures use `422`; semantic validation failures use `400`, with `invalid_params` identifying the relevant request fields. Never silently drop comparisons or change their alignment. Standalone to-date, trailing-window, and beginning/ending-balance calculations are outside this feature.

### `POST /views/{view_name}/row-count`

Identical request body to `…/query`; returns a single-row table with a `COUNT` column.

### `POST /views/{view_name}/values`

Distinct values for a dimension, optionally filtered.

Request:

```json
{
    "additional_configuration": {},
    "dimension": "sales.region",
    "filters":   []
}
```

Response: a `SemanticResult` whose `rows` contain the unique values.

### `POST /views/{view_name}/compatible-metrics`

In some semantic layers not all metrics and dimensions in a given semantic view are compatible. This is true for MetricFlow, but not for Snowflake or DataJunction. When building charts in Superset this endpoint and the `compatible-dimensions` endpoint are called as metrics or dimensions are selected, narrowing down the set of valid metrics and dimensions.

Request:

```json
{
    "additional_configuration": {},
    "selected_metrics":    ["sales.total_revenue"],
    "selected_dimensions": ["sales.region"]
}
```

Response: an array of metric objects.

### `POST /views/{view_name}/compatible-dimensions`

Same shape as `compatible-metrics`, returning dimensions.

## Changelog

### Unreleased

- Added optional `PERIOD_OVER_PERIOD` queries using the ordinary query time filters, time-series or totals grouping, standard or modeled calendar alignment, and prior values, differences, and fractional changes. Comparisons share ranked membership with `GROUP_LIMIT` and `GROUP_OTHERS`.
- Split discovery by endpoint: `POST /views` requires a `path` array and always returns a hierarchy object; deprecated `POST /views/list` rejects `path` and always returns a flat array.
- Semantic views may now expose a top-level, nullable `display_name` in list and metadata responses. Clients fall back to the stable `name` when it is absent, `null`, or empty.
- Error responses now follow RFC 9457 Problem Details for HTTP APIs and should use `application/problem+json`.
- Column metadata may now be exposed on dimension and metric objects returned by `POST /views/{view_name}`. The optional `metadata` object now has a strict top-level contract: `display_name`, `semantic_type`, `unit`, `attributes`, `format`, `filter`, and `extensions`.
- Added a formal JSON Schema for portable column metadata, including `unit`, `format`, `filter`, and `extensions`.
- `metadata.unit` is documented as an object-only atomic or compound unit. Consumers may tolerate legacy string units during migration, but conforming servers should not emit string units.
- Added portable `metadata.format` for presentation hints with `preset`/`precision`/`scale` fields, including explicit `scale` and percentage semantics. Native client formats such as Superset D3 and Google Sheets number formats belong under namespaced `metadata.extensions`.
- Clarified that `metadata.filter` is advisory query-builder metadata. The first version describes controls/operators/defaults only and does not embed dynamic value endpoint references. Clients should use `POST /views/{view_name}/values` for dynamic selectable values.
- Result schemas remain metadata-free. Clients should discover column metadata from `POST /views/{view_name}` and use `results.schema` only for tabular output column names and Arrow type names.
- Arrow types are reported using the Arrow JSON type object's `name` value (`int`, `floating`, `utf8`, `date`, `timestamp`, …), not PyArrow's canonical string representation (`int64`, `double`, `string`, `date32[day]`, …).

## Conformance

A server is conformant if, for every method on `SemanticView`, the
corresponding endpoint:

1. resolves metric/dimension references by id against the view's `get_metrics()` / `get_dimensions()` before invoking the underlying call;
2. returns `SemanticResult` payloads with the request log preserved verbatim;
3. reports column types using Arrow JSON type names, including `floating` for floating-point values;
4. omits `metadata` when empty;
5. emits only documented top-level metadata keys and places producer-specific, experimental, or client-native metadata under `extensions`;
6. emits RFC 9457 problem details for error responses;
7. when declaring `PERIOD_OVER_PERIOD`, honors the requested alignment, grouping, output columns, and shared ranking semantics, and rejects unsupported comparison requests explicitly.

A client is conformant if it:

1. uses `name` when a view's optional `display_name` is absent, `null`, or empty;
2. resolves result column metadata from `POST /views/{view_name}` and treats `results.schema` as tabular output only;
3. tolerates absent `metadata` and absent nested metadata objects;
4. ignores unknown extension namespaces and unknown fields inside known extension namespaces;
5. treats `metadata.filter` as advisory UI metadata and uses the query `filters` payload for query semantics;
6. checks `PERIOD_OVER_PERIOD` support before requesting comparisons, selects a reporting-axis grain variant for time series, and derives generated column names from metric names and comparison IDs.
