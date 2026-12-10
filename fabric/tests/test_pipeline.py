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
    shortcut_requests,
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

    def connections(self):
        return [
            {
                "id": "c1",
                "displayName": "intus-adls-landing",
                "connectionDetails": {"path": "https://acct.dfs.core.windows.net/landing"},
            },
            {
                "id": "c2",
                "displayName": "intus-crm-sql",
                "connectionDetails": {"path": "srv.database.windows.net;sqldb-intus-crm"},
            },
        ]

    def start_mirroring(self, workspace_id, item_id):
        self.calls.append(("StartMirroring", item_id))

    def upsert_shortcut(self, workspace_id, item_id, body):
        self.calls.append(("Shortcut", f"{body['path']}/{body['name']}"))
        self.shortcuts = [*getattr(self, "shortcuts", []), body]
        return body


def test_deploy_orders_items_and_resolves_pipeline_references():
    client = FakeClient()
    deploy(client, "w1")
    order = ["Lakehouse", "MirroredDatabase", "Notebook", "DataPipeline"]
    types = [item_type for item_type, _ in client.calls if item_type in order]
    assert types == sorted(types, key=order.index)
    content = client.payloads["pl_intus_build"]["pipeline-content.json"].decode()
    assert "{{" not in content
    assert '"notebookId": "id-nb_bronze"' in content
    assert '"endpoint": "x.datawarehouse.fabric.microsoft.com"' in content
    # Notebook bytes go up unchanged: they carry no references.
    source = (WORKSPACE_DIR / "nb_silver.Notebook" / "notebook-content.py").read_bytes()
    assert client.payloads["nb_silver"]["notebook-content.py"] == source


SHORTCUTS = WORKSPACE_DIR / "lh_intus.Lakehouse" / "shortcuts.metadata.json"


def test_landing_shortcut_points_at_the_adls_raw_folder_by_reference():
    text = SHORTCUTS.read_text(encoding="utf-8")
    assert not GUID.search(text)
    assert "core.windows.net" not in text  # the account comes from the connection
    (shortcut,) = json.loads(text)
    assert (shortcut["path"], shortcut["name"]) == ("/Files/landing", "raw")
    assert shortcut["target"]["adlsGen2"]["subpath"] == "/landing/raw"


def test_shortcut_file_becomes_api_bodies():
    (body,) = shortcut_requests(json.loads(SHORTCUTS.read_text(encoding="utf-8")))
    assert body["path"] == "Files/landing"
    assert set(body["target"]) == {"adlsGen2"}


def test_deploy_creates_the_shortcut_with_resolved_connection():
    client = FakeClient()
    deployed = deploy(client, "w1")
    assert deployed["lh_intus.Lakehouse/Files/landing/raw"] == "shortcut"
    (body,) = client.shortcuts
    assert body["target"]["adlsGen2"]["connectionId"] == "c1"
    assert body["target"]["adlsGen2"]["location"] == "https://acct.dfs.core.windows.net"
    # The lakehouse exists before its shortcut is created.
    assert client.calls.index(("Lakehouse", "lh_intus")) < client.calls.index(
        ("Shortcut", "Files/landing/raw")
    )


MIRROR_DIR = WORKSPACE_DIR / "mi_intus_crm.MirroredDatabase"


def test_mirror_names_its_connection_by_reference_and_mirrors_every_table():
    text = (MIRROR_DIR / "mirroring.json").read_text(encoding="utf-8")
    assert not GUID.search(text)
    properties = json.loads(text)["properties"]
    assert properties["source"]["typeProperties"]["connection"] == "{{Connection:intus-crm-sql}}"
    # Found live: "MirroredDatabase" is refused as the target type.
    assert properties["target"]["type"] == "MountedRelationalDatabase"
    # No table list: every table in the database is mirrored, new ones included.
    assert "mountedTables" not in properties


def test_mirror_is_deployed_resolved_then_started_before_notebooks_read_it():
    client = FakeClient()
    deploy(client, "w1")
    definition = json.loads(client.payloads["mi_intus_crm"]["mirroring.json"])
    assert definition["properties"]["source"]["typeProperties"]["connection"] == "c2"
    started = client.calls.index(("StartMirroring", "id-mi_intus_crm"))
    assert started < client.calls.index(("Notebook", "nb_bronze"))


def test_bronze_reads_exactly_the_crm_datasets_from_the_mirror():
    from intus_fabric.crm import CRM_DATASETS

    source = (WORKSPACE_DIR / "nb_bronze.Notebook" / "notebook-content.py").read_text("utf-8")
    assert "mi_intus_crm.MirroredDatabase" in source
    assert all(f'"{name}"' in source for name in CRM_DATASETS)
