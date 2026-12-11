"""Stage 4 (post-approval) — the only place that would touch external state.

The prototype deliberately stops at a recorded simulation: nothing here calls
GitHub.  A real deployment plugs one adapter in ``_dispatch`` and keeps the same
contract, so the approval gate stays the single choke point for anything that
changes state in the user's name (§2 통제·추적, and the user's 8-rule security
policy: no external action without explicit approval).

``post_pr_comment`` and ``rerun_workflow`` are the two actions the profile
declares in ``require_approval_for``.
"""

from __future__ import annotations

from .models import ActionResult, ActionType
from .state_db import StateDB


class LiveActionDisabled(RuntimeError):
    """Raised when a caller asks for an external action in this prototype."""


class ActionExecutor:
    def __init__(self, state_db: StateDB, dry_run: bool = True) -> None:
        self.state_db = state_db
        self.dry_run = dry_run

    def post_pr_comment(self, deliverable_id: str, target: str,
                        body: str) -> ActionResult:
        record = self._dispatch(
            deliverable_id=deliverable_id,
            action_type=ActionType.POST_PR_COMMENT.value,
            target=target,
            body=body,
        )
        return record

    def rerun_workflow(self, deliverable_id: str, target: str,
                       run_id: str) -> ActionResult:
        return self._dispatch(
            deliverable_id=deliverable_id,
            action_type=ActionType.RERUN_WORKFLOW.value,
            target=f"{target}@{run_id}",
            body=None,
        )

    # -- internals ---------------------------------------------------------
    def _dispatch(self, deliverable_id: str, action_type: str, target: str,
                  body: str | None) -> ActionResult:
        if not self.dry_run:
            raise LiveActionDisabled(
                "live external actions are not implemented in this prototype; "
                "approve and post manually, or add a GitHub adapter in "
                "actions.ActionExecutor._dispatch")
        stored = self.state_db.record_action(
            deliverable_id=deliverable_id,
            action_type=action_type,
            target=target,
            status="simulated",
            mode="dry_run",
            body=body,
            detail=("승인 후 실행 시뮬레이션 — 실제 GitHub 호출은 하지 않음 "
                   "(replay mode)"),
        )
        return ActionResult(
            action_type=action_type,
            target=target,
            status=stored["status"],
            mode=stored["mode"],
            body=body,
            detail=stored["detail"],
            executed_at=stored["executed_at"],
        )
