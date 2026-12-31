from super_agent.delegations.scheduler import followup


def test_followup_thresholds_do_not_settle():
    step = {"state": "running", "deadline": 1000, "timeout": 1000}
    assert not followup(step, 60)
    assert followup(step, 782) == "due_soon"
    assert followup(step, 1000) == "overdue"
    assert step["state"] == "running"
    assert followup(dict(step, approval_pending=True), 100) == "approval"
    assert followup(dict(step, state="waiting_reconciliation"), 1200) == "reconcile"
    for state in ("canceling", "canceled", "accepted", "revoked"):
        assert not followup(dict(step, state=state), 1200)
