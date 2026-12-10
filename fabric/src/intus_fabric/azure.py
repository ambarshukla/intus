"""Deploy `infra/azure/main.bicep` through the Azure Resource Manager (ARM) REST API.

The Bicep file is compiled to an ARM template (JSON) by the Bicep compiler
(`az bicep build`), then sent to ARM directly with the same browser sign-in
the rest of this tool uses: the Azure CLI's public client id is
pre-authorised for ARM too, so no `az login` and no second token cache.

A deployment is two ARM calls, both long-running:

- **what-if** (`.../deployments/{name}/whatIf`) answers "what would change"
  without changing anything; `azure-deploy --what-if` prints it.
- **deploy** (`PUT .../deployments/{name}`) applies the template in
  Incremental mode: resources in the template are created or updated to
  match, anything else in the resource group is left alone. It is idempotent;
  rerunning an unchanged template changes nothing.

The template's outputs (storage account, endpoints) are read back from the
deployment record, so nothing about the deployed resources is stored locally.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from intus_fabric import auth

ARM = "https://management.azure.com"
TEMPLATE = Path(__file__).resolve().parents[3] / "infra" / "azure" / "main.bicep"
RESOURCE_GROUP = "rg-intus"
DEPLOYMENT = "intus-ring"
LOCATION = "uksouth"
#: Resource providers the template uses; a new subscription has them unregistered.
PROVIDERS = (
    "Microsoft.Storage",
    "Microsoft.Sql",
    "Microsoft.OperationalInsights",
    "Microsoft.Insights",
)
API = {
    "subscriptions": "2022-12-01",
    "providers": "2021-04-01",
    "resourcegroups": "2021-04-01",
    "deployments": "2024-03-01",
}
#: Where the Azure CLI's Windows installer puts it, for shells without it on PATH.
_WINDOWS_AZ = Path(r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd")


class AzureError(RuntimeError):
    """An ARM call or deployment that did not succeed."""


def token_claims(access_token: str) -> dict[str, Any]:
    """The (unverified) claims of a JWT: who the token says it was issued to.

    Used only to read the signed-in user's own object id and sign-in name;
    ARM verifies the token itself on every call.
    """
    payload = access_token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def compile_bicep(path: Path = TEMPLATE) -> dict[str, Any]:
    """The ARM template JSON for a Bicep file, via `az bicep build --stdout`."""
    az = shutil.which("az") or (str(_WINDOWS_AZ) if _WINDOWS_AZ.exists() else None)
    if not az:
        raise AzureError("the Azure CLI (az) is needed to compile Bicep: install it first")
    result = subprocess.run(
        [az, "bicep", "build", "--file", str(path), "--stdout"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AzureError(f"bicep build failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def parameters(values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """ARM's parameter envelope: `{"name": {"value": ...}}`."""
    return {name: {"value": value} for name, value in values.items()}


class ArmClient:
    def __init__(
        self,
        token_provider: Callable[[], str] = lambda: auth.token(auth.ARM_SCOPE),
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        subscription_id: str | None = None,
    ) -> None:
        self._token = token_provider
        self._session = session or requests.Session()
        self._sleep = sleep
        self._subscription = subscription_id or os.environ.get("INTUS_AZURE_SUBSCRIPTION")

    # ------------------------------------------------------------------ HTTP

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        url = url if url.startswith("https://") else ARM + url
        for _attempt in range(8):
            response = self._session.request(
                method,
                url,
                headers={"Authorization": f"Bearer {self._token()}"},
                timeout=120,
                **kwargs,
            )
            if response.status_code != 429:
                break
            self._sleep(float(response.headers.get("Retry-After", "10")))
        if response.status_code >= 400:
            raise AzureError(f"{method} {url} -> {response.status_code}: {response.text[:800]}")
        return response

    def _wait_async(self, response: requests.Response) -> requests.Response:
        """Follow ARM's 202 + `Location` pattern until the final result arrives."""
        while response.status_code == 202 and "Location" in response.headers:
            self._sleep(float(response.headers.get("Retry-After", "5")))
            response = self._request("GET", response.headers["Location"])
        return response

    # ------------------------------------------------------------- resources

    def subscription_id(self) -> str:
        """$INTUS_AZURE_SUBSCRIPTION, or the signed-in user's only enabled subscription."""
        if self._subscription:
            return self._subscription
        enabled = [
            s["subscriptionId"]
            for s in self._request(
                "GET", f"/subscriptions?api-version={API['subscriptions']}"
            ).json()["value"]
            if s["state"] == "Enabled"
        ]
        if len(enabled) != 1:
            raise AzureError(
                f"{len(enabled)} enabled subscriptions: set INTUS_AZURE_SUBSCRIPTION to choose"
            )
        self._subscription = enabled[0]
        return self._subscription

    def _sub(self, path: str) -> str:
        return f"/subscriptions/{self.subscription_id()}{path}"

    def register_providers(self, namespaces: tuple[str, ...] = PROVIDERS) -> list[str]:
        """Register each resource provider that is not yet; returns those it registered."""
        registered = []
        for namespace in namespaces:
            url = self._sub(f"/providers/{namespace}?api-version={API['providers']}")
            if self._request("GET", url).json()["registrationState"] == "Registered":
                continue
            self._request(
                "POST",
                self._sub(f"/providers/{namespace}/register?api-version={API['providers']}"),
            )
            for _attempt in range(60):
                if self._request("GET", url).json()["registrationState"] == "Registered":
                    break
                self._sleep(5)
            else:
                raise AzureError(f"{namespace} did not finish registering")
            registered.append(namespace)
        return registered

    def ensure_resource_group(self, name: str, location: str) -> None:
        self._request(
            "PUT",
            self._sub(f"/resourcegroups/{name}?api-version={API['resourcegroups']}"),
            json={"location": location, "tags": {"project": "intus"}},
        )

    def _deployment_url(self, resource_group: str, name: str, action: str = "") -> str:
        return self._sub(
            f"/resourcegroups/{resource_group}/providers/Microsoft.Resources"
            f"/deployments/{name}{action}?api-version={API['deployments']}"
        )

    def what_if(
        self, resource_group: str, name: str, template: dict, params: dict
    ) -> list[dict[str, Any]]:
        """The changes the deployment would make, without making them."""
        body = {"properties": {"mode": "Incremental", "template": template, "parameters": params}}
        response = self._wait_async(
            self._request("POST", self._deployment_url(resource_group, name, "/whatIf"), json=body)
        )
        result = response.json()
        if result.get("status") == "Failed":
            raise AzureError(f"what-if failed: {json.dumps(result.get('error'))[:800]}")
        return result.get("properties", result).get("changes", [])

    def deploy(
        self, resource_group: str, name: str, template: dict, params: dict, poll: float = 10
    ) -> dict[str, Any]:
        """Apply the template (Incremental) and wait; returns its outputs as plain values."""
        body = {"properties": {"mode": "Incremental", "template": template, "parameters": params}}
        url = self._deployment_url(resource_group, name)
        self._request("PUT", url, json=body)
        while True:
            properties = self._request("GET", url).json()["properties"]
            state = properties["provisioningState"]
            if state == "Succeeded":
                return {k: v["value"] for k, v in properties.get("outputs", {}).items()}
            if state in {"Failed", "Canceled"}:
                detail = self._failure_detail(resource_group, name)
                raise AzureError(f"deployment {state}: {detail}")
            self._sleep(poll)

    def _failure_detail(self, resource_group: str, name: str) -> str:
        operations = self._request(
            "GET", self._deployment_url(resource_group, name, "/operations")
        ).json()
        messages = [
            json.dumps(op["properties"].get("statusMessage"))[:400]
            for op in operations.get("value", [])
            if op["properties"].get("provisioningState") == "Failed"
        ]
        return "; ".join(messages) or "no failed operation reported"

    def outputs(self, resource_group: str = RESOURCE_GROUP, name: str = DEPLOYMENT) -> dict:
        """The last successful deployment's outputs."""
        properties = self._request("GET", self._deployment_url(resource_group, name)).json()[
            "properties"
        ]
        if properties["provisioningState"] != "Succeeded":
            raise AzureError(f"deployment {name} is {properties['provisioningState']}")
        return {k: v["value"] for k, v in properties.get("outputs", {}).items()}


def format_changes(changes: list[dict[str, Any]]) -> list[str]:
    """One line per resource: its change type and short id (`type/name`)."""
    lines = []
    for change in changes:
        resource = change["resourceId"].split("/providers/")[-1]
        lines.append(f"  {change['changeType']:<10} {resource}")
    return lines
