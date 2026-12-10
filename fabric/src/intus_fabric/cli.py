"""`intus-fabric`: sign in, set up the workspace, upload, deploy, run.

    intus-fabric login [--device-code] browser sign-in (once); device code if no browser
    intus-fabric status                who is signed in, capacity state, workspace items
    intus-fabric setup                 create the workspace on the capacity, if missing
    intus-fabric azure-deploy [--what-if]
                                       deploy infra/azure/main.bicep (the Azure ring) and
                                       the Fabric connections to it
    intus-fabric upload --data DIR     verify DIR against its manifest, upload all but the
                                       CRM datasets to the ADLS landing container
    intus-fabric crm-load --data DIR   load DIR's CRM datasets into the Azure SQL database
                                       and let the workspace identity mirror it
    intus-fabric mirror-status         the CRM mirror's state and per-table progress
    intus-fabric mirror-stop | mirror-start
                                       stop replicating (end of a session), or start again
    intus-fabric deploy                create/update the items in fabric/workspace/
    intus-fabric run ITEM...           run notebooks/pipelines in order, stop at the first failure
    intus-fabric schedule ITEM --daily HH:MM [--enable]
                                       create or update its daily schedule (off by default)
    intus-fabric wh-deploy             apply warehouse migrations, procedures and views
    intus-fabric wh-build [--data DIR] refresh the lakehouse SQL endpoint, run usp_build
    intus-fabric wh-dq-score --data DIR  score the latest build against DIR's defect manifest
    intus-fabric parity [--dsn DSN]    compare reporting.* views with the Postgres warehouse
    intus-fabric sm-refresh            frame the Direct Lake semantic model on the latest data
    intus-fabric sm-parity             compare the semantic model's DAX with reporting.* views

The warehouse `wh_intus` is created once in the Fabric portal, not by this
tool: Fabric refuses to provision a warehouse for this tool's sign-in
(docs/DECISIONS.md D-038). Everything inside it is deployed from here.

The workspace and capacity names default to the environment variables
INTUS_FABRIC_WORKSPACE and INTUS_FABRIC_CAPACITY (see .env.example).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

from intus_fabric import auth
from intus_fabric.api import FabricClient, FabricError
from intus_fabric.azure import AzureError
from intus_fabric.deploy import deploy
from intus_fabric.onelake import ADLS_RAW_DIR, DfsWriter
from intus_fabric.semantic import SemanticModelError
from intus_fabric.warehouse import WAREHOUSE, WarehouseError

LAKEHOUSE = "lh_intus"
#: Fabric connection to the ADLS landing container, named in the lakehouse's shortcuts.
LAKE_CONNECTION = "intus-adls-landing"
#: Fabric connection to the CRM database, named in the mirrored database's definition.
CRM_CONNECTION = "intus-crm-sql"
MIRROR = "mi_intus_crm"


def _workspace_id(client: FabricClient, name: str) -> str:
    workspace_id = client.find_workspace(name)
    if not workspace_id:
        raise FabricError(f"workspace {name!r} not found: run `intus-fabric setup`")
    return workspace_id


def _require_active(client: FabricClient, capacity: str) -> None:
    state = client.capacity_state(capacity)
    if state != "Active":
        raise FabricError(f"capacity {capacity!r} is {state}: resume it in the Azure portal first")


#: The on-demand job type for each runnable item type.
JOB_TYPES = {"Notebook": "RunNotebook", "DataPipeline": "Pipeline"}


def _runnable(client: FabricClient, workspace_id: str, name: str):
    for item_type, job_type in JOB_TYPES.items():
        item = client.find_item(workspace_id, name, item_type)
        if item:
            return item, job_type
    raise FabricError(f"no notebook or pipeline named {name!r} is deployed")


def _run_item(client: FabricClient, workspace_id: str, name: str) -> None:
    item, job_type = _runnable(client, workspace_id, name)
    started = time.monotonic()
    print(f"running {name} ...", flush=True)
    job = client.run_job(workspace_id, item.id, job_type, raise_on_failure=False)
    if item.type == "DataPipeline":
        for activity in client.pipeline_activity_runs(workspace_id, job["id"]):
            seconds = (activity.get("durationInMs") or 0) / 1000
            print(f"  {activity['activityName']:<12} {activity['status']:<10} {seconds:>6.0f}s")
            if activity.get("error", {}).get("message"):
                print(f"    {activity['error']['message'][:500]}")
    if job["status"] != "Completed":
        raise FabricError(f"{name} {job['status']}: {job.get('failureReason')}")
    print(f"  {name} completed in {time.monotonic() - started:.0f}s")


def _warehouse_connection(client: FabricClient, workspace_id: str):
    from intus_fabric import warehouse

    item = client.find_item(workspace_id, WAREHOUSE, "Warehouse")
    if not item:
        raise FabricError(f"{WAREHOUSE} not found: create it once in the Fabric portal (D-038)")
    return warehouse.connect(client.warehouse_server(workspace_id, item.id))


def _wh_deploy(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric import warehouse

    with _warehouse_connection(client, workspace_id) as connection:
        for name in warehouse.deploy(connection):
            print(f"  applied {name}")
    return 0


def _wh_build(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric import warehouse

    seed = scale = as_of = None
    if args.data:
        manifest = json.loads((args.data / "manifest.json").read_text(encoding="utf-8"))
        seed, scale = manifest["seed"], manifest["scale"]
        as_of = date.fromisoformat(manifest["as_of_date"])

    lakehouse = client.find_item(workspace_id, LAKEHOUSE, "Lakehouse")
    if not lakehouse:
        raise FabricError(f"{LAKEHOUSE} not found")
    print("refreshing the lakehouse SQL endpoint ...", flush=True)
    client.refresh_sql_endpoint(workspace_id, lakehouse.id)

    started = time.monotonic()
    print("running warehouse.usp_build ...", flush=True)
    with _warehouse_connection(client, workspace_id) as connection:
        result = warehouse.build(connection, seed, scale, as_of)
    print(
        f"  run {result.run_id}: {result.exceptions} data-quality exception(s), "
        f"{time.monotonic() - started:.0f}s"
    )
    return 0


def _wh_dq_score(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric import warehouse
    from intus_warehouse.dq import format_scorecard, score_detections

    with _warehouse_connection(client, workspace_id) as connection:
        run_id = warehouse.latest_run_id(connection)
        if run_id is None:
            raise WarehouseError("no successful build to score: run `intus-fabric wh-build`")
        detected = warehouse.detected_exceptions(connection, run_id)
    scorecard = score_detections(args.data, detected, run_id)
    print(format_scorecard(scorecard))
    return 0 if scorecard.all_implemented_rules_perfect else 1


def _parity(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    import psycopg

    from intus_fabric import warehouse
    from intus_lakehouse.parity import VIEWS, all_match, compare_view, format_report
    from intus_lakehouse.warehouse_source import fetch_view as fetch_postgres_view
    from intus_warehouse import db

    with (
        psycopg.connect(args.dsn or db.dsn()) as postgres,
        _warehouse_connection(client, workspace_id) as fabric,
    ):
        results = tuple(
            compare_view(
                view, *fetch_postgres_view(postgres, view), *warehouse.fetch_view(fabric, view)
            )
            for view in VIEWS
        )
    print(
        format_report(
            results,
            title="parity: wh_intus reporting.* (Fabric) vs. reporting.* (Postgres)",
            label="fabric",
        )
    )
    return 0 if all_match(results) else 1


def _azure_deploy(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric import azure

    identity = client.ensure_workspace_identity(workspace_id)
    arm = azure.ArmClient()
    me = azure.token_claims(auth.token(auth.ARM_SCOPE))
    for namespace in arm.register_providers():
        print(f"  registered resource provider {namespace}")
    arm.ensure_resource_group(azure.RESOURCE_GROUP, azure.LOCATION)
    template = azure.compile_bicep()
    params = azure.parameters(
        {
            "adminObjectId": me["oid"],
            "adminLogin": me.get("upn") or me["unique_name"],
            "workspaceIdentityObjectId": identity["servicePrincipalId"],
            # The loading machine's public IP, kept in .env, never in the repo.
            "clientIp": os.environ.get("INTUS_AZURE_CLIENT_IP", ""),
        }
    )
    print(f"what-if against resource group {azure.RESOURCE_GROUP}:")
    changes = arm.what_if(azure.RESOURCE_GROUP, azure.DEPLOYMENT, template, params)
    print("\n".join(azure.format_changes(changes)) or "  (no changes)")
    if args.what_if:
        return 0
    started = time.monotonic()
    print("deploying ...", flush=True)
    outputs = arm.deploy(azure.RESOURCE_GROUP, azure.DEPLOYMENT, template, params)
    print(f"  deployed in {time.monotonic() - started:.0f}s")
    for name, value in outputs.items():
        print(f"  {name:<22} {value}")
    connection = client.upsert_cloud_connection(
        LAKE_CONNECTION,
        "AzureDataLakeStorage",
        {"server": outputs["dfsEndpoint"].rstrip("/"), "path": outputs["landingContainer"]},
    )
    print(f"  connection {LAKE_CONNECTION}: {connection}")
    connection = client.upsert_cloud_connection(
        CRM_CONNECTION,
        "SQL",
        {"server": outputs["sqlServerFqdn"], "database": outputs["crmDatabase"]},
        encryption="Encrypted",
    )
    print(f"  connection {CRM_CONNECTION}: {connection}")
    # Mirroring writes through the SQL server's own managed identity, which
    # needs write access to the mirrored item. The portal grants it per item;
    # the API cannot, so it gets the narrowest workspace role that writes (D-043).
    if client.ensure_workspace_role(
        workspace_id, outputs["sqlServerPrincipalId"], "ServicePrincipal", "Contributor"
    ):
        print("  SQL server identity added to the workspace as Contributor")
    return 0


def _upload(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric import azure, crm

    outputs = azure.ArmClient().outputs()
    writer = DfsWriter.for_adls(outputs["dfsEndpoint"], outputs["landingContainer"])
    started = time.monotonic()
    # The CRM datasets go to the CRM database instead (`crm-load`).
    sent = writer.upload_extract(
        args.data, prefix=ADLS_RAW_DIR, exclude=frozenset(crm.CRM_DATASETS)
    )
    print(f"uploaded {sent / 1e6:.1f} MB in {time.monotonic() - started:.0f}s")
    return 0


def _crm_load(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric import azure, crm, warehouse

    outputs = azure.ArmClient().outputs()
    identity = client.ensure_workspace_identity(workspace_id)
    started = time.monotonic()
    with warehouse.connect(outputs["sqlServerFqdn"], outputs["crmDatabase"]) as connection:
        crm.load(connection, args.data)
        # The workspace identity's display name is the workspace's name.
        crm.grant_workspace_identity(connection, args.workspace, identity["applicationId"])
    print(f"  loaded in {time.monotonic() - started:.0f}s; {args.workspace} may mirror it")
    return 0


def _mirror(client: FabricClient, workspace_id: str):
    item = client.find_item(workspace_id, MIRROR, "MirroredDatabase")
    if not item:
        raise FabricError(f"{MIRROR} not found: run `intus-fabric deploy`")
    return item


def _mirror_stop(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    client.stop_mirroring(workspace_id, _mirror(client, workspace_id).id)
    print(f"{MIRROR}: stopped (starting again reseeds every table)")
    return 0


def _mirror_start(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    status = client.start_mirroring(workspace_id, _mirror(client, workspace_id).id)
    print(f"{MIRROR}: {status.get('status')}")
    return 0


def _mirror_status(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    item = _mirror(client, workspace_id)
    status = client.mirroring_status(workspace_id, item.id)
    print(f"{MIRROR}: {status.get('status')}")
    for table in client.tables_mirroring_status(workspace_id, item.id):
        metrics = table.get("metrics", {})
        print(
            f"  {table['sourceSchemaName']}.{table['sourceTableName']:<18} "
            f"{table['status']:<12} rows={metrics.get('processedRows', 0):>7,} "
            f"last sync {metrics.get('lastSyncDateTime', '-')}"
        )
    return 0


AZURE_COMMANDS = {
    "azure-deploy": _azure_deploy,
    "upload": _upload,
    "crm-load": _crm_load,
    "mirror-status": _mirror_status,
    "mirror-stop": _mirror_stop,
    "mirror-start": _mirror_start,
}


def _semantic_model(client: FabricClient, workspace_id: str):
    from intus_fabric.semantic import SEMANTIC_MODEL

    item = client.find_item(workspace_id, SEMANTIC_MODEL, "SemanticModel")
    if not item:
        raise FabricError(f"{SEMANTIC_MODEL} not found: run `intus-fabric deploy`")
    return item


def _sm_refresh(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric.semantic import PowerBIClient

    started = time.monotonic()
    PowerBIClient().refresh(workspace_id, _semantic_model(client, workspace_id).id)
    print(f"  framed in {time.monotonic() - started:.0f}s")
    return 0


def _sm_parity(client: FabricClient, workspace_id: str, args: argparse.Namespace) -> int:
    from intus_fabric.semantic import PARITY, PowerBIClient, view_rows
    from intus_lakehouse.parity import all_match, compare_view, format_report

    model = _semantic_model(client, workspace_id)
    powerbi = PowerBIClient()
    with _warehouse_connection(client, workspace_id) as connection:
        results = tuple(
            compare_view(
                parity.view,
                *view_rows(connection, parity),
                *powerbi.query(workspace_id, model.id, parity),
            )
            for parity in PARITY
        )
    print(
        format_report(
            results,
            title="parity: sm_intus DAX (Direct Lake) vs. wh_intus reporting.* (T-SQL)",
            label="dax",
        )
    )
    return 0 if all_match(results) else 1


WAREHOUSE_COMMANDS = {
    "wh-deploy": _wh_deploy,
    "wh-build": _wh_build,
    "wh-dq-score": _wh_dq_score,
    "parity": _parity,
    "sm-refresh": _sm_refresh,
    "sm-parity": _sm_parity,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="intus-fabric")
    parser.add_argument("--workspace", default=os.environ.get("INTUS_FABRIC_WORKSPACE"))
    parser.add_argument("--capacity", default=os.environ.get("INTUS_FABRIC_CAPACITY"))
    commands = parser.add_subparsers(dest="command", required=True)
    login = commands.add_parser("login")
    login.add_argument("--device-code", action="store_true")
    commands.add_parser("status")
    commands.add_parser("setup")
    azure_deploy = commands.add_parser("azure-deploy")
    azure_deploy.add_argument("--what-if", action="store_true", help="preview only")
    upload = commands.add_parser("upload")
    upload.add_argument("--data", type=Path, required=True)
    crm_load = commands.add_parser("crm-load")
    crm_load.add_argument("--data", type=Path, required=True)
    commands.add_parser("mirror-status")
    commands.add_parser("mirror-stop")
    commands.add_parser("mirror-start")
    commands.add_parser("deploy")
    run = commands.add_parser("run")
    run.add_argument("items", nargs="+", help="notebook or pipeline names")
    schedule = commands.add_parser("schedule")
    schedule.add_argument("item", help="notebook or pipeline name")
    schedule.add_argument("--daily", required=True, nargs="+", metavar="HH:MM")
    schedule.add_argument("--enable", action="store_true", help="default: created disabled")
    commands.add_parser("wh-deploy")
    wh_build = commands.add_parser("wh-build")
    wh_build.add_argument("--data", type=Path, help="extract whose manifest the run records")
    wh_score = commands.add_parser("wh-dq-score")
    wh_score.add_argument("--data", type=Path, required=True)
    parity = commands.add_parser("parity")
    parity.add_argument("--dsn", help="Postgres DSN (default: $INTUS_PG_DSN or local docker)")
    commands.add_parser("sm-refresh")
    commands.add_parser("sm-parity")
    args = parser.parse_args(argv)

    if args.command == "login":
        print(f"signed in as {auth.login(device_code=args.device_code)}")
        return 0
    if not args.workspace or not args.capacity:
        parser.error("set --workspace/--capacity or INTUS_FABRIC_WORKSPACE/INTUS_FABRIC_CAPACITY")

    client = FabricClient()
    try:
        if args.command == "status":
            print(f"user:      {auth.signed_in_user()}")
            print(f"capacity:  {args.capacity} ({client.capacity_state(args.capacity)})")
            workspace_id = client.find_workspace(args.workspace)
            print(f"workspace: {args.workspace} ({'present' if workspace_id else 'missing'})")
            for item in client.items(workspace_id) if workspace_id else []:
                print(f"  {item.type:20} {item.display_name}")
        elif args.command == "setup":
            _require_active(client, args.capacity)
            workspace_id = client.ensure_workspace(args.workspace, args.capacity)
            print(f"workspace {args.workspace} ready on {args.capacity}")
        elif args.command == "deploy":
            _require_active(client, args.capacity)
            workspace_id = _workspace_id(client, args.workspace)
            for name in deploy(client, workspace_id):
                print(f"  deployed {name}")
        elif args.command in AZURE_COMMANDS:
            workspace_id = _workspace_id(client, args.workspace)
            return AZURE_COMMANDS[args.command](client, workspace_id, args)
        elif args.command == "run":
            _require_active(client, args.capacity)
            workspace_id = _workspace_id(client, args.workspace)
            for name in args.items:
                _run_item(client, workspace_id, name)
        elif args.command == "schedule":
            workspace_id = _workspace_id(client, args.workspace)
            item, job_type = _runnable(client, workspace_id, args.item)
            result = client.upsert_daily_schedule(
                workspace_id, item.id, job_type, args.daily, enabled=args.enable
            )
            state = "enabled" if result.get("enabled") else "disabled"
            print(f"{args.item}: daily at {', '.join(args.daily)} (UK time), {state}")
        elif args.command in WAREHOUSE_COMMANDS:
            _require_active(client, args.capacity)
            workspace_id = _workspace_id(client, args.workspace)
            return WAREHOUSE_COMMANDS[args.command](client, workspace_id, args)
    except (
        FabricError,
        WarehouseError,
        AzureError,
        SemanticModelError,
        auth.NotSignedInError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
