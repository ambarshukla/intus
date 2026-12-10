"""The Direct Lake semantic model `sm_intus`: refresh it, query it in DAX, and
check its measures against the warehouse's reporting views.

Two Power BI REST calls (the semantic model is a Power BI dataset underneath,
so these live on api.powerbi.com, not the Fabric API):

- **refresh** (`POST .../datasets/{id}/refreshes`). For a Direct Lake model
  this is *framing*: the model records which version of each Delta table to
  read. No data is copied, so it takes seconds. After a warehouse build the
  model keeps showing the previous version until it is framed again.
- **executeQueries** (`POST .../datasets/{id}/executeQueries`) runs a DAX
  query and returns rows as JSON, keyed `table[column]` or `[name]`.

Parity (D-044): each `PARITY` entry pairs a reporting view's columns with a
DAX query that should produce the same rows from the model's tables and
measures. The comparison reuses the tested `compare_view` from the lakehouse
package, so "equal" means what it means everywhere else in this project.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import requests

from intus_fabric import auth

POWERBI = "https://api.powerbi.com/v1.0/myorg"
POWERBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"
SEMANTIC_MODEL = "sm_intus"

_MIDNIGHT = re.compile(r"^(\d{4}-\d{2}-\d{2})T00:00:00(?:\.0+)?$")
_KEY = re.compile(r"^(?:[^\[]*)\[(.+)\]$")


class SemanticModelError(RuntimeError):
    """A Power BI call, refresh or DAX query that did not succeed."""


@dataclass(frozen=True)
class ParityQuery:
    view: str
    columns: tuple[str, ...]
    dax: str


#: Views whose rows the model reproduces exactly: grouped measures, no window
#: functions (the views' ranks, shares and moving averages stay in SQL).
PARITY: tuple[ParityQuery, ...] = (
    ParityQuery(
        "rpt_ai_cost_by_department",
        ("fiscal_period", "department_code", "department_name", "request_count", "total_cost_usd"),
        """
        EVALUATE
        SUMMARIZECOLUMNS(
            dim_date[fiscal_period],
            dim_department[department_code],
            dim_department[department_name],
            KEEPFILTERS(
                FILTER(ALL(dim_department[department_key]), dim_department[department_key] <> -1)
            ),
            "request_count", [AI Requests],
            "total_cost_usd", [AI Cost USD]
        )
        """,
    ),
    ParityQuery(
        "rpt_product_usage_trend",
        ("full_date", "product_code", "product_name", "active_users", "sessions"),
        """
        EVALUATE
        SUMMARIZECOLUMNS(
            dim_date[full_date],
            dim_product[product_code],
            dim_product[product_name],
            "active_users", [Active Users],
            "sessions", [Session Count]
        )
        """,
    ),
)


def column_name(key: str) -> str:
    """`dim_date[full_date]` or `[request_count]` → `full_date` / `request_count`."""
    match = _KEY.match(key)
    return match.group(1) if match else key


def from_dax(value: Any) -> Any:
    """DAX returns dates as midnight timestamps in ISO text; a date is a date."""
    if isinstance(value, str):
        match = _MIDNIGHT.match(value)
        if match:
            return date.fromisoformat(match.group(1))
    return value


def rows_from_result(
    result: dict[str, Any], columns: tuple[str, ...]
) -> tuple[tuple[Any, ...], ...]:
    """executeQueries' first table as tuples in `columns` order."""
    rows = result["results"][0]["tables"][0].get("rows", [])
    out = []
    for row in rows:
        by_name = {column_name(key): from_dax(value) for key, value in row.items()}
        missing = set(columns) - set(by_name)
        if missing:
            raise SemanticModelError(f"DAX result lacks columns {sorted(missing)}")
        out.append(tuple(by_name[name] for name in columns))
    return tuple(out)


class PowerBIClient:
    def __init__(
        self,
        token_provider: Callable[[], str] = lambda: auth.token(POWERBI_SCOPE),
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token_provider
        self._session = session or requests.Session()
        self._sleep = sleep

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        response = self._session.request(
            method,
            POWERBI + path,
            headers={"Authorization": f"Bearer {self._token()}"},
            timeout=300,
            **kwargs,
        )
        if response.status_code >= 400:
            raise SemanticModelError(
                f"{method} {path} -> {response.status_code}: {response.text[:600]}"
            )
        return response

    def refresh(self, workspace_id: str, dataset_id: str, timeout: float = 600) -> dict:
        """Frame the model on the latest Delta versions and wait for the result."""
        base = f"/groups/{workspace_id}/datasets/{dataset_id}/refreshes"
        self._request("POST", base, json={"type": "full"})
        waited = 0.0
        while waited < timeout:
            self._sleep(5)
            waited += 5
            latest = self._request("GET", f"{base}?$top=1").json()["value"][0]
            if latest["status"] == "Completed":
                return latest
            if latest["status"] in {"Failed", "Disabled", "Cancelled"}:
                detail = latest.get("serviceExceptionJson", "")
                raise SemanticModelError(f"refresh {latest['status']}: {detail}")
        raise SemanticModelError(f"refresh still running after {timeout:.0f}s")

    def execute(self, workspace_id: str, dataset_id: str, dax: str) -> dict[str, Any]:
        body = {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}}
        result = self._request(
            "POST", f"/groups/{workspace_id}/datasets/{dataset_id}/executeQueries", json=body
        ).json()
        error = result["results"][0].get("error")
        if error:
            raise SemanticModelError(f"DAX error: {error}")
        return result

    def query(
        self, workspace_id: str, dataset_id: str, parity: ParityQuery
    ) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...]]:
        result = self.execute(workspace_id, dataset_id, parity.dax)
        return parity.columns, rows_from_result(result, parity.columns)


def view_rows(connection, parity: ParityQuery) -> tuple[tuple[str, ...], tuple[tuple, ...]]:
    """The same columns from the warehouse view (allow-listed names only)."""
    from intus_fabric.warehouse import REPORTING_VIEWS

    if parity.view not in REPORTING_VIEWS:
        raise SemanticModelError(f"not a reporting view: {parity.view}")
    cursor = connection.cursor()
    cursor.execute(f"SELECT {', '.join(parity.columns)} FROM reporting.{parity.view}")
    return parity.columns, tuple(tuple(row) for row in cursor.fetchall())
