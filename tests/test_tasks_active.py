from __future__ import annotations

from starlette.applications import Starlette
from starlette.testclient import TestClient

from ouroboros.gateway.router import collect_routes
from ouroboros.task_results import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_REQUESTED,
    STATUS_RUNNING,
    STATUS_SCHEDULED,
    write_task_result,
)


def _client(drive_root):
    app = Starlette(routes=collect_routes(data_dir=drive_root))
    app.state.drive_root = drive_root
    return TestClient(app)


def test_tasks_active_returns_only_in_flight_tasks(tmp_path):
    write_task_result(tmp_path, "run00001", STATUS_RUNNING, description="running task")
    write_task_result(tmp_path, "sched0001", STATUS_SCHEDULED, description="scheduled task")
    write_task_result(tmp_path, "req00001", STATUS_REQUESTED, description="requested task")
    write_task_result(tmp_path, "done0001", STATUS_COMPLETED, description="completed task")
    write_task_result(tmp_path, "fail0001", STATUS_FAILED, description="failed task")

    with _client(tmp_path) as client:
        response = client.get("/api/tasks/active")

    assert response.status_code == 200
    payload = response.json()
    returned = {row["task_id"] for row in payload["tasks"]}
    assert returned == {"run00001", "sched0001", "req00001"}
    assert "queue" not in payload
    for row in payload["tasks"]:
        assert set(row.keys()) == {"task_id", "status", "ts", "result", "description", "session_id"}


def test_tasks_active_route_is_not_matched_as_task_id(tmp_path):
    # "active" must hit the list endpoint, not GET /api/tasks/{task_id}.
    with _client(tmp_path) as client:
        response = client.get("/api/tasks/active")

    assert response.status_code == 200
    payload = response.json()
    assert "tasks" in payload
    assert isinstance(payload["tasks"], list)


def test_tasks_active_respects_limit(tmp_path):
    for idx in range(5):
        write_task_result(tmp_path, f"task{idx:04d}", STATUS_RUNNING, description=f"task {idx}")

    with _client(tmp_path) as client:
        response = client.get("/api/tasks/active?limit=2")

    assert response.status_code == 200
    assert len(response.json()["tasks"]) == 2
