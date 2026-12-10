"""Deploy the item definitions under `fabric/workspace/` to a Fabric workspace.

`fabric/workspace/` uses the folder layout Fabric's own Git integration
writes (`<name>.<Type>/` holding `.platform` plus the item's definition
files), so the same folder can later be synced by Git integration or
deployed by `fabric-cicd` without being reshaped. Until then this module is
the deployer: it reads each item folder and creates or updates the item
through the REST API.

Lakehouses are created through their own endpoint instead of a definition,
because schema support (`bronze`/`silver` as real schemas) is a creation-time
option that the generic item definition does not carry. A lakehouse's
`shortcuts.metadata.json` (the file Git integration writes for its OneLake
shortcuts) is applied through the shortcuts API, each shortcut created or
replaced in place.

**References between items (D-041).** A pipeline's definition must name the
notebooks and warehouse it runs by id, and ids differ in every workspace. The
files in the repo therefore say `{{Notebook:nb_bronze}}`,
`{{Warehouse:wh_intus}}`, `{{Warehouse:wh_intus.endpoint}}`,
`{{Connection:<name>}}` (a tenant-level connection by display name),
`{{Connection:<name>.location}}` (its target's `https://host`) or
`{{workspace.id}}`, and the deployer substitutes the target workspace's
values. A reference that does not resolve stops the deploy. Items are
deployed lakehouses first, then notebooks, then pipelines, so that every id a
pipeline refers to exists by the time it is deployed.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from intus_fabric.api import FabricClient

WORKSPACE_DIR = Path(__file__).resolve().parents[2] / "workspace"

#: Deploy order by item type; anything not listed goes last.
DEPLOY_ORDER = {
    "Lakehouse": 0,
    "MirroredDatabase": 1,
    "Notebook": 2,
    "SemanticModel": 3,
    "DataPipeline": 4,
}

#: Definition files whose `{{...}}` references are resolved (TMDL: a semantic model).
TEXT_WITH_REFERENCES = {".json", ".py", ".tmdl"}

_REFERENCE = re.compile(r"\{\{([^{}]+)\}\}")


class UnresolvedReferenceError(ValueError):
    """An item definition names something the target workspace does not have."""


def references(text: str) -> set[str]:
    return set(_REFERENCE.findall(text))


def resolve_references(text: str, lookup: Callable[[str], str | None]) -> str:
    """Replace every `{{reference}}` with `lookup(reference)`; refuse any that resolve to None."""
    missing = sorted(ref for ref in references(text) if lookup(ref) is None)
    if missing:
        raise UnresolvedReferenceError(f"cannot resolve {missing} in the target workspace")
    return _REFERENCE.sub(lambda match: str(lookup(match.group(1))), text)


@dataclass(frozen=True)
class ItemFolder:
    path: Path
    display_name: str
    type: str

    def parts(self, lookup: Callable[[str], str | None] | None = None) -> list[dict[str, str]]:
        """Every file in the folder as an inline base64 definition part.

        With `lookup`, `{{...}}` references in text files are resolved first.
        """
        parts = []
        for file in sorted(self.path.rglob("*")):
            if not file.is_file():
                continue
            payload = file.read_bytes()
            if lookup is not None and file.suffix in TEXT_WITH_REFERENCES:
                payload = resolve_references(payload.decode("utf-8"), lookup).encode("utf-8")
            parts.append(
                {
                    "path": file.relative_to(self.path).as_posix(),
                    "payload": base64.b64encode(payload).decode("ascii"),
                    "payloadType": "InlineBase64",
                }
            )
        return parts


def item_folders(root: Path = WORKSPACE_DIR) -> list[ItemFolder]:
    folders = []
    for platform_file in sorted(root.glob("*/.platform")):
        metadata = json.loads(platform_file.read_text(encoding="utf-8"))["metadata"]
        folder = platform_file.parent
        expected = f"{metadata['displayName']}.{metadata['type']}"
        if folder.name != expected:
            raise ValueError(f"{folder.name}: .platform says {expected}")
        folders.append(ItemFolder(folder, metadata["displayName"], metadata["type"]))
    return folders


def workspace_lookup(client: FabricClient, workspace_id: str) -> Callable[[str], str | None]:
    """Resolves `workspace.id`, `<Type>:<name>`, `Warehouse:<name>.endpoint`
    and `Connection:<name>[.location]`."""
    cache: dict[str, str | None] = {}

    def lookup(reference: str) -> str | None:
        if reference not in cache:
            cache[reference] = _resolve(client, workspace_id, reference)
        return cache[reference]

    return lookup


def _resolve(client: FabricClient, workspace_id: str, reference: str) -> str | None:
    if reference == "workspace.id":
        return workspace_id
    item_type, _, name = reference.partition(":")
    name, _, attribute = name.partition(".")
    if item_type == "Connection":
        return _resolve_connection(client, name, attribute)
    item = client.find_item(workspace_id, name, item_type)
    if item is None:
        return None
    if not attribute:
        return item.id
    if item_type == "Warehouse" and attribute == "endpoint":
        return client.warehouse_server(workspace_id, item.id)
    return None


def _resolve_connection(client: FabricClient, name: str, attribute: str) -> str | None:
    for connection in client.connections():
        if connection["displayName"] != name:
            continue
        if not attribute:
            return connection["id"]
        if attribute == "location":
            target = urlsplit(connection["connectionDetails"]["path"])
            return f"{target.scheme}://{target.netloc}"
    return None


def shortcut_requests(shortcuts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Git integration's shortcut records as bodies for the create-shortcut API.

    The file says `"path": "/Files/landing"` and `"target": {"type": "AdlsGen2",
    "adlsGen2": {...}}`; the API wants the path without the leading slash and
    the target keyed by its type alone.
    """
    requests_ = []
    for shortcut in shortcuts:
        target = {k: v for k, v in shortcut["target"].items() if k != "type"}
        requests_.append(
            {"path": shortcut["path"].lstrip("/"), "name": shortcut["name"], "target": target}
        )
    return requests_


def apply_shortcuts(
    client: FabricClient,
    workspace_id: str,
    item_id: str,
    folder: ItemFolder,
    lookup: Callable[[str], str | None],
) -> list[str]:
    file = folder.path / "shortcuts.metadata.json"
    if not file.is_file():
        return []
    shortcuts = json.loads(resolve_references(file.read_text(encoding="utf-8"), lookup))
    created = []
    for body in shortcut_requests(shortcuts):
        client.upsert_shortcut(workspace_id, item_id, body)
        created.append(f"{body['path']}/{body['name']}")
    return created


def deploy(client: FabricClient, workspace_id: str, root: Path = WORKSPACE_DIR) -> dict[str, str]:
    """Create or update every item, in dependency order."""
    deployed: dict[str, str] = {}
    lookup = workspace_lookup(client, workspace_id)
    for folder in sorted(item_folders(root), key=lambda f: DEPLOY_ORDER.get(f.type, 99)):
        if folder.type == "Lakehouse":
            item_id = client.ensure_lakehouse(workspace_id, folder.display_name)
            for path in apply_shortcuts(client, workspace_id, item_id, folder, lookup):
                deployed[f"{folder.display_name}.Lakehouse/{path}"] = "shortcut"
        else:
            item_id = client.upsert_item(
                workspace_id, folder.display_name, folder.type, folder.parts(lookup)
            )
            if folder.type == "MirroredDatabase":
                client.start_mirroring(workspace_id, item_id)
        deployed[f"{folder.display_name}.{folder.type}"] = item_id
    return deployed
