"""Static reading of the Fabric notebook sources under `fabric/workspace/`.

Fabric's Git format for a notebook (`notebook-content.py`) is a valid Python
file: cells are separated by `# CELL ****` markers and metadata lives in
`# META` comment lines. That makes the notebooks checkable without Fabric:
they parse with `ast`, and literal constants such as `SILVER_SCHEMA` can be
read out of them with `ast.literal_eval`, never executed.
"""

from __future__ import annotations

import ast
from pathlib import Path

from intus_fabric.deploy import WORKSPACE_DIR

HEADER = "# Fabric notebook source"


def notebook_source(name: str, root: Path = WORKSPACE_DIR) -> str:
    return (root / f"{name}.Notebook" / "notebook-content.py").read_text(encoding="utf-8")


def literal(source: str, variable: str) -> object:
    """The value of a module-level `variable = <literal>` assignment."""
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == variable
        ):
            return ast.literal_eval(node.value)
    raise KeyError(f"no top-level assignment to {variable}")


def silver_schema(root: Path = WORKSPACE_DIR) -> dict[str, list[tuple[str, str]]]:
    value = literal(notebook_source("nb_silver", root), "SILVER_SCHEMA")
    assert isinstance(value, dict)
    return {dataset: [tuple(column) for column in columns] for dataset, columns in value.items()}
