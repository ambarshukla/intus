"""The item folders are well-formed before anything is sent to Fabric."""

from __future__ import annotations

import ast
import base64
import json
import re

import pytest

from intus_fabric.deploy import WORKSPACE_DIR, ItemFolder, item_folders
from intus_fabric.notebooks import HEADER, notebook_source

NOTEBOOKS = ["nb_bronze", "nb_silver"]


def test_expected_items_are_present():
    found = {(f.display_name, f.type) for f in item_folders()}
    assert found == {
        ("lh_intus", "Lakehouse"),
        ("mi_intus_crm", "MirroredDatabase"),
        ("nb_bronze", "Notebook"),
        ("nb_silver", "Notebook"),
        ("pl_intus_build", "DataPipeline"),
        ("sm_intus", "SemanticModel"),
    }


def test_logical_ids_are_unique():
    ids = [
        json.loads((f.path / ".platform").read_text(encoding="utf-8"))["config"]["logicalId"]
        for f in item_folders()
    ]
    assert len(set(ids)) == len(ids)


def test_folder_name_must_match_platform_metadata(tmp_path):
    folder = tmp_path / "wrong_name.Notebook"
    folder.mkdir()
    (folder / ".platform").write_text(
        json.dumps({"metadata": {"type": "Notebook", "displayName": "nb_x"}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match=r"\.platform says nb_x\.Notebook"):
        item_folders(tmp_path)


def test_parts_round_trip_every_file():
    folder = next(f for f in item_folders() if f.display_name == "nb_silver")
    parts = {p["path"]: base64.b64decode(p["payload"]) for p in ItemFolder.parts(folder)}
    assert set(parts) == {".platform", "notebook-content.py"}
    assert parts["notebook-content.py"] == (folder.path / "notebook-content.py").read_bytes()


@pytest.mark.parametrize("name", NOTEBOOKS)
def test_notebook_is_fabric_git_format_and_valid_python(name):
    source = notebook_source(name)
    assert source.startswith(HEADER)
    ast.parse(source)
    # Every code cell carries its own language metadata block.
    assert source.count("# CELL ****") == source.count('"language": "python"')


@pytest.mark.parametrize("name", NOTEBOOKS)
def test_notebook_is_portable_across_workspaces(name):
    """No attached default lakehouse and no ids: the same file runs in dev or prod."""
    source = notebook_source(name)
    assert '"dependencies": {}' in source
    guid = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
    assert not guid.search(source)
    assert "intus-dev" not in source


def test_workspace_dir_is_the_repo_folder():
    assert WORKSPACE_DIR.name == "workspace"
    assert WORKSPACE_DIR.parent.name == "fabric"
