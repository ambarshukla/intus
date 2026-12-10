"""The CRM database: its DDL keeps the seeded defects representable, and the
loader turns CSV text into the right SQL parameters."""

from __future__ import annotations

import re
import uuid

import pytest

from intus_fabric.crm import (
    CRM_DATASETS,
    MIRRORING_GRANTS,
    grant_workspace_identity_sql,
    insert_sql,
    principal_sid,
    read_rows,
    schema_sql,
    to_sql_value,
)
from intus_fabric.warehouse import split_batches
from intus_gen.domains import crm as generator


def _columns(table: str) -> list[str]:
    body = re.search(rf"CREATE TABLE crm\.{table} \((.*?)\n\);", schema_sql(), re.S).group(1)
    return [line.split()[0] for line in body.strip().splitlines()]


@pytest.mark.parametrize("dataset", generator.DATASETS, ids=lambda d: d.name)
def test_tables_match_the_generators_columns_in_order(dataset):
    assert _columns(dataset.name) == [c.name for c in dataset.columns]


def test_every_crm_dataset_has_a_table_and_nothing_else_does():
    assert set(re.findall(r"CREATE TABLE crm\.(\w+)", schema_sql())) == set(CRM_DATASETS)
    assert {d.name for d in generator.DATASETS} == set(CRM_DATASETS)


def test_no_keys_so_the_seeded_duplicates_and_orphans_can_land():
    ddl = "\n".join(split_batches(schema_sql())).upper()
    ddl = re.sub(r"--[^\n]*", "", ddl)  # the header comment explains why, in words
    assert "PRIMARY KEY" not in ddl
    assert "FOREIGN KEY" not in ddl
    assert "UNIQUE" not in ddl


def test_schema_is_rerunnable():
    batches = split_batches(schema_sql())
    creates = [b for b in batches if "CREATE TABLE" in b]
    assert all("DROP TABLE IF EXISTS" in b for b in creates)
    assert "IF SCHEMA_ID('crm') IS NULL" in batches[0]


@pytest.mark.parametrize(
    ("text", "value"),
    [("", None), ("true", True), ("false", False), ("2026-01-02", "2026-01-02"), ("-700", "-700")],
)
def test_csv_text_becomes_a_parameter(text, value):
    assert to_sql_value(text) == value


def test_rows_are_read_with_rfc4180_quoting(tmp_path):
    path = tmp_path / "t.csv"
    path.write_text('a,b\n"x, ""y""",\n', encoding="utf-8")
    assert read_rows(path) == (["a", "b"], [('x, "y"', None)])


def test_insert_names_columns_and_uses_placeholders():
    assert insert_sql("crm_x", ["a", "b"]) == "INSERT INTO crm.crm_x (a, b) VALUES (?, ?)"


def test_sid_is_the_application_ids_bytes_as_sql_server_casts_them():
    app = "12345678-9abc-4def-8000-0123456789ab"
    # CAST(CAST(app AS uniqueidentifier) AS varbinary(16)): first three groups little-endian.
    assert principal_sid(app) == "0x" + uuid.UUID(app).bytes_le.hex().upper()
    assert principal_sid(app).startswith("0x78563412BC9AEF4D")


def test_workspace_identity_gets_exactly_the_mirroring_permissions():
    statements = grant_workspace_identity_sql("ws]x", "12345678-9abc-4def-8000-0123456789ab")
    assert "CREATE USER [ws]]x] WITH SID = 0x" in statements[0]
    assert statements[0].endswith("TYPE = E")
    assert [s.removesuffix(" TO [ws]]x]") for s in statements[1:]] == [
        f"GRANT {p}" for p in MIRRORING_GRANTS
    ]
