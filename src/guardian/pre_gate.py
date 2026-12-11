"""Stage 1 — Dedup & Noise Pre-Gate.

Rules are cheap and deterministic; every one of them can only make the agent
*quieter*.  This is the layer that earns the "판단 정확성" score (§2): the Deep
Agent is never invoked for a duplicate commit, an ignored bot, a flaky CI
keyword or something the user already rejected.

Rule order matters only for the reported primary reason; all matches are kept in
``matched_rules`` so the run record explains a silence completely.
"""

from __future__ import annotations

from .models import Event, EventKind, GateVerdict
from .state_db import StateDB
from .tools import GuardianTools, ToolError

RULE_ORDER = (
    "duplicate_event_id",
    "duplicate_commit_sha",
    "pr_already_closed",
    "ignored_author",
    "ignored_label",
    "flaky_ci_keyword",
    "rejected_pattern",
)

_REASON_TEXT = {
    "duplicate_event_id": "이 event_id를 이미 처리했습니다 (재전송된 웹훅).",
    "duplicate_commit_sha": "같은 PR의 같은 커밋 SHA에 대한 알림이 이미 처리되었습니다.",
    "pr_already_closed": "PR이 이미 머지/클로즈되어 조치할 대상이 없습니다.",
    "ignored_author": "프로필의 무시 대상 작성자(봇)가 만든 이벤트입니다.",
    "ignored_label": "프로필의 무시 대상 라벨이 붙은 이벤트입니다.",
    "flaky_ci_keyword": "CI 로그가 일시적(flaky) 오류 키워드와 일치합니다.",
    "rejected_pattern": "같은 유형을 이전에 거절해 재제안하지 않습니다.",
}


def run_pre_gate(event: Event, tools: GuardianTools, state_db: StateDB) -> GateVerdict:
    verdict = GateVerdict()
    matched: dict[str, str] = {}
    profile = tools.profile

    # 1) exact webhook replay ------------------------------------------------
    verdict.checks.append("duplicate_event_id")
    previous = state_db.has_event(event.event_id)
    if previous:
        matched["duplicate_event_id"] = (
            f"{previous.decision} @ {previous.timestamp}")

    # 2) same PR + same commit SHA (§4.2 core rule) -------------------------
    verdict.checks.append("duplicate_commit_sha")
    handled = state_db.find_handled_commit(event.pr_key, event.commit_sha)
    if handled:
        matched["duplicate_commit_sha"] = (
            f"{handled.decision} (stage={handled.stage}, "
            f"deliverable={handled.deliverable_id})")

    # 3) nothing left to act on ---------------------------------------------
    verdict.checks.append("pr_already_closed")
    metadata: dict | None = None
    if event.pr_number:
        try:
            metadata = tools.get_pr_metadata(event.repo, event.pr_number)
        except ToolError as exc:
            verdict.checks.append(f"metadata_unavailable: {exc}")
        if metadata:
            if metadata.get("merged") or metadata.get("state") != "open":
                matched["pr_already_closed"] = (
                    f"state={metadata.get('state')} merged={metadata.get('merged')}")

    # 4) ignored bots --------------------------------------------------------
    verdict.checks.append("ignored_author")
    if profile.ignores_author(event.author):
        matched["ignored_author"] = event.author

    # 5) ignored labels ------------------------------------------------------
    verdict.checks.append("ignored_label")
    ignored = profile.ignored_labels(event.labels)
    if ignored:
        matched["ignored_label"] = ", ".join(ignored)

    # 6) flaky CI keywords ---------------------------------------------------
    verdict.checks.append("flaky_ci_keyword")
    if event.kind == EventKind.CI_FAILURE.value and event.ci_run_id:
        try:
            ci = tools.read_ci_failure_log(event.repo, event.ci_run_id)
        except ToolError as exc:
            verdict.checks.append(f"ci_log_unavailable: {exc}")
        else:
            if ci["matched_flaky_keywords"]:
                matched["flaky_ci_keyword"] = ", ".join(ci["matched_flaky_keywords"])

    # 7) the user already said no to this class of event --------------------
    verdict.checks.append("rejected_pattern")
    rejected = state_db.find_rejected_pattern(event)
    if rejected:
        matched["rejected_pattern"] = (
            f"'{rejected.user_feedback}' ({rejected.pattern_signature})")

    if matched:
        primary = next(rule for rule in RULE_ORDER if rule in matched)
        verdict.silent = True
        verdict.reason_code = primary
        verdict.reason = _REASON_TEXT[primary]
        verdict.matched_rules = [
            {"rule": rule, "detail": detail,
             "primary": rule == primary}
            for rule, detail in matched.items()
        ]
    return verdict
