"""Schemas shared by every stage of the Silent-First PR & CI Guardian.

The pipeline moves one JSON-serialisable ``state`` dict between stages, so the
objects here are used by the LangGraph state machine, the direct (dependency
free) state machine, the replay runner and the tests alike.

Schemas follow ``ARCHITECTURE_DESIGN.md``:
  * §4.1 ``user_profile.yaml``            -> :class:`UserProfile`
  * §4.2 ``state.sqlite`` rows            -> :class:`DecisionRecord`,
                                             :class:`RejectedPattern`
  * §5   execution record / deliverable   -> :class:`Deliverable`,
                                             :class:`RunRecord`
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def utcnow_iso() -> str:
    """Timestamp used across the state store and the run logs (UTC, seconds)."""

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def short_hash(text: str, length: int = 12) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:length]


def to_plain(value: Any) -> Any:
    """Recursively convert Enums/dataclasses into JSON friendly values."""

    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {f.name: to_plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(k): to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_plain(v) for v in value]
    return value


class _DictMixin:
    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# --------------------------------------------------------------------------
# enums
# --------------------------------------------------------------------------
class Decision(str, Enum):
    """Outcome of one event after the gate / approval flow (§3)."""

    PENDING = "PENDING"          # draft produced, waiting for the human
    SILENT = "SILENT"            # no interruption, log only
    DRAFT_READY = "DRAFT_READY"  # deliverable generated, approval requested
    APPROVED = "APPROVED"        # user approved -> action executed
    EDITED = "EDITED"            # user edited the draft -> executed with edits
    REJECTED = "REJECTED"        # user rejected -> pattern stored (§4.2)


class Stage(str, Enum):
    PRE_GATE = "pre_gate"
    TRIAGE = "triage"
    DELIVERABLE = "deliverable"
    APPROVAL = "approval"
    EXECUTE = "execute"


class EventKind(str, Enum):
    REVIEW_COMMENT = "review_comment"                # reviewer left a comment
    CHANGES_REQUESTED = "changes_requested"          # formal "request changes"
    CI_FAILURE = "ci_failure"                        # required check failed
    PR_OPENED = "pr_opened"                          # new PR (often a bot)
    PR_CLOSED = "pr_closed"                          # merged / closed event
    COMMENT_MENTION = "comment_mention"              # @mention in a thread


class ReasonCode(str, Enum):
    # request later cared about
    DUPLICATE_EVENT_ID = "duplicate_event_id"
    DUPLICATE_COMMIT_SHA = "duplicate_commit_sha"
    PR_ALREADY_CLOSED = "pr_already_closed"
    IGNORED_AUTHOR = "ignored_author"
    IGNORED_LABEL = "ignored_label"
    FLAKY_CI_KEYWORD = "flaky_ci_keyword"
    REJECTED_PATTERN = "rejected_pattern"
    BELOW_PRIORITY_THRESHOLD = "below_priority_threshold"
    NO_ACTIONABLE_SIGNAL = "no_actionable_signal"
    UNKNOWN_PR = "unknown_pr"
    # intervention
    DELIVERABLE_READY = "deliverable_ready"
    APPROVED_BY_USER = "approved_by_user"
    EDITED_BY_USER = "edited_by_user"
    REJECTED_BY_USER = "rejected_by_user"


class ActionType(str, Enum):
    POST_PR_COMMENT = "post_pr_comment"
    RERUN_WORKFLOW = "rerun_workflow"
    NONE = "none"


class Tone(str, Enum):
    CONCISE_TECHNICAL_EN = "concise_technical_en"
    FRIENDLY_KOREAN = "friendly_korean"


# --------------------------------------------------------------------------
# event
# --------------------------------------------------------------------------
@dataclass
class Event(_DictMixin):
    """One inbound GitHub webhook (or a replay of one)."""

    event_id: str
    kind: str
    repo: str
    pr_number: int | None = None
    commit_sha: str = ""
    author: str = ""
    title: str = ""
    body: str = ""
    labels: list[str] = field(default_factory=list)
    url: str = ""
    received_at: str = field(default_factory=utcnow_iso)
    ci_run_id: str | None = None
    check_name: str | None = None
    comment_path: str | None = None
    comment_line: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def pr_key(self) -> str:
        return f"{self.repo}#{self.pr_number}" if self.pr_number else self.repo

    @property
    def short_sha(self) -> str:
        return (self.commit_sha or "")[:7]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Event":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    # -- noise signature used by rejected_patterns (§4.2) -------------------
    def pattern_signature(self) -> str:
        """Stable key for "the same kind of event came back".

        A rejection has to silence the *class* of event the user said no to,
        not merely the commit SHA, otherwise every push would ask again.
        """

        if self.kind == EventKind.CI_FAILURE.value:
            family = check_family(self.check_name or "")
            return f"ci_failure:{family or 'unknown'}"
        if self.kind in (EventKind.REVIEW_COMMENT.value,
                         EventKind.CHANGES_REQUESTED.value):
            return f"review_comment:{'/'.join(sorted(self.labels)) or 'general'}"
        if self.kind == EventKind.PR_OPENED.value:
            return f"pr_opened:{self.author}"
        return f"{self.kind}:{'/'.join(sorted(self.labels))}"


def check_family(check_name: str) -> str:
    """Map a CI check name onto the family a rejection should silence.

    ``lint (ruff)``, ``ruff check`` and ``Ruff`` all mean the same class of
    noise for the user, so they share a family.
    """

    name = check_name.lower()
    for family in ("ruff", "flake8", "black", "eslint", "prettier", "mypy",
                   "coverage", "dependabot", "trivy", "markdown"):
        if family in name:
            return family
    # strip common decoration: "lint (python 3.12)" -> "lint"
    match = re.match(r"([a-z]+)", name)
    return match.group(1) if match else ""


# --------------------------------------------------------------------------
# §4.1 personalisation profile
# --------------------------------------------------------------------------
@dataclass
class UserProfile(_DictMixin):
    user_id: str
    priority_repos: list[str] = field(default_factory=list)
    ignore_authors: list[str] = field(default_factory=list)
    silent_on_ci_flaky_keywords: list[str] = field(default_factory=list)
    draft_tone: str = Tone.CONCISE_TECHNICAL_EN.value
    require_approval_for: list[str] = field(default_factory=list)
    # extensions beyond §4.1, documented in README ("profile extensions")
    ignore_labels: list[str] = field(default_factory=list)
    silence_threshold: float = 0.55
    repo_weight_priority: float = 1.0
    repo_weight_default: float = 0.6
    source_path: str = ""

    def repo_weight(self, repo: str) -> float:
        return (self.repo_weight_priority if repo in self.priority_repos
                else self.repo_weight_default)

    def ignores_author(self, author: str) -> bool:
        return author in self.ignore_authors

    def ignored_labels(self, labels: Iterable[str]) -> list[str]:
        return [label for label in labels if label in self.ignore_labels]

    def flaky_keywords_in(self, text: str) -> list[str]:
        lowered = (text or "").lower()
        return [kw for kw in self.silent_on_ci_flaky_keywords
                if kw.lower() in lowered]

    @classmethod
    def from_dict(cls, data: dict[str, Any], source_path: str = "") -> "UserProfile":
        preferences = data.get("preferences") or {}
        return cls(
            user_id=data.get("user_id", "unknown"),
            priority_repos=list(preferences.get("priority_repos") or []),
            ignore_authors=list(preferences.get("ignore_authors") or []),
            silent_on_ci_flaky_keywords=list(
                preferences.get("silent_on_ci_flaky_keywords") or []),
            draft_tone=preferences.get("draft_tone")
            or Tone.CONCISE_TECHNICAL_EN.value,
            require_approval_for=list(
                preferences.get("require_approval_for") or []),
            ignore_labels=list(preferences.get("ignore_labels") or []),
            silence_threshold=float(preferences.get("silence_threshold", 0.55)),
            repo_weight_priority=float(
                preferences.get("repo_weight_priority", 1.0)),
            repo_weight_default=float(
                preferences.get("repo_weight_default", 0.6)),
            source_path=source_path,
        )


# --------------------------------------------------------------------------
# stage 1 verdict
# --------------------------------------------------------------------------
@dataclass
class GateVerdict(_DictMixin):
    """Result of the Dedup & Noise Pre-Gate (§3 step 1)."""

    silent: bool = False
    reason_code: str | None = None
    reason: str = ""
    matched_rules: list[dict[str, Any]] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)

    @property
    def decision(self) -> str:
        return Decision.SILENT.value if self.silent else Decision.PENDING.value


@dataclass
class TriageVerdict(_DictMixin):
    """Result of the agentic triage step (§3 step 2)."""

    actionable: bool = False
    score: float = 0.0
    severity: str = ""
    repo_weight: float = 0.0
    priority_repo: bool = False
    signal: str = ""
    plan: list[str] = field(default_factory=list)
    reason_code: str | None = None
    reason: str = ""


# --------------------------------------------------------------------------
# stage 3 deliverable
# --------------------------------------------------------------------------
@dataclass
class Deliverable(_DictMixin):
    """Patch and/or reply draft that must be immediately usable (§2 유용성)."""

    deliverable_id: str
    event_id: str
    pr_key: str
    kind: str                                   # patch | comment | patch+comment
    summary: str
    evidence: list[dict[str, Any]] = field(default_factory=list)
    patch: str | None = None
    patch_files: list[str] = field(default_factory=list)
    comment_draft: str | None = None
    tone: str = Tone.CONCISE_TECHNICAL_EN.value
    language: str = "en"
    confidence: float = 0.0
    draft_model: str = "heuristic/v1"
    requires_approval: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def needs_approval(self) -> bool:
        return bool(self.requires_approval)


# --------------------------------------------------------------------------
# §4.2 state rows
# --------------------------------------------------------------------------
@dataclass
class DecisionRecord(_DictMixin):
    event_id: str
    pr_key: str
    commit_sha: str
    decision: str
    stage: str
    reason_code: str | None = None
    reason: str = ""
    deliverable_id: str | None = None
    timestamp: str = field(default_factory=utcnow_iso)
    row_id: int | None = None


@dataclass
class RejectedPattern(_DictMixin):
    pr_key: str
    repo: str
    pattern_hash: str
    pattern_signature: str
    user_feedback: str
    event_id: str = ""
    created_at: str = field(default_factory=utcnow_iso)


# --------------------------------------------------------------------------
# approval / action
# --------------------------------------------------------------------------
@dataclass
class ApprovalRequest(_DictMixin):
    """What the HITL gate shows the user before anything leaves the machine."""

    deliverable_id: str
    event_id: str
    pr_key: str
    kind: str
    summary: str
    patch: str | None = None
    comment_draft: str | None = None
    evidence: list[dict[str, Any]] = field(default_factory=list)
    tone: str = Tone.CONCISE_TECHNICAL_EN.value
    requires_approval: list[str] = field(default_factory=list)
    allowed_decisions: list[str] = field(
        default_factory=lambda: [Decision.APPROVED.value, Decision.EDITED.value,
                                 Decision.REJECTED.value])


@dataclass
class ApprovalAnswer(_DictMixin):
    """User's answer to the gate: APPROVE / EDIT / REJECT (+ optional text)."""

    decision: str
    edited_comment: str | None = None
    edited_patch: str | None = None
    feedback: str | None = None
    decided_at: str = field(default_factory=utcnow_iso)

    @classmethod
    def from_any(cls, value: "ApprovalAnswer | dict[str, Any] | None") -> "ApprovalAnswer | None":
        if value is None:
            return None
        if isinstance(value, cls):
            return value
        return cls(
            decision=normalize_decision(value.get("decision", "")),
            edited_comment=value.get("edited_comment"),
            edited_patch=value.get("edited_patch"),
            feedback=value.get("feedback"),
            decided_at=value.get("decided_at") or utcnow_iso(),
        )


#: The design document writes the gate answers as [APPROVE] / [EDIT] / [REJECT];
#: the state store records the resulting decisions.  Accept both spellings.
_DECISION_ALIASES = {
    "APPROVE": Decision.APPROVED.value,
    "APPROVED": Decision.APPROVED.value,
    "EDIT": Decision.EDITED.value,
    "EDITED": Decision.EDITED.value,
    "REJECT": Decision.REJECTED.value,
    "REJECTED": Decision.REJECTED.value,
}


def normalize_decision(value: str) -> str:
    key = str(value or "").strip().upper()
    return _DECISION_ALIASES.get(key, key)


@dataclass
class ActionResult(_DictMixin):
    """Outcome of an approved external action (dry-run in replay mode)."""

    action_type: str
    target: str
    status: str                  # simulated | skipped | failed
    mode: str = "dry_run"
    body: str | None = None
    detail: str = ""
    executed_at: str = field(default_factory=utcnow_iso)


# --------------------------------------------------------------------------
# one execution record (the "실행 기록 5건" artefact)
# --------------------------------------------------------------------------
@dataclass
class RunRecord(_DictMixin):
    run_id: str
    case_id: int | str
    case_title: str
    engine: str
    profile_name: str
    event: dict[str, Any]
    stage_reached: str
    final_decision: str
    reason_code: str | None = None
    reason: str = ""
    gate: dict[str, Any] | None = None
    triage: dict[str, Any] | None = None
    deliverable: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    action: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    plan: list[str] = field(default_factory=list)
    state_trail: list[dict[str, Any]] = field(default_factory=list)
    state_snapshot: dict[str, Any] = field(default_factory=dict)
    trace: dict[str, Any] = field(default_factory=dict)
    durations_ms: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
