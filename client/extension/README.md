# Semantic Layer API extension

Superset extension for any service that implements the Semantic Layer REST API
documented in this repository's `SPEC.md`. It supports OAuth2 authorization-code
authentication and access tokens.

Superset manages personal OAuth authorization, PKCE, one-use state, token
exchange, encrypted storage and serialized refresh. Credentials are isolated by
active metastore, extension, user, semantic-layer UUID and credential generation.
The extension receives `OAuth2Credentials` from the host for queries and schema
discovery; it does not read token storage or register an OAuth callback.

This extension requires the Superset SDK with `OAuth2Config`,
`OAuth2Credentials`, `ExecutionMethod.PERSONAL_OAUTH2`, and the catalog
`Dimension` / `DimensionSelection` interfaces. Manual access-token
connections continue using `ExecutionMethod.CONNECTION`. Hierarchy discovery
runs only with resolved credentials. Semantic API requests use the host
transport, the configured timeout, and a 64 MiB response limit.

REST dimension variants with the same stable member name appear as one Superset
dimension with its supported time grains. The extension preserves each variant's
opaque ID when sending queries, filters, ordering, group limits, value lookups,
and compatibility requests. Compatibility responses can narrow available grains
without changing the member's identity. Native selection is available only when
the API exposes an ungrained variant. A grain-only member with one supported
grain uses that grain by default; with several grains it requires an explicit
choice. The REST filter schema cannot express grouped OR predicates, so those
queries are rejected rather than changing their meaning.

## Configuration

- `api_url`: Semantic Layer REST API base URL.
- `auth_type`: `oauth2` or `access_token`.
- `access_token`: bearer token when using access-token authentication.
- `client_id` and `client_secret`: OAuth2 client credentials when using OAuth2.
- `authorization_url` and `token_url`: optional overrides; by default these
  are derived as `<api_url>/authorize` and `<api_url>/token`.
- `scope`: optional OAuth2 scope string.

After authentication, the extension calls `POST /views` with a `path` to
populate hierarchy selectors and list views at the selected location. The
response's `hierarchy.next` names the next selector; `null` marks the final
level. A semantic layer can fix any leading selections.
When adding a semantic view, those selections are locked and the remaining
levels can be selected. The extension verifies the fixed path again when a
saved semantic view is used.
The extension does not use the older `/views/list` route.

The OAuth redirect URI is:

```text
<Superset public origin>/api/v1/semantic_layer/oauth2/callback
```

Register this fully qualified URI with the OAuth2 provider. Token exchanges use
`client_secret_post`, preserving the Semantic Layer API server's form-based
client authentication. The host supplies the PKCE verifier during code exchange.

## Connecting and testing

Click Connect in the semantic-layer form before Save. Superset creates a private
draft and stores the authenticated user's tokens there. Save atomically promotes
the draft into a saved connection; Cancel discards it. The callback notifies the
originating tab to refresh discovery or retry its operation without returning
tokens to the browser. Each user connects their own account.

After upgrading from the extension-managed OAuth implementation, update the
registered redirect URI and reconnect. Previous personal grants are not reused.
Apply the Superset database migration before testing, and restart both web and
worker processes after installing the new bundle.

Build and bundle from this directory with `superset-extensions bundle`, replace
the installed `.supx`, and reload Superset. For a manual check, first connect and
load a chart as one user. Open the same chart as a second user with access to the
semantic view who has not connected. Authorization should be requested, and
completing it should retry the chart without opening the connection editor.
