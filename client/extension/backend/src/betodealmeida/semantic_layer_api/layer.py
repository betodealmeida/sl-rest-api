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

"""Superset semantic-layer contribution for the Semantic Layer REST API."""

from __future__ import annotations

from typing import Any

from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.context import (
    ExecutionMethod,
    SemanticCredentials,
    SemanticExecutionContext,
)
from superset_core.semantic_layers.decorators import semantic_layer
from superset_core.semantic_layers.layer import (
    SemanticLayer,
    SemanticLayerAuthenticationRequiredError,
)
from superset_core.semantic_layers.oauth2 import OAuth2Config, OAuth2Credentials
from superset_core.semantic_layers.transport import ProviderTransport

from .client import APIClient, APIClientError
from .configuration import (
    APIConfiguration,
    encode_hierarchy_value,
    HIERARCHY_FIELD_PREFIX,
    hierarchy_path_from_fields,
)
from .view import APISemanticView


def _hierarchy_field(index: int) -> str:
    return f"{HIERARCHY_FIELD_PREFIX}{index}"


def _labels(values: list[str | None]) -> list[str]:
    return [
        "unversioned"
        if value is None
        else "unversioned (named value)"
        if value == "unversioned" and None in values
        else value
        for value in values
    ]


def _can_discover(
    configuration: APIConfiguration,
    credentials: SemanticCredentials | None = None,
) -> bool:
    """Use only configured connection credentials or the host's personal grant."""
    if not configuration.api_url:
        return False
    if configuration.auth_type == "access_token":
        token = configuration.access_token
        return bool(token and token.get_secret_value())
    return isinstance(credentials, OAuth2Credentials) and bool(credentials.access_token)


def _placeholder(
    index: int, dependencies: list[str], title: str | None = None
) -> dict[str, Any]:
    return {
        "type": "string",
        "title": title or ("More choices" if index else "Discovery location"),
        "readOnly": True,
        "x-dynamic": True,
        "x-dependsOn": dependencies,
    }


def _add_unavailable_fields(
    schema: dict[str, Any],
    selected_path: list[str | None],
    dependencies: list[str],
    description: str,
) -> None:
    """Keep saved selections visible while discovery credentials are unavailable."""
    properties = schema["properties"]
    order = schema["x-propertyOrder"]
    for index, value in enumerate(selected_path):
        field = _hierarchy_field(index)
        properties[field] = _placeholder(index, dependencies)
        properties[field]["description"] = description
        properties[field].update(
            {
                "title": f"Hierarchy level {index + 1}",
                "enum": [encode_hierarchy_value(value)],
                "x-enumNames": _labels([value]),
                "default": encode_hierarchy_value(value),
            }
        )
        order.append(field)
    if not selected_path:
        field = _hierarchy_field(0)
        properties[field] = _placeholder(0, dependencies)
        properties[field]["description"] = description
        order.append(field)


def _add_discovery_fields(
    schema: dict[str, Any],
    client: APIClient,
    selected_path: list[str | None],
    locked_count: int,
    first_dependencies: list[str],
    *,
    require_selection: bool,
) -> None:
    """Build selectors from each selected path's next-level metadata."""
    properties = schema["properties"]
    order = schema["x-propertyOrder"]
    required = schema.setdefault("required", [])
    path: list[str | None] = []
    while True:
        listing = client.browse(path)
        next_level = listing["hierarchy"]["next"]
        if next_level is None:
            if len(selected_path) > len(path):
                raise APIClientError("The hierarchy path exceeds the final level.")
            break
        index = len(path)
        field = _hierarchy_field(index)
        values = listing["hierarchy"]["values"]
        dependencies = (
            first_dependencies if index == 0 else [_hierarchy_field(index - 1)]
        )
        properties[field] = {
            "type": "string",
            "title": next_level["display_name"],
            "enum": [encode_hierarchy_value(value) for value in values],
            "x-enumNames": _labels(values),
            "x-dynamic": True,
            "x-dependsOn": [*dependencies, field],
        }
        if index < locked_count:
            properties[field]["readOnly"] = True
            properties[field]["default"] = encode_hierarchy_value(selected_path[index])
        elif require_selection and not listing["views"]:
            required.append(field)
        order.append(field)

        if index >= len(selected_path):
            break

        selected = selected_path[index]
        if selected not in values:
            if index < locked_count:
                raise APIClientError(
                    "A fixed hierarchy selection is no longer available."
                )
            break
        path.append(selected)


def _effective_path(
    configuration: APIConfiguration,
    runtime_configuration: dict[str, Any],
) -> tuple[list[str | None], dict[str, Any]]:
    """Enforce the layer's fixed prefix and remove form fields from API config."""
    selected = hierarchy_path_from_fields(runtime_configuration)
    fixed = configuration.fixed_path
    if selected[: len(fixed)] != fixed[: len(selected)]:
        raise ValueError("The hierarchy selection conflicts with the semantic layer.")
    path = selected if len(selected) >= len(fixed) else list(fixed)
    additional = {
        key: value
        for key, value in runtime_configuration.items()
        if not key.startswith(HIERARCHY_FIELD_PREFIX)
    }
    return path, additional


@semantic_layer(
    id="semantic-layer-api",
    name="Semantic Layer API",
    description="Connect to a service implementing the Semantic Layer REST API.",
)
class APISemanticLayer(SemanticLayer[APIConfiguration, APISemanticView]):
    """Semantic-layer provider backed by the Semantic Layer REST API."""

    configuration_class = APIConfiguration
    supported_execution_methods = frozenset(
        {
            ExecutionMethod.CONNECTION,
            ExecutionMethod.PERSONAL_OAUTH2,
        }
    )

    @classmethod
    def get_oauth2_config(
        cls,
        configuration: APIConfiguration | None = None,
    ) -> OAuth2Config | None:
        """Delegate personal authorization, PKCE, storage and refresh to Superset."""
        if configuration is None or configuration.auth_type != "oauth2":
            return None
        return OAuth2Config(
            authorization_url=configuration.resolved_authorization_url,
            token_url=configuration.resolved_token_url,
            client_id=configuration.client_id,
            client_secret=configuration.client_secret.get_secret_value(),
            client_auth="client_secret_post",
            scopes=tuple(configuration.scope.split()),
            resource_origins=(configuration.api_url,),
        )

    def __init__(
        self,
        configuration: APIConfiguration,
        *,
        cache_token: str,
        context: SemanticExecutionContext,
        transport: ProviderTransport,
        credentials: SemanticCredentials | None = None,
    ) -> None:
        if credentials is not None and (
            not isinstance(credentials, OAuth2Credentials)
            or configuration.auth_type != "oauth2"
        ):
            raise ValueError(
                "Unsupported host credentials for this authentication method"
            )
        if configuration.auth_type == "oauth2" and credentials is None:
            raise SemanticLayerAuthenticationRequiredError("oauth2")
        self.credentials = credentials
        self.configuration = configuration
        self.cache_token = cache_token
        self.context = context
        self.transport = transport

    @classmethod
    def from_configuration(
        cls,
        configuration: dict[str, Any],
        *,
        cache_token: str,
        context: SemanticExecutionContext,
        transport: ProviderTransport,
        credentials: SemanticCredentials | None = None,
    ) -> APISemanticLayer:
        return cls(
            APIConfiguration.model_validate(configuration),
            cache_token=cache_token,
            context=context,
            transport=transport,
            credentials=credentials,
        )

    @classmethod
    def get_configuration_schema(
        cls,
        configuration: APIConfiguration | None = None,
        *,
        transport: ProviderTransport,
        readiness: SemanticCredentialReadiness,
        credentials: SemanticCredentials | None = None,
    ) -> dict[str, Any]:
        schema = APIConfiguration.model_json_schema()
        properties = schema["properties"]
        properties.pop("fixed_path", None)
        schema["required"] = ["api_url"]
        properties["auth_type"]["x-dynamic"] = True
        properties["auth_type"]["x-dependsOn"] = ["auth_type"]
        properties["auth_type"]["x-enumNames"] = ["OAuth2", "access token"]

        auth_type = configuration.auth_type if configuration else "oauth2"
        auth_fields = (
            ["access_token"]
            if auth_type == "access_token"
            else [
                "client_id",
                "client_secret",
                "authorization_url",
                "token_url",
                "scope",
            ]
        )
        schema["required"].extend(
            ["access_token"]
            if auth_type == "access_token"
            else ["client_id", "client_secret"]
        )
        order = ["api_url", "auth_type", *auth_fields]
        schema["x-propertyOrder"] = order
        dependencies = ["api_url", "auth_type", *auth_fields[:1]]
        if auth_type == "oauth2":
            dependencies.append("client_secret")

        if (
            readiness is SemanticCredentialReadiness.RESOLVED
            and configuration
            and _can_discover(configuration, credentials)
        ):
            try:
                client = APIClient(
                    configuration, transport=transport, credentials=credentials
                )
                _add_discovery_fields(
                    schema,
                    client,
                    configuration.fixed_path,
                    0,
                    dependencies,
                    require_selection=False,
                )
            except (APIClientError, SemanticLayerAuthenticationRequiredError):
                for key in list(properties):
                    if key.startswith(HIERARCHY_FIELD_PREFIX):
                        properties.pop(key)
                order[:] = [
                    key for key in order if not key.startswith(HIERARCHY_FIELD_PREFIX)
                ]
                _add_unavailable_fields(
                    schema,
                    configuration.fixed_path,
                    dependencies,
                    "Unable to load hierarchy choices. "
                    "Check the URL and authentication.",
                )
        else:
            _add_unavailable_fields(
                schema,
                configuration.fixed_path if configuration else [],
                dependencies,
                "Complete authentication to load discovery choices.",
            )
        order.append("request_timeout")
        return schema

    @classmethod
    def get_runtime_schema(
        cls,
        configuration: APIConfiguration,
        runtime_data: dict[str, Any] | None = None,
        *,
        transport: ProviderTransport,
        readiness: SemanticCredentialReadiness,
        credentials: SemanticCredentials | None = None,
    ) -> dict[str, Any]:
        schema: dict[str, Any] = {
            "type": "object",
            "title": "Semantic Layer API runtime configuration",
            "additionalProperties": True,
            "properties": {},
            "x-propertyOrder": [],
        }
        selected, _ = _effective_path(configuration, runtime_data or {})
        if readiness is not SemanticCredentialReadiness.RESOLVED or not _can_discover(
            configuration, credentials
        ):
            _add_unavailable_fields(
                schema,
                selected,
                [],
                "Complete authentication to load discovery choices.",
            )
            return schema
        client = APIClient(configuration, transport=transport, credentials=credentials)
        _add_discovery_fields(
            schema,
            client,
            selected,
            len(configuration.fixed_path),
            [],
            require_selection=True,
        )
        return schema

    def get_semantic_views(
        self,
        runtime_configuration: dict[str, Any],
    ) -> set[APISemanticView]:
        path, additional = _effective_path(self.configuration, runtime_configuration)
        client = APIClient(
            self.configuration,
            additional,
            transport=self.transport,
            credentials=self.credentials,
        )
        return {
            APISemanticView(str(summary["name"]), client, summary)
            for summary in client.list_views(path)
            if summary.get("name")
        }

    def get_semantic_view(
        self,
        name: str,
        additional_configuration: dict[str, Any],
    ) -> APISemanticView:
        path, additional = _effective_path(self.configuration, additional_configuration)
        client = APIClient(
            self.configuration,
            additional,
            transport=self.transport,
            credentials=self.credentials,
        )
        if path and name not in {
            str(summary["name"]) for summary in client.list_views(path)
        }:
            raise ValueError("The semantic view is outside the selected hierarchy.")
        return APISemanticView(name, client)
