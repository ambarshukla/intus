"""Load the CRM datasets into the Azure SQL database Fabric mirrors.

`fabric/azure_sql/crm.sql` (re)creates the four `crm.*` tables; each is then
filled from its CSV with batched parameterised inserts (`fast_executemany`),
and its row count checked against the generator's manifest. The CSV values
arrive as strings; empty means NULL, `true`/`false` become `bit`, and SQL
Server parses ISO dates and integers itself, so a malformed value fails the
load loudly instead of being coerced.

`grant_workspace_identity` creates the database user Fabric mirroring signs
in as. It is created from the identity's application id (`WITH SID = ...,
TYPE = E`) rather than `FROM EXTERNAL PROVIDER`, which would need the SQL
server to look the name up in Microsoft Graph, a directory permission the
server's identity does not have and does not need for anything else.
"""

from __future__ import annotations

import csv
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from intus_fabric.onelake import read_manifest
from intus_fabric.warehouse import split_batches

SQL_DIR = Path(__file__).resolve().parents[2] / "azure_sql"
SCHEMA = "crm"
#: The datasets that live in the CRM database rather than the landed files.
CRM_DATASETS = ("crm_account", "crm_subscription", "crm_opportunity", "crm_invoice")
#: Permissions Fabric mirroring documents for the identity it connects as.
MIRRORING_GRANTS = (
    "SELECT",
    "ALTER ANY EXTERNAL MIRROR",
    "VIEW DATABASE PERFORMANCE STATE",
    "VIEW DATABASE SECURITY STATE",
)
BATCH_ROWS = 5000


class CrmLoadError(RuntimeError):
    """The CRM database does not match the extract after loading."""


def schema_sql() -> str:
    return (SQL_DIR / "crm.sql").read_text(encoding="utf-8")


def to_sql_value(value: str) -> Any:
    """A CSV field as a parameter: empty is NULL, booleans become bits."""
    if value == "":
        return None
    if value in {"true", "false"}:
        return value == "true"
    return value


def read_rows(path: Path) -> tuple[list[str], list[tuple[Any, ...]]]:
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        return header, [tuple(to_sql_value(v) for v in row) for row in reader]


def insert_sql(table: str, columns: list[str]) -> str:
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    return f"INSERT INTO {SCHEMA}.{table} ({names}) VALUES ({marks})"


def create_tables(connection) -> None:
    cursor = connection.cursor()
    for batch in split_batches(schema_sql()):
        cursor.execute(batch)
        while cursor.nextset():
            pass


def load(connection, extract: Path, log: Callable[[str], None] = print) -> dict[str, int]:
    """Recreate the CRM tables and load them from `extract`; returns rows per table."""
    expected = {f.dataset: f for f in read_manifest(extract) if f.dataset in CRM_DATASETS}
    missing = set(CRM_DATASETS) - set(expected)
    if missing:
        raise CrmLoadError(f"extract has no {sorted(missing)}")
    create_tables(connection)
    loaded: dict[str, int] = {}
    cursor = connection.cursor()
    cursor.fast_executemany = True
    for table in CRM_DATASETS:
        columns, rows = read_rows(extract / expected[table].path)
        statement = insert_sql(table, columns)
        for start in range(0, len(rows), BATCH_ROWS):
            cursor.executemany(statement, rows[start : start + BATCH_ROWS])
        count = cursor.execute(f"SELECT COUNT_BIG(*) FROM {SCHEMA}.{table}").fetchone()[0]
        wanted = expected[table].rows
        if count != wanted:
            raise CrmLoadError(f"{table}: {count} rows loaded, manifest says {wanted}")
        loaded[table] = count
        log(f"  {table:<18} {count:>7,} rows")
    return loaded


def principal_sid(application_id: str) -> str:
    """The SID of an Entra application in SQL: its application id's bytes, as hex."""
    return "0x" + uuid.UUID(application_id).bytes_le.hex().upper()


def grant_workspace_identity_sql(user: str, application_id: str) -> list[str]:
    quoted = user.replace("]", "]]")
    return [
        f"IF DATABASE_PRINCIPAL_ID(N'{user}') IS NULL "
        f"CREATE USER [{quoted}] WITH SID = {principal_sid(application_id)}, TYPE = E",
        *(f"GRANT {permission} TO [{quoted}]" for permission in MIRRORING_GRANTS),
    ]


def grant_workspace_identity(connection, user: str, application_id: str) -> None:
    cursor = connection.cursor()
    for statement in grant_workspace_identity_sql(user, application_id):
        cursor.execute(statement)
