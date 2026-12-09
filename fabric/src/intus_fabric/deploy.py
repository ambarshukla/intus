"""Deploy the item definitions under `fabric/workspace/` to a Fabric workspace.

`fabric/workspace/` uses the folder layout Fabric's own Git integration
writes (`<name>.<Type>/` holding `.platform` plus the item's definition
files), so the same folder can later be synced by Git integration or
deployed by `fabric-cicd` without being reshaped. Until then this module is
the deployer: it reads each item folder and creates or updates the item
through the REST API.

Lakehouses are created through their own endpoint instead of a definition,
because schema support (`bronze`/`silver` as real schemas) is a creation-time
option that the generic item definition does not carry.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path

from intus_fabric.api import FabricClient

WORKSPACE_DIR = Path(__file__).resolve().parents[2] / "workspace"


@dataclass(frozen=True)
class ItemFolder:
    path: Path
    display_name: str
    type: str

    def parts(self) -> list[dict[str, str]]:
        """Every file in the folder as an inline base64 definition part."""
        return [
            {
                "path": file.relative_to(self.path).as_posix(),
                "payload": base64.b64encode(file.read_bytes()).decode("ascii"),
                "payloadType": "InlineBase64",
            }
            for file in sorted(self.path.rglob("*"))
            if file.is_file()
        ]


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


def deploy(client: FabricClient, workspace_id: str, root: Path = WORKSPACE_DIR) -> dict[str, str]:
    """Create or update every item; lakehouses first, since notebooks use them."""
    deployed: dict[str, str] = {}
    folders = item_folders(root)
    for folder in sorted(folders, key=lambda f: f.type != "Lakehouse"):
        if folder.type == "Lakehouse":
            item_id = client.ensure_lakehouse(workspace_id, folder.display_name)
        else:
            item_id = client.upsert_item(
                workspace_id, folder.display_name, folder.type, folder.parts()
            )
        deployed[f"{folder.display_name}.{folder.type}"] = item_id
    return deployed
