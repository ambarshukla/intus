"""The warehouse T-SQL, checked statically: structure, drift, and the runner.

Nothing here connects to Fabric. The live proof (19/19 data-quality rules,
7/7 views equal to Postgres) is `intus-fabric wh-dq-score` and `parity`,
recorded in docs/BUILD_LOG.md; these tests keep the files that proof ran
against from drifting afterwards.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from intus_fabric.warehouse import (
    SQL_DIR,
    SqlFile,
    WarehouseError,
    migrations,
    pending_migrations,
    programmable_objects,
    split_batches,
)
from intus_lakehouse.gold import parse_sql_file as parse_views
from intus_lakehouse.silver import parse_sql_file as parse_tables

REPO = Path(__file__).resolve().parents[2]
POSTGRES_SQL = REPO / "warehouse" / "sql"
PROCEDURES = SQL_DIR / "procedures"


# ------------------------------------------------------------ the runner


def test_split_batches_on_go_lines_only():
    sql = "CREATE SCHEMA a;\nGO\n-- only a comment\ngo  \nSELECT 'GO' AS word;\nGOTO_label:\n"
    assert split_batches(sql) == ["CREATE SCHEMA a;", "SELECT 'GO' AS word;\nGOTO_label:"]


def test_every_procedure_and_view_starts_its_own_batch():
    """CREATE PROCEDURE/FUNCTION/VIEW must open a batch, or the server refuses it."""
    for sql_file in programmable_objects():
        for batch in sql_file.batches():
            code = [
                line
                for line in batch.splitlines()
                if line.strip() and not line.lstrip().startswith("--")
            ]
            creates = [line for line in code if re.match(r"CREATE OR ALTER ", line)]
            assert len(creates) == 1, f"{sql_file.name}: one CREATE OR ALTER per batch"
            assert code[0].startswith("CREATE OR ALTER "), (
                f"{sql_file.name}: batch starts {code[0]}"
            )


def test_migrations_are_numbered_in_order():
    assert [m.name for m in migrations()] == ["001_schemas", "002_dimensions", "003_facts"]


def test_procedures_run_functions_first_and_the_build_last():
    names = [f.name for f in programmable_objects()]
    assert names[0] == "000_functions"
    assert names[-2:] == ["990_build", "reporting"]


def _sql_file(tmp_path: Path, name: str, text: str) -> SqlFile:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return SqlFile(path, name.split("_")[0], text)


def test_pending_skips_applied_and_returns_the_rest(tmp_path):
    first = _sql_file(tmp_path, "001_a.sql", "CREATE SCHEMA a;")
    second = _sql_file(tmp_path, "002_b.sql", "CREATE SCHEMA b;")
    assert pending_migrations({"001": first.checksum}, [first, second]) == [second]


def test_an_edited_migration_is_refused(tmp_path):
    first = _sql_file(tmp_path, "001_a.sql", "CREATE SCHEMA a;")
    with pytest.raises(WarehouseError, match="changed after it was applied"):
        pending_migrations({"001": "0" * 64}, [first])


def test_a_vanished_migration_is_refused(tmp_path):
    first = _sql_file(tmp_path, "001_a.sql", "CREATE SCHEMA a;")
    with pytest.raises(WarehouseError, match="missing from disk"):
        pending_migrations({"001": first.checksum, "002": "0" * 64}, [first])


def test_checksum_ignores_line_endings(tmp_path):
    unix = _sql_file(tmp_path, "001_a.sql", "CREATE SCHEMA a;\nGO\n")
    windows = _sql_file(tmp_path, "001_b.sql", "CREATE SCHEMA a;\r\nGO\r\n")
    assert unix.checksum == windows.checksum


# ------------------------------------------------- drift against Postgres


def _postgres_tables() -> dict[str, list[str]]:
    tables = parse_tables(POSTGRES_SQL / "003_warehouse_dimensions.sql")
    tables.update(parse_tables(POSTGRES_SQL / "004_warehouse_facts.sql"))
    return tables


def _fabric_tables() -> dict[str, list[str]]:
    tables: dict[str, list[str]] = {}
    for migration in migrations():
        tables.update(parse_tables(migration.path))
    tables.pop("schema_migration")  # the runner's own bookkeeping, Fabric only
    return tables


def test_fabric_has_exactly_the_postgres_tables():
    assert sorted(_fabric_tables()) == sorted(_postgres_tables())


@pytest.mark.parametrize("table", sorted(_postgres_tables()))
def test_table_columns_match_postgres_in_order(table):
    assert _fabric_tables()[table] == _postgres_tables()[table]


def _postgres_views() -> dict[str, list[str]]:
    views = parse_views(POSTGRES_SQL / "005_reporting_views.sql")
    views.update(parse_views(POSTGRES_SQL / "006_pipeline_tiebreak.sql"))
    return views


def test_views_match_postgres_names_and_columns():
    fabric = parse_views(SQL_DIR / "views" / "reporting.sql")
    postgres = _postgres_views()
    assert sorted(fabric) == sorted(postgres)
    for name, columns in postgres.items():
        assert fabric[name] == columns, name


def test_views_have_no_order_by_and_no_integer_average():
    """T-SQL refuses ORDER BY in a view, and AVG(int) silently truncates."""
    text = (SQL_DIR / "views" / "reporting.sql").read_text(encoding="utf-8")
    code = "\n".join(line.split("--", 1)[0] for line in text.splitlines())
    assert not re.search(r"\)\s*\n\s*ORDER BY", code)
    for argument in re.findall(r"AVG\(([^)]*\))", code):
        assert argument.startswith("CAST("), f"AVG without a decimal cast: AVG({argument}"


# ------------------------------------------------------ build completeness


def test_usp_build_runs_every_transform_procedure_in_order():
    defined = sorted(
        re.search(r"PROCEDURE warehouse\.(usp_\d+_\w+)", path.read_text(encoding="utf-8")).group(1)
        for path in PROCEDURES.glob("[0-9]*.sql")
        if re.match(r"\d+_(dim|fact)_", path.name)
    )
    build = (PROCEDURES / "990_build.sql").read_text(encoding="utf-8")
    called = re.findall(r"EXEC warehouse\.(usp_\d+_\w+)", build)
    assert called == sorted(defined, key=lambda name: int(name.split("_")[1]))
    assert "EXEC warehouse.usp_assert_invariants" in build


def test_every_dq_rule_matches_postgres():
    """Same rule codes, datasets, severities and dispositions as the Postgres transforms."""
    pattern = re.compile(
        r"'(\w+)',\s*'([A-Z_]+)',\s*'(error|warning)',\s*'(rejected|repaired|flagged)'"
    )
    fabric = {
        match
        for path in PROCEDURES.glob("*.sql")
        for match in pattern.findall(path.read_text(encoding="utf-8"))
    }
    postgres = {
        match
        for path in (REPO / "warehouse" / "transform").glob("*.sql")
        for match in pattern.findall(path.read_text(encoding="utf-8"))
    }
    assert len(postgres) == 19
    assert fabric == postgres


def test_invariant_check_covers_every_declared_foreign_key():
    declared = set(
        re.findall(
            r"ALTER TABLE warehouse\.(fact_\w+) ADD CONSTRAINT \w+ FOREIGN KEY \((\w+)\)",
            (SQL_DIR / "migrations" / "003_facts.sql").read_text(encoding="utf-8"),
        )
    )
    checks = (PROCEDURES / "900_assert_invariants.sql").read_text(encoding="utf-8")
    asserted = set(re.findall(r"SELECT '(fact_\w+)\.(\w+_key)', COUNT", checks))
    assert len(declared) == 33
    assert asserted == declared


# ------------------------------- duplicated reference data (D-010 pattern)


def test_ai_pricing_matches_the_generator():
    from intus_gen.domains.ai_usage import MODELS

    sql = (PROCEDURES / "120_fact_ai_usage.sql").read_text(encoding="utf-8")
    found = {
        name: (float(input_rate), float(output_rate))
        for name, input_rate, output_rate in re.findall(
            r"\('([\w-]+)',\s*([\d.]+),\s*([\d.]+)\)", sql
        )
    }
    assert found == {m.name: (m.input_usd_per_1k, m.output_usd_per_1k) for m in MODELS}


def test_region_lookup_matches_the_generator():
    from intus_gen.domains.access import _COUNTRY_BY_REGION

    sql = (PROCEDURES / "130_fact_access_event.sql").read_text(encoding="utf-8")
    found = dict(re.findall(r"\('([A-Z]{2})', '(\w+)'\)", sql))
    expected = {
        country: region for region, countries in _COUNTRY_BY_REGION.items() for country in countries
    }
    assert found == expected
