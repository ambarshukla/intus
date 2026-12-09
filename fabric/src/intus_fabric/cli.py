"""`intus-fabric`: sign in, set up the workspace, upload, deploy, run.

    intus-fabric login                 device-code sign-in (once)
    intus-fabric status                who is signed in, capacity state, workspace items
    intus-fabric setup                 create the workspace on the capacity, if missing
    intus-fabric upload --data DIR     verify DIR against its manifest, upload to OneLake
    intus-fabric deploy                create/update the items in fabric/workspace/
    intus-fabric run NOTEBOOK...       run notebooks in order, stop at the first failure

The workspace and capacity names default to the environment variables
INTUS_FABRIC_WORKSPACE and INTUS_FABRIC_CAPACITY (see .env.example).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from intus_fabric import auth
from intus_fabric.api import FabricClient, FabricError
from intus_fabric.deploy import deploy
from intus_fabric.onelake import OneLakeWriter

LAKEHOUSE = "lh_intus"


def _workspace_id(client: FabricClient, name: str) -> str:
    workspace_id = client.find_workspace(name)
    if not workspace_id:
        raise FabricError(f"workspace {name!r} not found: run `intus-fabric setup`")
    return workspace_id


def _require_active(client: FabricClient, capacity: str) -> None:
    state = client.capacity_state(capacity)
    if state != "Active":
        raise FabricError(f"capacity {capacity!r} is {state}: resume it in the Azure portal first")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="intus-fabric")
    parser.add_argument("--workspace", default=os.environ.get("INTUS_FABRIC_WORKSPACE"))
    parser.add_argument("--capacity", default=os.environ.get("INTUS_FABRIC_CAPACITY"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login")
    commands.add_parser("status")
    commands.add_parser("setup")
    upload = commands.add_parser("upload")
    upload.add_argument("--data", type=Path, required=True)
    commands.add_parser("deploy")
    run = commands.add_parser("run")
    run.add_argument("notebooks", nargs="+")
    args = parser.parse_args(argv)

    if args.command == "login":
        print(f"signed in as {auth.login()}")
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
        elif args.command == "upload":
            _require_active(client, args.capacity)
            workspace_id = _workspace_id(client, args.workspace)
            lakehouse = client.find_item(workspace_id, LAKEHOUSE, "Lakehouse")
            if not lakehouse:
                raise FabricError(f"{LAKEHOUSE} not found: run `intus-fabric deploy` first")
            started = time.monotonic()
            sent = OneLakeWriter(workspace_id, lakehouse.id).upload_extract(args.data)
            print(f"uploaded {sent / 1e6:.1f} MB in {time.monotonic() - started:.0f}s")
        elif args.command == "run":
            _require_active(client, args.capacity)
            workspace_id = _workspace_id(client, args.workspace)
            for name in args.notebooks:
                notebook = client.find_item(workspace_id, name, "Notebook")
                if not notebook:
                    raise FabricError(f"notebook {name!r} not deployed")
                started = time.monotonic()
                print(f"running {name} ...", flush=True)
                client.run_notebook(workspace_id, notebook.id)
                print(f"  {name} completed in {time.monotonic() - started:.0f}s")
    except (FabricError, auth.NotSignedInError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
