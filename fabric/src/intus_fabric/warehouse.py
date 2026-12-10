"""Deploy and build the Fabric Warehouse `wh_intus` over its SQL endpoint.

The T-SQL under `fabric/warehouse/` is the artefact; this module applies it.
Two kinds of file, handled differently on purpose (as `warehouse/` does for
Postgres):

- **Migrations** (`migrations/NNN_*.sql`) create tables. Each is applied once,
  in its own transaction, and recorded in `warehouse.schema_migration` with a
  SHA-256 of its text. Editing an applied migration is refused, not skipped:
  the fix for a wrong migration is a new one.
- **Programmable objects** (`procedures/*.sql`, `views/*.sql`) are
  `CREATE OR ALTER` and re-applied on every deploy, so the warehouse always
  runs the procedures and views in the checkout.

Files are split into batches on `GO` lines, the convention every T-SQL client
uses: `CREATE PROCEDURE`, `CREATE VIEW` and `CREATE SCHEMA` must each begin a
batch.

Connections use pyodbc with an Entra ID access token (ODBC Driver 18's
`SQL_COPT_SS_ACCESS_TOKEN` attribute), from the same sign-in as the REST calls.
pyodbc is imported lazily, so the rest of the package and its tests do not
need an ODBC driver manager installed.
"""

from __future__ import annotations

import hashlib
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from intus_fabric import auth

WAREHOUSE = "wh_intus"
SQL_DIR = Path(__file__).resolve().parents[2] / "warehouse"

#: ODBC Driver 18's connection attribute for an Entra ID access token.
SQL_COPT_SS_ACCESS_TOKEN = 1256

_GO = re.compile(r"^\s*GO\s*$", re.IGNORECASE | re.MULTILINE)
_NUMBERED = re.compile(r"^(\d+)_([a-z0-9_]+)\.sql$")


class WarehouseError(RuntimeError):
    """A SQL file is malformed, or applying it would be unsafe."""


@dataclass(frozen=True)
class SqlFile:
    path: Path
    version: str
    text: str

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def checksum(self) -> str:
        # Line endings normalised, so a Windows checkout and a Linux one
        # agree on whether a migration changed.
        return hashlib.sha256(self.text.replace("\r\n", "\n").encode("utf-8")).hexdigest()

    def batches(self) -> list[str]:
        return split_batches(self.text)


def _has_code(batch: str) -> bool:
    return any(line.strip() and not line.strip().startswith("--") for line in batch.splitlines())


def split_batches(sql: str) -> list[str]:
    """Split T-SQL on GO lines, dropping batches that are only comments."""
    return [batch.strip() for batch in _GO.split(sql) if _has_code(batch)]


def _numbered(folder: Path) -> list[SqlFile]:
    files = []
    for path in folder.glob("*.sql"):
        match = _NUMBERED.match(path.name)
        if not match:
            raise WarehouseError(f"{path.name}: expected NNN_name.sql")
        files.append(SqlFile(path, match.group(1), path.read_text(encoding="utf-8")))
    files.sort(key=lambda f: int(f.version))
    versions = [f.version for f in files]
    if len(set(versions)) != len(versions):
        raise WarehouseError(f"{folder.name}: duplicate version numbers in {versions}")
    return files


def migrations(root: Path = SQL_DIR) -> list[SqlFile]:
    return _numbered(root / "migrations")


def programmable_objects(root: Path = SQL_DIR) -> list[SqlFile]:
    """Procedures in numeric order (functions first, usp_build last), then views."""
    views = [
        SqlFile(path, path.stem, path.read_text(encoding="utf-8"))
        for path in sorted((root / "views").glob("*.sql"))
    ]
    return _numbered(root / "procedures") + views


# ----------------------------------------------------------------- connection


def connect(server: str, database: str = WAREHOUSE, token: Callable[[str], str] = auth.token):
    """A pyodbc connection to a Fabric SQL endpoint, signed in with a token."""
    import pyodbc  # lazy: see the module docstring

    raw = token(auth.SQL_SCOPE).encode("utf-16-le")
    attrs = {SQL_COPT_SS_ACCESS_TOKEN: struct.pack(f"<I{len(raw)}s", len(raw), raw)}
    return pyodbc.connect(
        f"Driver={{ODBC Driver 18 for SQL Server}};Server={server},1433;"
        f"Database={database};Encrypt=yes;TrustServerCertificate=no",
        attrs_before=attrs,
        autocommit=True,
    )


def _drain(cursor) -> list[tuple[Any, ...]]:
    """Every row of the last result set, stepping past row-count messages."""
    rows: list[tuple[Any, ...]] = []
    while True:
        if cursor.description:
            rows = [tuple(row) for row in cursor.fetchall()]
        if not cursor.nextset():
            return rows


# --------------------------------------------------------------------- deploy


def _execute(cursor, sql_file: SqlFile, batch: str) -> None:
    """Run one batch, naming the file and the batch's first line if it fails."""
    try:
        cursor.execute(batch)
        while cursor.nextset():
            pass
    except Exception as error:  # pyodbc.Error, imported lazily
        first_line = next(line for line in batch.splitlines() if _has_code(line))
        raise WarehouseError(f"{sql_file.path.name} at {first_line.strip()!r}: {error}") from error


def applied_migrations(connection) -> dict[str, str]:
    cursor = connection.cursor()
    cursor.execute("SELECT OBJECT_ID('warehouse.schema_migration')")
    if cursor.fetchone()[0] is None:
        return {}
    cursor.execute("SELECT version, checksum FROM warehouse.schema_migration")
    return {version: checksum for version, checksum in cursor.fetchall()}


def pending_migrations(applied: dict[str, str], on_disk: list[SqlFile]) -> list[SqlFile]:
    """Migrations still to apply; refuses an edited or vanished one."""
    by_version = {f.version: f for f in on_disk}
    unknown = sorted(set(applied) - set(by_version))
    if unknown:
        raise WarehouseError(f"applied migrations missing from disk: {unknown}")
    for version, checksum in applied.items():
        if by_version[version].checksum != checksum:
            raise WarehouseError(
                f"migration {by_version[version].name} changed after it was applied; "
                "write a new migration instead"
            )
    return [f for f in on_disk if f.version not in applied]


def deploy(connection, root: Path = SQL_DIR) -> list[str]:
    """Apply pending migrations, then every procedure and view. Returns what ran."""
    done = []
    for migration in pending_migrations(applied_migrations(connection), migrations(root)):
        connection.autocommit = False
        try:
            cursor = connection.cursor()
            for batch in migration.batches():
                _execute(cursor, migration, batch)
            cursor.execute(
                "INSERT INTO warehouse.schema_migration (version, name, checksum, applied_at) "
                "VALUES (?, ?, ?, SYSUTCDATETIME())",
                migration.version,
                migration.name,
                migration.checksum,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.autocommit = True
        done.append(f"migration {migration.name}")

    cursor = connection.cursor()
    for sql_file in programmable_objects(root):
        for batch in sql_file.batches():
            _execute(cursor, sql_file, batch)
        done.append(sql_file.name)
    return done


# ---------------------------------------------------------------------- build


@dataclass(frozen=True)
class BuildResult:
    run_id: int
    exceptions: int


def build(
    connection,
    source_seed: int | None = None,
    source_scale: str | None = None,
    source_as_of: date | None = None,
) -> BuildResult:
    """Run warehouse.usp_build: the whole star schema in one transaction."""
    cursor = connection.cursor()
    cursor.execute(
        "EXEC warehouse.usp_build @source_seed = ?, @source_scale = ?, @source_as_of = ?",
        source_seed,
        source_scale,
        source_as_of,
    )
    rows = _drain(cursor)
    if not rows:
        raise WarehouseError("usp_build returned no result")
    run_id, exceptions = rows[0]
    return BuildResult(int(run_id), int(exceptions))


def latest_run_id(connection) -> int | None:
    cursor = connection.cursor()
    cursor.execute("SELECT MAX(run_id) FROM warehouse.transform_run WHERE status = 'succeeded'")
    value = cursor.fetchone()[0]
    return int(value) if value is not None else None


def detected_exceptions(connection, run_id: int) -> dict[tuple[str, str], set[str]]:
    """(rule_code, dataset) -> target keys, for scoring against the manifest."""
    cursor = connection.cursor()
    cursor.execute(
        "SELECT rule_code, dataset, target_key FROM warehouse.dq_exception WHERE run_id = ?",
        run_id,
    )
    detected: dict[tuple[str, str], set[str]] = {}
    for rule_code, dataset, target_key in cursor.fetchall():
        detected.setdefault((rule_code, dataset), set()).add(target_key)
    return detected


REPORTING_VIEWS = (
    "rpt_headcount_trend",
    "rpt_attrition_by_department",
    "rpt_sales_pipeline_by_rep",
    "rpt_revenue_trend",
    "rpt_product_usage_trend",
    "rpt_ai_cost_by_department",
    "rpt_budget_variance",
)


def fetch_view(connection, view: str) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...]]:
    """Every row of one reporting view, for parity against Postgres."""
    if view not in REPORTING_VIEWS:
        raise WarehouseError(f"not a known reporting view: {view}")
    cursor = connection.cursor()
    cursor.execute(f"SELECT * FROM reporting.{view}")  # allow-listed above
    columns = tuple(column[0] for column in cursor.description)
    return columns, tuple(tuple(row) for row in cursor.fetchall())
