"""The REST and OneLake clients, against a scripted fake session."""

from __future__ import annotations

import hashlib
import json

import pytest

from fakes import FakeResponse, FakeSession
from intus_fabric.api import FabricClient, FabricError
from intus_fabric.onelake import (
    DfsWriter,
    ManifestMismatchError,
    verify_extract,
)


def _client(responses):
    session = FakeSession(responses)
    return FabricClient(lambda: "t", session=session, sleep=lambda _s: None), session


def test_throttled_call_is_retried_after_the_advertised_delay():
    client, session = _client(
        [FakeResponse(429, headers={"Retry-After": "1"}), FakeResponse(200, {"value": []})]
    )
    assert client.find_workspace("x") is None
    assert len(session.calls) == 2


def test_long_running_create_returns_the_operation_result():
    client, session = _client(
        [
            FakeResponse(200, {"value": []}),  # no existing workspace
            FakeResponse(200, {"value": [{"displayName": "cap", "id": "c1", "state": "Active"}]}),
            FakeResponse(202, headers={"x-ms-operation-id": "op1", "Retry-After": "0"}),
            FakeResponse(200, {"status": "Running"}),
            FakeResponse(200, {"status": "Succeeded"}),
            FakeResponse(200, {"id": "w1"}),
        ]
    )
    assert client.ensure_workspace("ws", "cap") == "w1"
    assert session.calls[2][2]["json"] == {"displayName": "ws", "capacityId": "c1"}
    assert session.calls[-1][1].endswith("/operations/op1/result")


def test_failed_operation_raises():
    client, _ = _client(
        [
            FakeResponse(200, {"value": []}),
            FakeResponse(202, headers={"x-ms-operation-id": "op1"}),
            FakeResponse(200, {"status": "Failed", "error": {"message": "nope"}}),
        ]
    )
    with pytest.raises(FabricError, match="nope"):
        client.ensure_lakehouse("w1", "lh")


def test_notebook_failure_surfaces_its_reason():
    client, _ = _client(
        [
            FakeResponse(202, headers={"Location": "https://api.fabric.microsoft.com/v1/job/1"}),
            FakeResponse(200, {"status": "InProgress"}),
            FakeResponse(200, {"status": "Failed", "failureReason": {"message": "cast loss"}}),
        ]
    )
    with pytest.raises(FabricError, match="cast loss"):
        client.run_notebook("w1", "n1", poll_seconds=0)


def test_pipeline_run_can_return_a_failed_job_for_reporting():
    client, session = _client(
        [
            FakeResponse(202, headers={"Location": "https://api.fabric.microsoft.com/v1/job/2"}),
            FakeResponse(200, {"id": "j2", "status": "Failed", "failureReason": None}),
        ]
    )
    job = client.run_job("w1", "p1", "Pipeline", poll_seconds=0, raise_on_failure=False)
    assert job["id"] == "j2"
    assert session.calls[0][1].endswith("/items/p1/jobs/instances?jobType=Pipeline")


def test_activity_runs_are_queried_by_run_id():
    client, session = _client([FakeResponse(200, {"value": [{"activityName": "nb_bronze"}]})])
    runs = client.pipeline_activity_runs("w1", "j2")
    assert runs == [{"activityName": "nb_bronze"}]
    method, url, kwargs = session.calls[0]
    assert method == "POST"
    assert url.endswith("/workspaces/w1/datapipelines/pipelineruns/j2/queryactivityruns")
    assert kwargs["json"]["orderBy"] == [{"orderBy": "ActivityRunStart", "order": "ASC"}]


def test_schedule_is_created_when_absent_and_updated_when_present():
    body = {"enabled": False, "id": "s1"}
    client, session = _client([FakeResponse(200, {"value": []}), FakeResponse(201, body)])
    client.upsert_daily_schedule("w1", "p1", "Pipeline", ["02:00"], enabled=False)
    method, url, kwargs = session.calls[1]
    assert (method, url.rsplit("/v1", 1)[1]) == (
        "POST",
        "/workspaces/w1/items/p1/jobs/Pipeline/schedules",
    )
    assert kwargs["json"]["enabled"] is False
    assert kwargs["json"]["configuration"]["times"] == ["02:00"]

    client, session = _client(
        [FakeResponse(200, {"value": [{"id": "s1"}]}), FakeResponse(200, body)]
    )
    client.upsert_daily_schedule("w1", "p1", "Pipeline", ["02:00"], enabled=True)
    assert session.calls[1][0] == "PATCH"
    assert session.calls[1][1].endswith("/schedules/s1")


def test_http_error_raises_with_status():
    client, _ = _client([FakeResponse(403, {"message": "forbidden"})])
    with pytest.raises(FabricError, match="403"):
        client.get("/workspaces")


def _extract(tmp_path, content=b"a,b\n1,2\n", recorded=None):
    (tmp_path / "t.csv").write_bytes(content)
    digest = recorded or hashlib.sha256(content).hexdigest()
    manifest = {"files": [{"dataset": "t", "path": "t.csv", "rows": 1, "sha256": digest}]}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path


def test_extract_matching_its_manifest_verifies(tmp_path):
    assert [f.dataset for f in verify_extract(_extract(tmp_path))] == ["t"]


def test_tampered_extract_is_refused_before_upload(tmp_path):
    with pytest.raises(ManifestMismatchError, match="sha256"):
        verify_extract(_extract(tmp_path, recorded="0" * 64))


def test_upload_is_create_append_flush_at_the_final_length(tmp_path, monkeypatch):
    monkeypatch.setattr("intus_fabric.onelake.CHUNK_BYTES", 3)
    path = tmp_path / "f.csv"
    path.write_bytes(b"abcdefg")  # 3 + 3 + 1 bytes
    session = FakeSession([FakeResponse(201)] * 5)
    writer = DfsWriter.for_lakehouse("w1", "l1", token_provider=lambda: "t", session=session)
    assert writer.upload(path, "Files/landing/raw/f.csv") == 7
    queries = [url.split("?")[1] for _m, url, _k in session.calls]
    assert queries == [
        "resource=file",
        "action=append&position=0",
        "action=append&position=3",
        "action=append&position=6",
        "action=flush&position=7",
    ]
    assert session.calls[0][1].startswith("https://onelake.dfs.fabric.microsoft.com/w1/l1/")


def test_existing_workspace_identity_is_reused():
    identity = {"applicationId": "a", "servicePrincipalId": "p"}
    client, session = _client([FakeResponse(200, {"id": "w1", "workspaceIdentity": identity})])
    assert client.ensure_workspace_identity("w1") == identity
    assert len(session.calls) == 1


def test_missing_workspace_identity_is_provisioned_once():
    identity = {"applicationId": "a", "servicePrincipalId": "p"}
    client, session = _client(
        [
            FakeResponse(200, {"id": "w1"}),
            FakeResponse(200, {}),  # provisionIdentity finished synchronously
            FakeResponse(200, {"id": "w1", "workspaceIdentity": identity}),
        ]
    )
    assert client.ensure_workspace_identity("w1") == identity
    assert session.calls[1][1].endswith("/workspaces/w1/provisionIdentity")


def _connection(path):
    return {"id": "c1", "displayName": "lake", "connectionDetails": {"path": path}}


def test_connection_is_created_with_the_workspace_identity():
    client, session = _client([FakeResponse(200, {"value": []}), FakeResponse(201, {"id": "c9"})])
    assert client.upsert_cloud_connection("lake", "AzureDataLakeStorage", {"server": "s"}) == "c9"
    body = session.calls[1][2]["json"]
    assert body["credentialDetails"]["credentials"] == {"credentialType": "WorkspaceIdentity"}
    assert body["connectionDetails"]["parameters"] == [
        {"dataType": "Text", "name": "server", "value": "s"}
    ]


def test_existing_connection_to_the_same_target_is_reused():
    client, session = _client([FakeResponse(200, {"value": [_connection("https://a/landing")]})])
    assert client.upsert_cloud_connection("lake", "T", {"server": "https://a"}) == "c1"
    assert len(session.calls) == 1


def test_existing_connection_to_another_target_is_refused():
    client, _ = _client([FakeResponse(200, {"value": [_connection("https://b/landing")]})])
    with pytest.raises(FabricError, match="points at"):
        client.upsert_cloud_connection("lake", "T", {"server": "https://a"})


def test_mirroring_waits_out_initializing_then_starts_and_confirms():
    client, session = _client(
        [
            FakeResponse(200, {"status": "Initializing"}),
            FakeResponse(200, {"status": "Initialized"}),
            FakeResponse(200, None),  # startMirroring
            FakeResponse(200, {"status": "Starting"}),
            FakeResponse(200, {"status": "Running"}),
        ]
    )
    assert client.start_mirroring("w1", "m1") == {"status": "Running"}
    assert session.calls[2][1].endswith("/mirroredDatabases/m1/startMirroring")


def test_rejected_mirror_definition_is_raised_not_reported_as_started():
    """startMirroring answers 200; the rejection only appears in the status."""
    error = {"errorCode": "UserError", "message": "Unsupported target type"}
    client, _ = _client(
        [
            FakeResponse(200, {"status": "Initialized"}),
            FakeResponse(200, None),
            FakeResponse(200, {"status": "Stopped", "error": error}),
        ]
    )
    with pytest.raises(FabricError, match="Unsupported target type"):
        client.start_mirroring("w1", "m1")


def test_workspace_role_is_added_once():
    assigned = {"value": [{"principal": {"id": "p1"}, "role": "Contributor"}]}
    client, session = _client([FakeResponse(200, assigned)])
    assert client.ensure_workspace_role("w1", "p1", "ServicePrincipal", "Contributor") is False
    client, session = _client([FakeResponse(200, {"value": []}), FakeResponse(201, {})])
    assert client.ensure_workspace_role("w1", "p2", "ServicePrincipal", "Contributor") is True
    assert session.calls[1][2]["json"] == {
        "principal": {"id": "p2", "type": "ServicePrincipal"},
        "role": "Contributor",
    }


def test_stopping_a_stopped_mirror_sends_nothing():
    client, session = _client([FakeResponse(200, {"status": "Stopped"})])
    client.stop_mirroring("w1", "m1")
    assert len(session.calls) == 1
