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
# Reads `Files/landing/raw/` (written by `intus-fabric upload`), writes one
# Delta table per dataset under `Tables/bronze/`, replacing it wholesale, so a
# rerun is idempotent. Every table's row count must equal the generator's
# manifest, or the notebook fails.
#
# Paths are built from the running workspace's name, not a default lakehouse
# attached to the notebook: the same notebook then runs unchanged in any
# workspace that has a lakehouse called `lh_intus`.

# CELL ********************

import json

LAKEHOUSE = "lh_intus"
workspace = notebookutils.runtime.context["currentWorkspaceName"]  # noqa: F821 - Fabric built-in
ROOT = f"abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE}.Lakehouse"
LANDING = f"{ROOT}/Files/landing/raw"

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

results = []
for entry in manifest["files"]:
    dataset = entry["dataset"]
    frame = (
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
        .csv(f"{LANDING}/{entry['path']}")
    )
    frame.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(
        f"{ROOT}/Tables/bronze/{dataset}"
    )
    landed = spark.read.format("delta").load(f"{ROOT}/Tables/bronze/{dataset}").count()  # noqa: F821
    results.append((dataset, entry["rows"], landed))
    print(f"{dataset:24} manifest={entry['rows']:>9,} landed={landed:>9,}")

mismatched = [r for r in results if r[1] != r[2]]
if mismatched:
    raise ValueError(f"row counts differ from the manifest: {mismatched}")
print(f"bronze: {len(results)}/{len(manifest['files'])} tables match the manifest")

# METADATA ********************

# META {
# META   "language": "python",
# META   "language_group": "synapse_pyspark"
# META }
