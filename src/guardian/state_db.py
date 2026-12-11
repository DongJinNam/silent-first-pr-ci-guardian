"""SQLite state store for dedup, silence history and rejection learning (§4.2).

Two tables are required by the design document and two are added to make the
approval flow reproducible across processes:

``processed_events``   append-only decision log (dedup on ``pr_key + commit_sha``)
``rejected_patterns``  what the user said no to, keyed by ``pr_key + pattern_hash``
``pending_approvals``  (ext) drafts waiting for the HITL gate, so a draft survives
                       a restart and can still be approved later
``posted_actions``     (ext) executed (dry-run) actions, for the run records
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import (Decision, DecisionRecord, Event, RejectedPattern,
                     utcnow_iso)

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id       TEXT NOT NULL,
    pr_key         TEXT NOT NULL,
    commit_sha     TEXT NOT NULL DEFAULT '',
    decision       TEXT NOT NULL,
    stage          TEXT NOT NULL DEFAULT '',
    reason_code    TEXT,
    reason         TEXT NOT NULL DEFAULT '',
    deliverable_id TEXT,
    timestamp      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_processed_pr_sha ON processed_events (pr_key, commit_sha);
CREATE INDEX IF NOT EXISTS ix_processed_event  ON processed_events (event_id);

CREATE TABLE IF NOT EXISTS rejected_patterns (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    pr_key            TEXT NOT NULL,
    repo              TEXT NOT NULL DEFAULT '',
    pattern_hash      TEXT NOT NULL,
    pattern_signature TEXT NOT NULL DEFAULT '',
    user_feedback     TEXT NOT NULL DEFAULT '',
    event_id          TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    UNIQUE (pr_key, pattern_hash)
);

CREATE TABLE IF NOT EXISTS pending_approvals (
    deliverable_id TEXT PRIMARY KEY,
    event_id       TEXT NOT NULL,
    pr_key         TEXT NOT NULL,
    commit_sha     TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'pending',
    created_at     TEXT NOT NULL,
    payload        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posted_actions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    deliverable_id TEXT NOT NULL,
    action_type    TEXT NOT NULL,
    target         TEXT NOT NULL DEFAULT '',
    mode           TEXT NOT NULL DEFAULT 'dry_run',
    status         TEXT NOT NULL DEFAULT '',
    body           TEXT,
    detail         TEXT NOT NULL DEFAULT '',
    executed_at    TEXT NOT NULL
);
"""

#: A commit is "already handled" when any of these decisions exists for it.
#: ``SILENT`` counts too: re-alerting about a commit the agent deliberately
#: ignored would be the noise the product exists to remove.
BLOCKING_DECISIONS: tuple[str, ...] = (
    Decision.SILENT.value,
    Decision.DRAFT_READY.value,
    Decision.APPROVED.value,
    Decision.EDITED.value,
    Decision.REJECTED.value,
)


class StateDB:
    """Thin, explicit wrapper around the state database."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path) if path else ":memory:"
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "StateDB":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- processed_events --------------------------------------------------
    def record_event(self, event: Event, decision: str, stage: str,
                     reason_code: str | None = None, reason: str = "",
                     deliverable_id: str | None = None,
                     timestamp: str | None = None) -> DecisionRecord:
        record = DecisionRecord(
            event_id=event.event_id,
            pr_key=event.pr_key,
            commit_sha=event.commit_sha,
            decision=decision,
            stage=stage,
            reason_code=reason_code,
            reason=reason,
            deliverable_id=deliverable_id,
            timestamp=timestamp or utcnow_iso(),
        )
        cursor = self._conn.execute(
            """INSERT INTO processed_events
               (event_id, pr_key, commit_sha, decision, stage, reason_code,
                reason, deliverable_id, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (record.event_id, record.pr_key, record.commit_sha, record.decision,
             record.stage, record.reason_code, record.reason,
             record.deliverable_id, record.timestamp),
        )
        self._conn.commit()
        record.row_id = int(cursor.lastrowid or 0)
        return record

    def seed(self, row: dict[str, Any]) -> None:
        """Insert a prior decision from a scenario's ``seed_state``.

        Used by the replay so Case 3 starts from "this commit was already
        handled" without faking an extra live run.
        """

        self._conn.execute(
            """INSERT INTO processed_events
               (event_id, pr_key, commit_sha, decision, stage, reason_code,
                reason, deliverable_id, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (row.get("event_id", ""), row.get("pr_key", ""),
             row.get("commit_sha", ""), row.get("decision", ""),
             row.get("stage", ""), row.get("reason_code"),
             row.get("reason", ""), row.get("deliverable_id"),
             row.get("timestamp") or utcnow_iso()),
        )
        self._conn.commit()

    def has_event(self, event_id: str) -> DecisionRecord | None:
        row = self._conn.execute(
            "SELECT * FROM processed_events WHERE event_id = ? "
            "ORDER BY id DESC LIMIT 1", (event_id,)).fetchone()
        return _row_to_record(row)

    def find_handled_commit(self, pr_key: str, commit_sha: str) -> DecisionRecord | None:
        """§4.2 core rule: same ``pr_key + commit_sha`` -> no second alert."""

        if not commit_sha:
            return None
        placeholders = ",".join("?" for _ in BLOCKING_DECISIONS)
        row = self._conn.execute(
            f"""SELECT * FROM processed_events
                WHERE pr_key = ? AND commit_sha = ?
                  AND decision IN ({placeholders})
                ORDER BY id DESC LIMIT 1""",
            (pr_key, commit_sha, *BLOCKING_DECISIONS)).fetchone()
        return _row_to_record(row)

    def action_history(self, pr_key: str, limit: int = 20) -> list[DecisionRecord]:
        rows = self._conn.execute(
            "SELECT * FROM processed_events WHERE pr_key = ? "
            "ORDER BY id DESC LIMIT ?", (pr_key, limit)).fetchall()
        return [record for record in (_row_to_record(r) for r in rows) if record]

    # -- rejected_patterns -------------------------------------------------
    def add_rejected_pattern(self, event: Event, user_feedback: str) -> RejectedPattern:
        signature = event.pattern_signature()
        pattern_hash = _sha1(signature)
        self._conn.execute(
            """INSERT INTO rejected_patterns
               (pr_key, repo, pattern_hash, pattern_signature, user_feedback,
                event_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (pr_key, pattern_hash) DO UPDATE SET
                 user_feedback = excluded.user_feedback,
                 created_at = excluded.created_at,
                 event_id = excluded.event_id""",
            (event.pr_key, event.repo, pattern_hash, signature, user_feedback,
             event.event_id, utcnow_iso()),
        )
        self._conn.commit()
        return RejectedPattern(pr_key=event.pr_key, repo=event.repo,
                               pattern_hash=pattern_hash,
                               pattern_signature=signature,
                               user_feedback=user_feedback,
                               event_id=event.event_id)

    def find_rejected_pattern(self, event: Event) -> RejectedPattern | None:
        row = self._conn.execute(
            "SELECT * FROM rejected_patterns WHERE pr_key = ? AND pattern_hash = ?",
            (event.pr_key, _sha1(event.pattern_signature()))).fetchone()
        if row is None:
            return None
        return RejectedPattern(
            pr_key=row["pr_key"], repo=row["repo"],
            pattern_hash=row["pattern_hash"],
            pattern_signature=row["pattern_signature"],
            user_feedback=row["user_feedback"], event_id=row["event_id"],
            created_at=row["created_at"])

    def rejected_patterns(self, pr_key: str | None = None) -> list[RejectedPattern]:
        query = "SELECT * FROM rejected_patterns"
        params: tuple[Any, ...] = ()
        if pr_key:
            query += " WHERE pr_key = ?"
            params = (pr_key,)
        rows = self._conn.execute(query + " ORDER BY id", params).fetchall()
        return [RejectedPattern(
            pr_key=r["pr_key"], repo=r["repo"], pattern_hash=r["pattern_hash"],
            pattern_signature=r["pattern_signature"],
            user_feedback=r["user_feedback"], event_id=r["event_id"],
            created_at=r["created_at"]) for r in rows]

    # -- pending_approvals -------------------------------------------------
    def save_pending(self, deliverable_id: str, event: Event, payload: dict[str, Any]) -> None:
        self._conn.execute(
            """INSERT INTO pending_approvals
               (deliverable_id, event_id, pr_key, commit_sha, status, created_at, payload)
               VALUES (?, ?, ?, ?, 'pending', ?, ?)
               ON CONFLICT (deliverable_id) DO UPDATE SET
                 status = 'pending', payload = excluded.payload""",
            (deliverable_id, event.event_id, event.pr_key, event.commit_sha,
             utcnow_iso(), json.dumps(payload, ensure_ascii=False)),
        )
        self._conn.commit()

    def get_pending(self, deliverable_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM pending_approvals WHERE deliverable_id = ?",
            (deliverable_id,)).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload"])
        payload["_status"] = row["status"]
        payload["_created_at"] = row["created_at"]
        return payload

    def pending_items(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT deliverable_id, event_id, pr_key, commit_sha, status, created_at "
            "FROM pending_approvals ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]

    def resolve_pending(self, deliverable_id: str, status: str) -> None:
        self._conn.execute(
            "UPDATE pending_approvals SET status = ? WHERE deliverable_id = ?",
            (status, deliverable_id))
        self._conn.commit()

    # -- posted_actions ----------------------------------------------------
    def record_action(self, deliverable_id: str, action_type: str, target: str,
                      status: str, mode: str = "dry_run",
                      body: str | None = None, detail: str = "") -> dict[str, Any]:
        executed_at = utcnow_iso()
        self._conn.execute(
            """INSERT INTO posted_actions
               (deliverable_id, action_type, target, mode, status, body, detail, executed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (deliverable_id, action_type, target, mode, status, body, detail,
             executed_at))
        self._conn.commit()
        return {"deliverable_id": deliverable_id, "action_type": action_type,
                "target": target, "status": status, "mode": mode,
                "detail": detail, "executed_at": executed_at}

    def actions(self, deliverable_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM posted_actions"
        params: tuple[Any, ...] = ()
        if deliverable_id:
            query += " WHERE deliverable_id = ?"
            params = (deliverable_id,)
        return [dict(row) for row in
                self._conn.execute(query + " ORDER BY id", params).fetchall()]

    # -- reporting ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Compact dump used in every exported run record (§5 증빙)."""

        return {
            "path": self.path,
            "processed_events": [
                dict(row) for row in self._conn.execute(
                    "SELECT event_id, pr_key, commit_sha, decision, stage, "
                    "reason_code, deliverable_id, timestamp "
                    "FROM processed_events ORDER BY id")],
            "rejected_patterns": [
                dict(row) for row in self._conn.execute(
                    "SELECT pr_key, pattern_signature, pattern_hash, "
                    "user_feedback, created_at FROM rejected_patterns ORDER BY id")],
            "pending_approvals": self.pending_items(),
            "posted_actions": self.actions(),
        }


def _row_to_record(row: sqlite3.Row | None) -> DecisionRecord | None:
    if row is None:
        return None
    return DecisionRecord(
        event_id=row["event_id"], pr_key=row["pr_key"],
        commit_sha=row["commit_sha"], decision=row["decision"],
        stage=row["stage"], reason_code=row["reason_code"],
        reason=row["reason"], deliverable_id=row["deliverable_id"],
        timestamp=row["timestamp"], row_id=row["id"])


def _sha1(text: str) -> str:
    import hashlib
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
