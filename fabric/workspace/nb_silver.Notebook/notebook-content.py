# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {}
# META }

# MARKDOWN ********************

# # Silver: the same rows, typed
#
# One table per dataset, same rows as bronze (duplicates included), every
# column cast to its real type. This is the only thing silver does. Business
# rules, surrogate keys, SCD2 and the data-quality exceptions belong to the
# warehouse (`wh_intus`), built in T-SQL from these tables. That split is the
# point of this layer: Spark does the typing once, the warehouse does the
# modelling, and neither re-does the other's job.
#
# **No silent loss.** With Spark's default (non-ANSI) casts, a value that
# does not parse becomes NULL without an error, and a decimal with too many
# places is rounded. Both are checked: a non-null source value must give a
# non-null typed value, and every decimal must survive the cast exactly. Any
# loss fails the notebook, naming the column and count.
#
# Decimal scales follow the extract as written: the generator pads
# `bonus_target_pct`, `storage_gb` and `cost_usd` to six places (`0.500000`).
# The significant digits fit the warehouse's narrower types (checked against
# the full extract), but silver keeps the written scale so the cast is
# lossless by construction rather than by inspection of today's data.
#
# `SILVER_SCHEMA` is checked against the generator's record types by
# `fabric/tests/test_silver_schema.py`, so it cannot drift from the extracts.

# CELL ********************

import time
from functools import reduce

import sempy.fabric as fabric
from pyspark.sql import functions as F

LAKEHOUSE = "lh_intus"
workspace = notebookutils.runtime.context["currentWorkspaceName"]  # noqa: F821 - Fabric built-in
ROOT = f"abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE}.Lakehouse"

SILVER_SCHEMA = {
    "hr_employee_history": [
        ("employee_id", "string"),
        ("valid_from", "date"),
        ("valid_to", "date"),
        ("first_name", "string"),
        ("last_name", "string"),
        ("work_email", "string"),
        ("region", "string"),
        ("location", "string"),
        ("department_code", "string"),
        ("department_name", "string"),
        ("job_level", "bigint"),
        ("job_title", "string"),
        ("manager_id", "string"),
        ("employment_type", "string"),
        ("change_reason", "string"),
        ("hire_date", "date"),
        ("termination_date", "date"),
        ("termination_reason", "string"),
    ],
    "hr_compensation": [
        ("compensation_id", "string"),
        ("employee_id", "string"),
        ("effective_from", "date"),
        ("effective_to", "date"),
        ("pay_grade", "string"),
        ("annual_salary_usd", "bigint"),
        ("bonus_target_pct", "decimal(9,6)"),
        ("equity_units", "bigint"),
        ("currency", "string"),
        ("change_reason", "string"),
    ],
    "hr_performance_review": [
        ("review_id", "string"),
        ("employee_id", "string"),
        ("review_period", "string"),
        ("reviewer_id", "string"),
        ("rating", "bigint"),
        ("rating_label", "string"),
        ("promotion_recommended", "boolean"),
        ("submitted_date", "date"),
    ],
    "crm_account": [
        ("account_id", "string"),
        ("account_name", "string"),
        ("region", "string"),
        ("segment", "string"),
        ("industry", "string"),
        ("created_date", "date"),
        ("owner_employee_id", "string"),
        ("status", "string"),
        ("churn_date", "date"),
    ],
    "crm_subscription": [
        ("subscription_id", "string"),
        ("account_id", "string"),
        ("product_code", "string"),
        ("product_name", "string"),
        ("start_date", "date"),
        ("end_date", "date"),
        ("seats", "bigint"),
        ("arr_usd", "bigint"),
        ("billing_frequency", "string"),
    ],
    "crm_opportunity": [
        ("opportunity_id", "string"),
        ("account_id", "string"),
        ("owner_employee_id", "string"),
        ("product_code", "string"),
        ("opportunity_type", "string"),
        ("created_date", "date"),
        ("close_date", "date"),
        ("stage", "string"),
        ("amount_usd", "bigint"),
        ("probability_pct", "bigint"),
        ("is_won", "boolean"),
    ],
    "crm_invoice": [
        ("invoice_id", "string"),
        ("account_id", "string"),
        ("subscription_id", "string"),
        ("issue_date", "date"),
        ("due_date", "date"),
        ("paid_date", "date"),
        ("amount_usd", "bigint"),
        ("currency", "string"),
        ("status", "string"),
    ],
    "fin_budget": [
        ("budget_id", "string"),
        ("fiscal_period", "string"),
        ("fiscal_year", "bigint"),
        ("fiscal_quarter", "bigint"),
        ("cost_center", "string"),
        ("department_code", "string"),
        ("gl_account", "string"),
        ("gl_account_name", "string"),
        ("budget_usd", "bigint"),
        ("approved_by", "string"),
        ("approved_date", "date"),
    ],
    "fin_actual": [
        ("actual_id", "string"),
        ("fiscal_period", "string"),
        ("posting_date", "date"),
        ("cost_center", "string"),
        ("department_code", "string"),
        ("gl_account", "string"),
        ("gl_account_name", "string"),
        ("amount_usd", "decimal(14,2)"),
        ("vendor", "string"),
        ("description", "string"),
        ("posted_by", "string"),
    ],
    "usage_daily": [
        ("usage_date", "date"),
        ("account_id", "string"),
        ("product_code", "string"),
        ("active_users", "bigint"),
        ("sessions", "bigint"),
        ("api_calls", "bigint"),
        ("storage_gb", "decimal(12,6)"),
        ("avg_latency_ms", "bigint"),
        ("error_count", "bigint"),
    ],
    "ai_usage_event": [
        ("event_id", "string"),
        ("event_ts", "timestamp"),
        ("employee_id", "string"),
        ("department_code", "string"),
        ("region", "string"),
        ("model", "string"),
        ("feature", "string"),
        ("prompt_tokens", "bigint"),
        ("completion_tokens", "bigint"),
        ("cost_usd", "decimal(14,6)"),
        ("latency_ms", "bigint"),
        ("flagged_by_policy", "boolean"),
    ],
    "sec_access_event": [
        ("event_id", "string"),
        ("event_ts", "timestamp"),
        ("employee_id", "string"),
        ("department_code", "string"),
        ("system", "string"),
        ("action", "string"),
        ("resource", "string"),
        ("source_ip", "string"),
        ("source_country", "string"),
        ("result", "string"),
        ("mfa_used", "boolean"),
    ],
}

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# CELL ********************


def lost(column: str, spark_type: str):
    """True where the cast to `spark_type` lost information from the string."""
    source = F.col(column)
    typed = source.cast(spark_type)
    dropped = source.isNotNull() & typed.isNull()
    if spark_type.startswith("decimal"):
        # Rounded: the typed value differs from the widest exact reading.
        return dropped | (typed != source.cast("decimal(38,18)"))
    return dropped


failures = []
for dataset, columns in SILVER_SCHEMA.items():
    bronze = spark.read.format("delta").load(f"{ROOT}/Tables/bronze/{dataset}")  # noqa: F821
    expected = [name for name, _ in columns]
    if bronze.columns != expected:
        raise ValueError(f"{dataset}: bronze columns {bronze.columns} != silver {expected}")

    loss_counts = bronze.select(
        [F.sum(lost(name, kind).cast("int")).alias(name) for name, kind in columns]
    ).first()
    losses = {name: loss_counts[name] for name in expected if loss_counts[name]}
    if losses:
        failures.append((dataset, losses))
        continue

    typed = bronze.select([F.col(name).cast(kind).alias(name) for name, kind in columns])
    typed.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(
        f"{ROOT}/Tables/silver/{dataset}"
    )
    rows = spark.read.format("delta").load(f"{ROOT}/Tables/silver/{dataset}").count()  # noqa: F821
    print(f"{dataset:24} rows={rows:>9,} columns={len(columns)}")

if failures:
    raise ValueError(f"casts lost information: {failures}")
total = reduce(lambda a, b: a + b, (len(c) for c in SILVER_SCHEMA.values()))
print(f"silver: {len(SILVER_SCHEMA)} tables, {total} columns, no cast loss")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# MARKDOWN ********************

# ## Visible to SQL, not just written
#
# The warehouse build reads these tables through the lakehouse's SQL analytics
# endpoint, which discovers Spark's writes lazily (it once listed 1 of 12
# fresh silver tables). In the pipeline, `warehouse.usp_build` runs straight
# after this notebook, so silver forces the sync itself before it finishes:
# its contract is "typed, written, and visible to SQL". Called through
# `sempy`'s REST client, which signs in as whoever runs the notebook.

# CELL ********************

rest = fabric.FabricRestClient()
workspace_id = notebookutils.runtime.context["currentWorkspaceId"]  # noqa: F821 - Fabric built-in


def fabric_call(method: str, path: str, **kwargs):
    response = getattr(rest, method)(path, **kwargs)
    if response.status_code >= 400:
        status = response.status_code
        raise RuntimeError(f"{method.upper()} {path} -> {status}: {response.text[:300]}")
    return response


lakehouses = fabric_call("get", f"v1/workspaces/{workspace_id}/lakehouses").json()["value"]
lakehouse_id = next(item["id"] for item in lakehouses if item["displayName"] == LAKEHOUSE)
properties = fabric_call("get", f"v1/workspaces/{workspace_id}/lakehouses/{lakehouse_id}").json()
endpoint_id = properties["properties"]["sqlEndpointProperties"]["id"]

response = fabric_call(
    "post", f"v1/workspaces/{workspace_id}/sqlEndpoints/{endpoint_id}/refreshMetadata", json={}
)
if response.status_code == 202:  # long-running: wait for the operation, then read its result
    operation_id = response.headers["x-ms-operation-id"]
    while True:
        time.sleep(int(response.headers.get("Retry-After", "5")))
        state = fabric_call("get", f"v1/operations/{operation_id}").json()
        if state["status"] == "Succeeded":
            break
        if state["status"] in {"Failed", "Undefined"}:
            raise RuntimeError(f"refreshMetadata {state['status']}: {state.get('error')}")
    tables = fabric_call("get", f"v1/operations/{operation_id}/result").json()["value"]
else:
    tables = response.json()["value"]

failed = [t for t in tables if t.get("status") == "Failure"]
if failed:
    raise RuntimeError(f"SQL endpoint could not sync: {failed}")
print(f"SQL endpoint synced: {len(tables)} table(s) checked, none failed")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
