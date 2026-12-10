"""The Direct Lake semantic model's TMDL, and the Power BI client that checks it."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from fakes import FakeResponse, FakeSession
from intus_fabric.deploy import WORKSPACE_DIR, references
from intus_fabric.semantic import (
    PARITY,
    PowerBIClient,
    SemanticModelError,
    column_name,
    from_dax,
    rows_from_result,
)
from intus_fabric.warehouse import REPORTING_VIEWS

MODEL = WORKSPACE_DIR / "sm_intus.SemanticModel"
TABLES = MODEL / "definition" / "tables"
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
MIGRATIONS = Path(__file__).resolve().parents[1] / "warehouse" / "migrations"


def _tmdl(name: str) -> str:
    return (TABLES / f"{name}.tmdl").read_text(encoding="utf-8")


def _table_names() -> list[str]:
    return sorted(path.stem for path in TABLES.glob("*.tmdl"))


def _columns(text: str) -> list[str]:
    return re.findall(r"^\tcolumn (\w+)$", text, re.M)


def _measures(text: str) -> list[str]:
    return re.findall(r"^\tmeasure '([^']+)'", text, re.M)


def _warehouse_columns(table: str) -> set[str]:
    ddl = "\n".join(p.read_text(encoding="utf-8") for p in MIGRATIONS.glob("*.sql"))
    body = re.search(rf"CREATE TABLE warehouse\.{table} \((.*?)\n\);", ddl, re.S).group(1)
    return {line.split()[0] for line in body.strip().splitlines() if not line.strip()[0].isupper()}


def test_every_table_is_direct_lake_on_the_warehouse():
    for name in _table_names():
        text = _tmdl(name)
        assert "\t\tmode: directLake" in text
        assert f"\t\t\tentityName: {name}" in text
        assert "\t\t\tschemaName: warehouse" in text
        assert "\t\t\texpressionSource: DatabaseQuery" in text


def test_model_refuses_to_fall_back_to_directquery():
    model = (MODEL / "definition" / "model.tmdl").read_text(encoding="utf-8")
    assert "directLakeBehavior: directLakeOnly" in model
    assert sorted(re.findall(r"^ref table (\w+)$", model, re.M)) == _table_names()


@pytest.mark.parametrize("name", _table_names())
def test_columns_exist_in_the_warehouse_table(name):
    assert set(_columns(_tmdl(name))) <= _warehouse_columns(name)


@pytest.mark.parametrize("name", _table_names())
def test_no_measure_shares_a_name_with_a_column(name):
    """Model names are case-insensitive: 'Sessions' beside `sessions` fails the import."""
    text = _tmdl(name)
    columns = {c.lower() for c in _columns(text)}
    assert not {m.lower() for m in _measures(text)} & columns


def test_relationships_join_existing_columns_many_to_one():
    text = (MODEL / "definition" / "relationships.tmdl").read_text(encoding="utf-8")
    pairs = re.findall(r"fromColumn: (\w+)\.(\w+)\n\ttoColumn: (\w+)\.(\w+)", text)
    assert len(pairs) == 4
    for from_table, from_column, to_table, to_column in pairs:
        assert from_table.startswith("fact_")
        assert to_table.startswith("dim_")
        assert from_column in _columns(_tmdl(from_table))
        assert to_column in _columns(_tmdl(to_table))


def test_warehouse_is_named_by_reference_not_id():
    text = (MODEL / "definition" / "expressions.tmdl").read_text(encoding="utf-8")
    assert not GUID.search(text)
    assert references(text) == {"Warehouse:wh_intus.endpoint", "Warehouse:wh_intus"}


def test_parity_queries_use_only_defined_measures_and_known_views():
    measures = {m for name in _table_names() for m in _measures(_tmdl(name))}
    for parity in PARITY:
        assert parity.view in REPORTING_VIEWS
        assert set(re.findall(r"\[([A-Z][^\]]*)\]", parity.dax)) <= measures


def test_dax_keys_and_dates_are_normalised():
    assert column_name("dim_date[full_date]") == "full_date"
    assert column_name("[request_count]") == "request_count"
    assert from_dax("2026-01-31T00:00:00") == date(2026, 1, 31)
    assert from_dax("FY26-P01") == "FY26-P01"


def test_rows_follow_the_requested_column_order():
    result = {"results": [{"tables": [{"rows": [{"[b]": 2, "t[a]": 1}]}]}]}
    assert rows_from_result(result, ("a", "b")) == ((1, 2),)
    with pytest.raises(SemanticModelError, match="lacks"):
        rows_from_result(result, ("a", "c"))


def _client(responses):
    session = FakeSession(responses)
    return PowerBIClient(lambda: "t", session, lambda _s: None), session


def test_refresh_waits_for_completion():
    client, session = _client(
        [
            FakeResponse(202, {}),
            FakeResponse(200, {"value": [{"status": "Unknown"}]}),
            FakeResponse(200, {"value": [{"status": "Completed"}]}),
        ]
    )
    assert client.refresh("w1", "d1")["status"] == "Completed"
    assert session.calls[0][2]["json"] == {"type": "full"}


def test_failed_refresh_is_raised():
    client, _ = _client(
        [FakeResponse(202, {}), FakeResponse(200, {"value": [{"status": "Failed"}]})]
    )
    with pytest.raises(SemanticModelError, match="Failed"):
        client.refresh("w1", "d1")


def test_dax_error_inside_a_200_is_raised():
    client, _ = _client([FakeResponse(200, {"results": [{"error": {"code": "x"}}]})])
    with pytest.raises(SemanticModelError, match="DAX error"):
        client.execute("w1", "d1", "EVALUATE x")
