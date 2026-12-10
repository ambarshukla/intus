"""The Azure ring: the Bicep template compiles and keeps its promises, and the
ARM client drives what-if and deploy correctly, against a scripted session."""

from __future__ import annotations

import base64
import json
import re

import pytest

from fakes import FakeResponse, FakeSession
from intus_fabric.azure import (
    TEMPLATE,
    ArmClient,
    AzureError,
    compile_bicep,
    format_changes,
    parameters,
    token_claims,
)

GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
#: Built-in role definition ids: the same in every tenant, so not identifying.
BUILT_IN_ROLES = {
    "ba92f5b4-2d11-453d-a403-e96b0029c9fe",  # Storage Blob Data Contributor
    "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1",  # Storage Blob Data Reader
}


@pytest.fixture(scope="module")
def template() -> dict:
    # Needs the Azure CLI (preinstalled on GitHub's runners): Bicep is only
    # trusted once its own compiler has accepted it.
    return compile_bicep()


def _resources(template: dict, type_: str) -> list[dict]:
    resources = template["resources"]
    items = resources.values() if isinstance(resources, dict) else resources
    return [r for r in items if r["type"] == type_]


def test_bicep_names_no_tenant_principal_or_address():
    source = TEMPLATE.read_text(encoding="utf-8")
    assert set(GUID.findall(source)) <= BUILT_IN_ROLES
    assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", source.replace("0.0.0.0", ""))
    assert not re.search(r"[\w.]+@[\w-]+\.[\w.]+", source)  # no sign-in names (UPNs)


def test_storage_is_adls_gen2_with_entra_only_access(template):
    (account,) = _resources(template, "Microsoft.Storage/storageAccounts")
    properties = account["properties"]
    assert properties["isHnsEnabled"] is True
    assert properties["allowSharedKeyAccess"] is False
    assert properties["allowBlobPublicAccess"] is False


def test_workspace_identity_may_only_read_the_lake(template):
    assignments = _resources(template, "Microsoft.Authorization/roleAssignments")
    by_principal = {a["properties"]["principalId"]: a for a in assignments}
    workspace = by_principal["[parameters('workspaceIdentityObjectId')]"]["properties"]
    assert "variables('storageBlobDataReader')" in workspace["roleDefinitionId"]
    assert template["variables"]["storageBlobDataReader"] == "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1"
    assert workspace["principalType"] == "ServicePrincipal"


def test_log_analytics_has_a_daily_cap(template):
    (workspace,) = _resources(template, "Microsoft.OperationalInsights/workspaces")
    assert "workspaceCapping" in workspace["properties"]


def test_sql_server_takes_entra_sign_in_only_and_has_its_own_identity(template):
    (server,) = _resources(template, "Microsoft.Sql/servers")
    administrators = server["properties"]["administrators"]
    assert administrators["azureADOnlyAuthentication"] is True
    assert administrators["sid"] == "[parameters('adminObjectId')]"
    # Mirroring publishes into OneLake as the server's system-assigned identity.
    assert server["identity"]["type"] == "SystemAssigned"
    assert "administratorLoginPassword" not in server["properties"]


def test_crm_database_is_the_free_offer_and_pauses_rather_than_bills(template):
    (database,) = _resources(template, "Microsoft.Sql/servers/databases")
    assert database["sku"]["name"] == "GP_S_Gen5"
    assert database["properties"]["useFreeLimit"] is True
    assert database["properties"]["freeLimitExhaustionBehavior"] == "AutoPause"


def test_client_firewall_rule_exists_only_when_an_ip_is_given(template):
    rules = {r["name"]: r for r in _resources(template, "Microsoft.Sql/servers/firewallRules")}
    loader = next(r for name, r in rules.items() if "loader" in name)
    assert "empty(parameters('clientIp'))" in loader["condition"]


def test_template_outputs_what_the_cli_reads(template):
    assert {
        "dfsEndpoint",
        "landingContainer",
        "sqlServerFqdn",
        "crmDatabase",
        "sqlServerPrincipalId",
    } <= set(template["outputs"])


def _jwt(claims: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"x.{body}.y"


def test_token_claims_reads_the_payload_without_padding():
    assert token_claims(_jwt({"oid": "o1", "upn": "u"}))["oid"] == "o1"


def test_parameters_use_arms_value_envelope():
    assert parameters({"a": 1}) == {"a": {"value": 1}}


def _arm(responses, subscription="s1"):
    session = FakeSession(responses)
    client = ArmClient(lambda: "t", session, lambda _s: None, subscription_id=subscription)
    return client, session


def test_the_only_enabled_subscription_is_chosen():
    client, _ = _arm(
        [
            FakeResponse(
                200,
                {
                    "value": [
                        {"subscriptionId": "s1", "state": "Enabled"},
                        {"subscriptionId": "s2", "state": "Disabled"},
                    ]
                },
            )
        ],
        subscription=None,
    )
    assert client.subscription_id() == "s1"


def test_several_enabled_subscriptions_must_be_chosen_explicitly():
    enabled = {"subscriptionId": "s", "state": "Enabled"}
    client, _ = _arm([FakeResponse(200, {"value": [enabled, enabled]})], subscription=None)
    with pytest.raises(AzureError, match="INTUS_AZURE_SUBSCRIPTION"):
        client.subscription_id()


def test_only_unregistered_providers_are_registered():
    client, session = _arm(
        [
            FakeResponse(200, {"registrationState": "Registered"}),
            FakeResponse(200, {"registrationState": "NotRegistered"}),
            FakeResponse(200, {}),  # register
            FakeResponse(200, {"registrationState": "Registering"}),
            FakeResponse(200, {"registrationState": "Registered"}),
        ]
    )
    assert client.register_providers(("A", "B")) == ["B"]
    assert [m for m, _u, _k in session.calls].count("POST") == 1


def test_what_if_follows_the_async_location_to_the_changes():
    change = {"changeType": "Create", "resourceId": "/subscriptions/s1/x/providers/T/n"}
    client, session = _arm(
        [
            FakeResponse(202, headers={"Location": "https://management.azure.com/op1"}),
            FakeResponse(202, headers={"Location": "https://management.azure.com/op1"}),
            FakeResponse(200, {"status": "Succeeded", "properties": {"changes": [change]}}),
        ]
    )
    changes = client.what_if("rg", "d", {}, {})
    assert format_changes(changes) == ["  Create     T/n"]
    assert "/whatIf?" in session.calls[0][1]
    assert session.calls[0][2]["json"]["properties"]["mode"] == "Incremental"


def test_deploy_waits_and_returns_plain_outputs():
    client, _ = _arm(
        [
            FakeResponse(201, {}),
            FakeResponse(200, {"properties": {"provisioningState": "Running"}}),
            FakeResponse(
                200,
                {
                    "properties": {
                        "provisioningState": "Succeeded",
                        "outputs": {"dfsEndpoint": {"type": "String", "value": "https://a/"}},
                    }
                },
            ),
        ]
    )
    assert client.deploy("rg", "d", {}, {}) == {"dfsEndpoint": "https://a/"}


def test_failed_deploy_reports_the_failed_operation():
    failed = {"provisioningState": "Failed", "statusMessage": {"error": {"code": "Nope"}}}
    client, _ = _arm(
        [
            FakeResponse(201, {}),
            FakeResponse(200, {"properties": {"provisioningState": "Failed"}}),
            FakeResponse(200, {"value": [{"properties": failed}]}),
        ]
    )
    with pytest.raises(AzureError, match="Nope"):
        client.deploy("rg", "d", {}, {})
