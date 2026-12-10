# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {}
# META }

# MARKDOWN ********************

# # Bronze: the landed extracts, exactly as delivered
#
# Fabric's counterpart of `warehouse/sql/002_staging.sql` (Postgres) and
# `lakehouse/sql/10_bronze.sql` (Databricks), with the same design: every
# column lands as a string, so a malformed value becomes something silver can
# reject with a reason instead of a row this load refuses to parse. No keys,
# no constraints: two seeded defects are duplicate rows, and the point is to
# detect them downstream, not make them unrepresentable here.
#
# Two sources. The CRM datasets come from the CRM database (Azure SQL),
# mirrored into OneLake as `mi_intus_crm` (D-043); their typed columns are
# cast back to strings here, so bronze looks the same whichever system
# delivered a dataset. Everything else comes from `Files/landing/raw/`, a
# shortcut to the ADLS landing container (D-042). One Delta table per dataset
# under `Tables/bronze/`, replaced wholesale, so a rerun is idempotent. Every
# table's row count must equal the generator's manifest, or the notebook fails.
#
# Paths are built from the running workspace's name, not a default lakehouse
# attached to the notebook: the same notebook then runs unchanged in any
# workspace that has a lakehouse called `lh_intus`.

# CELL ********************

import json

from pyspark.sql import functions as F

LAKEHOUSE = "lh_intus"
workspace = notebookutils.runtime.context["currentWorkspaceName"]  # noqa: F821 - Fabric built-in
ROOT = f"abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE}.Lakehouse"
LANDING = f"{ROOT}/Files/landing/raw"
MIRROR = f"abfss://{workspace}@onelake.dfs.fabric.microsoft.com/mi_intus_crm.MirroredDatabase"
#: Datasets whose system of record is the CRM database, read from its mirror.
MIRRORED = {"crm_account", "crm_subscription", "crm_opportunity", "crm_invoice"}

manifest = json.loads(
    spark.read.text(f"{LANDING}/manifest.json", wholetext=True).first()[0]  # noqa: F821
)
print(f"extract: scale={manifest['scale']} seed={manifest['seed']} files={len(manifest['files'])}")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }

# CELL ********************


def from_mirror(dataset):
    """The mirrored table, every column cast to string as the CSV would carry it.

    A source table without a primary key is mirrored with an extra column,
    `MSSQL_System_Uniquifier_<object id>`, that identifies each row for the
    change feed (found live). It is the mirror's, not the CRM's, so it is
    dropped by name; any other unexpected column still fails silver's check.
    """
    table = spark.read.format("delta").load(f"{MIRROR}/Tables/crm/{dataset}")  # noqa: F821
    columns = [name for name in table.columns if not name.startswith("MSSQL_System_")]
    return table.select([F.col(name).cast("string").alias(name) for name in columns])


def from_landing(path):
    return (
        spark.read.option("header", True)  # noqa: F821
        # No inferSchema: every column is a string, by design.
        .option("inferSchema", False)
        # The generator writes RFC 4180 CSV: a quote inside a quoted field is
        # doubled. Spark's default escape is a backslash, which would misread it.
        .option("quote", '"')
        .option("escape", '"')
        # A row with the wrong number of fields fails the load instead of being
        # padded with nulls or silently dropped.
        .option("mode", "FAILFAST")
        .csv(f"{LANDING}/{path}")
    )


results = []
for entry in manifest["files"]:
    dataset = entry["dataset"]
    mirrored = dataset in MIRRORED
    frame = from_mirror(dataset) if mirrored else from_landing(entry["path"])
    frame.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(
        f"{ROOT}/Tables/bronze/{dataset}"
    )
    landed = spark.read.format("delta").load(f"{ROOT}/Tables/bronze/{dataset}").count()  # noqa: F821
    results.append((dataset, entry["rows"], landed))
    source = "mirror" if mirrored else "landing"
    print(f"{dataset:24} {source:8} manifest={entry['rows']:>9,} landed={landed:>9,}")

mismatched = [r for r in results if r[1] != r[2]]
if mismatched:
    raise ValueError(f"row counts differ from the manifest: {mismatched}")
print(f"bronze: {len(results)}/{len(manifest['files'])} tables match the manifest")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
