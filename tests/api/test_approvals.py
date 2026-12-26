"""Tests for approval gating, atomic duplicate-approval prevention, and audit logging."""

from __future__ import annotations

from tests.api.helpers import (  # noqa: F401
    ADMIN_TOKEN,
    OPERATOR_TOKEN,
    READ_TOKEN,
    api_settings_factory,
    auth_headers,
    make_client,
    wait_for_execution_status,
)


def test_approval_flow_approve_duplicate_and_reject(make_client):
    executed = {"calls": 0}

    def _fake_outreach(_cfg, _storage, params, _stop):
        executed["calls"] += 1
        return {"saved": params.get("limit", 1), "dry_run": params.get("dry_run")}

    client, _cfg, _ = make_client(agent_overrides={"outreach_swarm": _fake_outreach})
    with client:
        # 1. Request sensitive outreach run (dry_run=false) -> pending approval (does NOT execute yet)
        r_req = client.post(
            "/api/v1/agents/outreach_swarm/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"dry_run": False, "limit": 2}},
        )
        assert r_req.status_code == 202
        assert r_req.json()["status"] == "pending_approval"
        assert r_req.json()["execution_id"] is None
        apr_id = r_req.json()["approval_id"]
        assert executed["calls"] == 0

        # 2. List approvals shows required metadata
        listed = client.get("/api/v1/approvals?status=pending", headers=auth_headers(READ_TOKEN))
        assert listed.status_code == 200
        assert listed.json()["pagination"]["total"] == 1
        item = listed.json()["items"][0]
        assert item["action_type"] == "agent.outreach_swarm"
        assert item["agent_id"] == "outreach_swarm"
        assert item["target_resource"] == "agent:outreach_swarm"
        assert item["proposed_operation"]
        assert item["supporting_info"]
        assert item["created_at"]

        # 3. Admin approves -> enqueues execution -> worker completes
        r_app = client.post(
            f"/api/v1/approvals/{apr_id}/approve",
            headers=auth_headers(ADMIN_TOKEN),
            json={"note": "Looks good"},
        )
        assert r_app.status_code == 200
        exec_id = r_app.json()["execution_id"]
        assert exec_id is not None
        done = wait_for_execution_status(client, exec_id, {"completed"}, headers=auth_headers(READ_TOKEN))
        assert done["result"]["saved"] == 2
        assert executed["calls"] == 1

        # 4. Duplicate approval or post-approval reject returns 409 Conflict
        dup = client.post(
            f"/api/v1/approvals/{apr_id}/approve",
            headers=auth_headers(ADMIN_TOKEN),
            json={"note": "second click"},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "APPROVAL_ALREADY_DECIDED"

        # 5. Rejection flow never creates execution
        r_req2 = client.post(
            "/api/v1/agents/outreach_swarm/run",
            headers=auth_headers(OPERATOR_TOKEN),
            json={"params": {"dry_run": False, "limit": 1}},
        )
        apr_id2 = r_req2.json()["approval_id"]
        r_rej = client.post(
            f"/api/v1/approvals/{apr_id2}/reject",
            headers=auth_headers(ADMIN_TOKEN),
            json={"note": "Skip today"},
        )
        assert r_rej.status_code == 200
        assert r_rej.json()["execution_id"] is None
        assert r_rej.json()["approval"]["status"] == "rejected"
        assert executed["calls"] == 1

        # 6. Audit logs record both decisions
        audits = client.get("/api/v1/logs?source=audit", headers=auth_headers(READ_TOKEN))
        assert audits.status_code == 200
        actions = {e["data"].get("action") for e in audits.json()["items"]}
        assert "approval.requested" in actions
        assert "approval.approved" in actions
        assert "approval.rejected" in actions
