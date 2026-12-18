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

"""Host-managed personal OAuth declaration and typed credential propagation."""

# ruff: noqa: S105, S106 -- deterministic OAuth test credentials

from typing import Any

import pytest
from betodealmeida.semantic_layer_api.client import APIClient
from betodealmeida.semantic_layer_api.configuration import APIConfiguration
from betodealmeida.semantic_layer_api.layer import APISemanticLayer
from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.context import ExecutionMethod
from superset_core.semantic_layers.layer import SemanticLayerAuthenticationRequiredError
from superset_core.semantic_layers.oauth2 import OAuth2Credentials
from test_discovery import response


def configuration(**overrides: Any) -> APIConfiguration:
    """Build a complete personal OAuth configuration without stored tokens."""
    return APIConfiguration.model_validate(
        {
            "api_url": "https://semantic-layer.example.test/api",
            "client_id": "client-id",
            "client_secret": "client-secret",
            "scope": "views.read queries.execute",
            **overrides,
        }
    )


def test_oauth_declaration_preserves_client_auth_and_resource_binding() -> None:
    """Superset receives all issuer/client/resource settings needed to own OAuth."""
    settings = APISemanticLayer.get_oauth2_config(configuration())
    assert settings is not None
    assert (
        settings.authorization_url
        == "https://semantic-layer.example.test/api/authorize"
    )
    assert settings.token_url == "https://semantic-layer.example.test/api/token"
    assert settings.client_auth == "client_secret_post"
    assert settings.scopes == ("views.read", "queries.execute")
    assert settings.resource_origins == ("https://semantic-layer.example.test/api",)
    assert settings.client_secret == "client-secret"
    assert "client-secret" not in repr(settings)
    assert APISemanticLayer.supported_execution_methods == frozenset(
        {
            ExecutionMethod.CONNECTION,
            ExecutionMethod.PERSONAL_OAUTH2,
        }
    )


def test_access_token_mode_does_not_declare_personal_oauth() -> None:
    """Manual tokens continue using the connection-credential execution method."""
    assert APISemanticLayer.get_oauth2_config() is None
    assert (
        APISemanticLayer.get_oauth2_config(
            configuration(auth_type="access_token", access_token="manual")
        )
        is None
    )


def test_oauth_endpoint_overrides_are_declared() -> None:
    """Explicit identity-provider endpoints are preserved."""
    settings = APISemanticLayer.get_oauth2_config(
        configuration(
            authorization_url="https://identity.example/authorize",
            token_url="https://identity.example/token",
        )
    )
    assert settings is not None
    assert settings.authorization_url == "https://identity.example/authorize"
    assert settings.token_url == "https://identity.example/token"


def test_personal_credentials_reach_saved_and_discovered_views(
    binding: dict[str, Any], transport: Any
) -> None:
    """Every view client uses the exact personal token supplied by Superset."""
    credentials = OAuth2Credentials(access_token="host-personal-token")
    layer = APISemanticLayer.from_configuration(
        configuration().model_dump(mode="python"),
        credentials=credentials,
        **binding,
    )
    transport.request.return_value = response(
        {"hierarchy": {"next": None}, "views": [{"name": "sales"}]}
    )
    discovered = next(iter(layer.get_semantic_views({})))
    saved = layer.get_semantic_view("sales", {})
    transport.request.return_value = response(
        {"name": "sales", "metrics": [], "dimensions": []}
    )
    discovered.get_metrics()
    saved.get_metrics()
    for call in transport.request.call_args_list:
        assert call.kwargs["headers"]["Authorization"] == "Bearer host-personal-token"


@pytest.mark.parametrize("runtime", [False, True])
def test_personal_credentials_reach_schema_discovery(
    transport: Any, runtime: bool
) -> None:
    """Connect-before-Save and saved-view discovery use the typed host channel."""
    transport.request.return_value = response(
        {
            "hierarchy": {
                "next": {"id": "namespace", "display_name": "Namespace"},
                "values": ["sales"],
            },
            "views": [],
        }
    )
    hook = (
        APISemanticLayer.get_runtime_schema
        if runtime
        else APISemanticLayer.get_configuration_schema
    )
    schema = hook(
        configuration(),
        transport=transport,
        readiness=SemanticCredentialReadiness.RESOLVED,
        credentials=OAuth2Credentials(access_token="host-personal-token"),
    )
    assert schema["properties"]["hierarchy_0"]["enum"] == ["sales"]
    assert transport.request.call_args.kwargs["headers"] == {
        "Authorization": "Bearer host-personal-token"
    }


def test_personal_execution_without_host_credentials_refuses_fallback(
    binding: dict[str, Any], transport: Any
) -> None:
    """A manual token present in OAuth configuration cannot replace a personal grant."""
    config = configuration(access_token="must-not-be-used")
    with pytest.raises(SemanticLayerAuthenticationRequiredError):
        APISemanticLayer.from_configuration(config.model_dump(mode="python"), **binding)
    with pytest.raises(SemanticLayerAuthenticationRequiredError):
        APIClient(config, transport=transport).browse([])
    transport.request.assert_not_called()


def test_resolved_oauth_schema_without_grant_stays_static(transport: Any) -> None:
    """Readiness alone does not authorize personal schema discovery."""
    schema = APISemanticLayer.get_configuration_schema(
        configuration(),
        transport=transport,
        readiness=SemanticCredentialReadiness.RESOLVED,
    )
    assert schema["properties"]["hierarchy_0"]["readOnly"] is True
    transport.request.assert_not_called()
