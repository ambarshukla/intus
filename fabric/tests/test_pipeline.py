"""The build pipeline's definition, and the reference resolution that deploys it."""

from __future__ import annotations

import base64
import json
import re
from itertools import pairwise

import pytest

from intus_fabric.api import Item
from intus_fabric.deploy import (
    WORKSPACE_DIR,
    UnresolvedReferenceError,
    deploy,
    item_folders,
    references,
    resolve_references,
)

PIPELINE_DIR = WORKSPACE_DIR / "pl_intus_build.DataPipeline"
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _pipeline() -> dict:
    return json.loads((PIPELINE_DIR / "pipeline-content.json").read_text(encoding="utf-8"))


def test_pipeline_runs_bronze_silver_then_the_warehouse_build():
    activities = _pipeline()["properties"]["activities"]
    assert [a["name"] for a in activities] == ["nb_bronze", "nb_silver", "usp_build"]
    assert activities[0]["dependsOn"] == []
    for before, after in pairwise(activities):
        assert after["dependsOn"] == [
            {"activity": before["name"], "dependencyConditions": ["Succeeded"]}
        ]
    assert activities[2]["typeProperties"]["storedProcedureName"] == "[warehouse].[usp_build]"


def test_pipeline_has_no_retries():
    """A retried build would hide a failure the invariant check meant to surface."""
    assert all(a["policy"]["retry"] == 0 for a in _pipeline()["properties"]["activities"])


def test_pipeline_names_items_only_through_references():
    text = (PIPELINE_DIR / "pipeline-content.json").read_text(encoding="utf-8")
    assert not GUID.search(text)
    assert references(text) == {
        "workspace.id",
        "Notebook:nb_bronze",
        "Notebook:nb_silver",
        "Warehouse:wh_intus",
        "Warehouse:wh_intus.endpoint",
    }


def test_every_notebook_the_pipeline_runs_is_in_the_repo():
    notebooks = {f.display_name for f in item_folders() if f.type == "Notebook"}
    text = (PIPELINE_DIR / "pipeline-content.json").read_text(encoding="utf-8")
    named = {ref.split(":", 1)[1] for ref in references(text) if ref.startswith("Notebook:")}
    assert named <= notebooks


def test_resolve_replaces_every_reference():
    values = {"workspace.id": "w1", "Notebook:nb": "n1"}
    assert resolve_references('{"a": "{{workspace.id}}", "b": "{{Notebook:nb}}"}', values.get) == (
        '{"a": "w1", "b": "n1"}'
    )


def test_unresolved_reference_stops_the_deploy():
    with pytest.raises(UnresolvedReferenceError, match="Warehouse:missing"):
        resolve_references("{{Warehouse:missing}}", {}.get)


class FakeClient:
    """Records deploy calls; every referenced item exists with a fixed id."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.payloads: dict[str, dict[str, bytes]] = {}

    def ensure_lakehouse(self, workspace_id, name):
        self.calls.append(("Lakehouse", name))
        return f"id-{name}"

    def upsert_item(self, workspace_id, name, item_type, parts):
        self.calls.append((item_type, name))
        self.payloads[name] = {p["path"]: base64.b64decode(p["payload"]) for p in parts}
        return f"id-{name}"

    def find_item(self, workspace_id, name, item_type):
        return Item(f"id-{name}", name, item_type)

    def warehouse_server(self, workspace_id, warehouse_id):
        return "x.datawarehouse.fabric.microsoft.com"


def test_deploy_orders_items_and_resolves_pipeline_references():
    client = FakeClient()
    deploy(client, "w1")
    types = [item_type for item_type, _ in client.calls]
    assert types == sorted(types, key=["Lakehouse", "Notebook", "DataPipeline"].index)
    content = client.payloads["pl_intus_build"]["pipeline-content.json"].decode()
    assert "{{" not in content
    assert '"notebookId": "id-nb_bronze"' in content
    assert '"endpoint": "x.datawarehouse.fabric.microsoft.com"' in content
    # Notebook bytes go up unchanged: they carry no references.
    source = (WORKSPACE_DIR / "nb_silver.Notebook" / "notebook-content.py").read_bytes()
    assert client.payloads["nb_silver"]["notebook-content.py"] == source
