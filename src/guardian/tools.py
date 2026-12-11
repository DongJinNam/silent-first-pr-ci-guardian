"""Read-only tools used by the agent stage (§3 step 2).

The four required tools are

  * ``get_pr_metadata(repo, pr_number)``
  * ``read_pr_diff(repo, pr_number, file_filter)``
  * ``read_ci_failure_log(repo, run_id)``
  * ``read_user_profile()`` / ``read_action_history(pr_key)``

In replay mode they are served by :class:`FixtureStore`, which reads
``fixtures/events.json``.  The tools are intentionally read-only: anything that
can change GitHub state lives behind the approval gate in ``actions.py``.
``FixtureStore`` is the single seam where a live GitHub adapter (``gh`` CLI or
PyGithub) would be plugged in without touching the agent.
"""

from __future__ import annotations

import difflib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import UserProfile


class ToolError(RuntimeError):
    """Raised when a read-only tool cannot answer (unknown PR, run, ...)."""


# --------------------------------------------------------------------------
# tool call recording (feeds the LangSmith-style local trace in the run log)
# --------------------------------------------------------------------------
@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    summary: str
    duration_ms: float
    ok: bool = True


class ToolRecorder:
    """Collects every tool call so a run record can prove what was read."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    def record(self, name: str, args: dict[str, Any], summary: str,
               duration_ms: float, ok: bool = True) -> None:
        self.calls.append(ToolCall(name=name, args=args, summary=summary,
                                   duration_ms=round(duration_ms, 2), ok=ok))

    def to_dicts(self) -> list[dict[str, Any]]:
        return [
            {"name": c.name, "args": c.args, "summary": c.summary,
             "duration_ms": c.duration_ms, "ok": c.ok}
            for c in self.calls
        ]

    def names(self) -> list[str]:
        return [c.name for c in self.calls]


# --------------------------------------------------------------------------
# fixture backed source of GitHub truth
# --------------------------------------------------------------------------
class FixtureStore:
    """Replays the GitHub API surface the agent needs from a JSON snapshot."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        with self.path.open("r", encoding="utf-8") as handle:
            self.data: dict[str, Any] = json.load(handle)
        self.pull_requests: dict[str, Any] = self.data.get("pull_requests", {})
        self.scenarios: list[dict[str, Any]] = self.data.get("scenarios", [])
        self.profile_paths: dict[str, str] = self.data.get("profiles", {})

    # -- lookups -----------------------------------------------------------
    def pr(self, repo: str, pr_number: int) -> dict[str, Any]:
        key = f"{repo}#{pr_number}"
        if key not in self.pull_requests:
            raise ToolError(
                f"unknown PR {key}; fixture knows {len(self.pull_requests)} PRs")
        return self.pull_requests[key]

    def file(self, repo: str, pr_number: int, path: str) -> dict[str, Any]:
        for entry in self.pr(repo, pr_number)["files"]:
            if entry["path"] == path:
                return entry
        raise ToolError(f"{repo}#{pr_number} does not change {path}")


def _unified_diff(path: str, base: str | None, head: str | None) -> str:
    base_lines = (base or "").splitlines(keepends=True)
    head_lines = (head or "").splitlines(keepends=True)
    fromfile = "/dev/null" if base is None else f"a/{path}"
    tofile = "/dev/null" if head is None else f"b/{path}"
    return "".join(difflib.unified_diff(base_lines, head_lines,
                                        fromfile=fromfile, tofile=tofile, n=3))


def _excerpt(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n… [truncated]", True


# --------------------------------------------------------------------------
# the tools
# --------------------------------------------------------------------------
class GuardianTools:
    """Read-only tools bound to one fixture store, profile and state DB."""

    def __init__(self, store: FixtureStore, profile: UserProfile,
                 state_db: Any, recorder: ToolRecorder | None = None) -> None:
        self.store = store
        self.profile = profile
        self.state_db = state_db
        self.recorder = recorder or ToolRecorder()

    def set_profile(self, profile: UserProfile) -> None:
        self.profile = profile

    # -- 1. metadata -------------------------------------------------------
    def get_pr_metadata(self, repo: str, pr_number: int) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            pr = self.store.pr(repo, pr_number)
            metadata = dict(pr["metadata"])
            metadata["pr_key"] = f"{repo}#{pr_number}"
            metadata["checks"] = list(pr.get("checks", []))
            metadata["comment_count"] = len(pr.get("comments", []))
        except ToolError as exc:
            self.recorder.record("get_pr_metadata",
                                 {"repo": repo, "pr_number": pr_number},
                                 f"error: {exc}",
                                 (time.perf_counter() - started) * 1000, ok=False)
            raise
        self.recorder.record(
            "get_pr_metadata", {"repo": repo, "pr_number": pr_number},
            f"state={metadata.get('state')} merged={metadata.get('merged')} "
            f"author={metadata.get('author')} "
            f"files={metadata.get('changed_files')}",
            (time.perf_counter() - started) * 1000)
        return metadata

    # -- 2. diff -----------------------------------------------------------
    def read_pr_diff(self, repo: str, pr_number: int,
                     file_filter: str | None = None,
                     include_content: bool = False,
                     max_diff_chars: int = 12_000) -> dict[str, Any]:
        started = time.perf_counter()
        pr = self.store.pr(repo, pr_number)
        files: list[dict[str, Any]] = []
        for entry in pr["files"]:
            path = entry["path"]
            if file_filter and not _matches(path, file_filter):
                continue
            diff = _unified_diff(path, entry.get("base_content"),
                                 entry.get("head_content"))
            item = {
                "path": path,
                "status": entry.get("status", "modified"),
                "additions": sum(1 for line in diff.splitlines()
                                 if line.startswith("+") and not line.startswith("+++")),
                "deletions": sum(1 for line in diff.splitlines()
                                 if line.startswith("-") and not line.startswith("---")),
                "diff": diff,
            }
            if include_content:
                item["head_content"] = entry.get("head_content")
            files.append(item)
        total = sum(len(f["diff"]) for f in files)
        truncated = total > max_diff_chars
        if truncated:  # keep the record honest about what was actually read
            budget = max_diff_chars
            for item in files:
                item["diff"], cut = _excerpt(item["diff"], max(200, budget))
                budget = max(200, budget - len(item["diff"]))
                if cut:
                    item["truncated"] = True
        self.recorder.record(
            "read_pr_diff",
            {"repo": repo, "pr_number": pr_number, "file_filter": file_filter,
             "include_content": include_content},
            f"files={[f['path'] for f in files]} truncated={truncated}",
            (time.perf_counter() - started) * 1000)
        return {"pr_key": f"{repo}#{pr_number}", "files": files,
                "truncated": truncated}

    # -- 3. CI log ---------------------------------------------------------
    def read_ci_failure_log(self, repo: str, run_id: str,
                            max_chars: int = 6_000) -> dict[str, Any]:
        started = time.perf_counter()
        pr_numbers = [key for key in self.store.pull_requests
                      if key.startswith(f"{repo}#")]
        run: dict[str, Any] | None = None
        for key in pr_numbers:
            candidate = self.store.pull_requests[key].get("ci_runs", {}).get(run_id)
            if candidate:
                run = candidate
                break
        if run is None:
            self.recorder.record("read_ci_failure_log",
                                 {"repo": repo, "run_id": run_id},
                                 f"error: unknown run {run_id}",
                                 (time.perf_counter() - started) * 1000, ok=False)
            raise ToolError(f"unknown CI run {run_id} in {repo}")

        log, cut = _excerpt(run.get("log", ""), max_chars)
        keywords = self.profile.flaky_keywords_in(run.get("log", ""))
        self.recorder.record(
            "read_ci_failure_log", {"repo": repo, "run_id": run_id},
            f"workflow={run.get('workflow')} job={run.get('job')} "
            f"conclusion={run.get('conclusion')} flaky_keywords={keywords}",
            (time.perf_counter() - started) * 1000)
        return {
            "run_id": run_id,
            "workflow": run.get("workflow"),
            "job": run.get("job"),
            "conclusion": run.get("conclusion"),
            "head_sha": run.get("head_sha"),
            "failed_step": run.get("failed_step"),
            "error_lines": run.get("error_lines", []),
            "matched_flaky_keywords": keywords,
            "log": log,
            "truncated": cut,
        }

    # -- 4. profile + history ---------------------------------------------
    def read_user_profile(self) -> dict[str, Any]:
        started = time.perf_counter()
        payload = self.profile.to_dict()
        self.recorder.record(
            "read_user_profile", {},
            f"tone={self.profile.draft_tone} "
            f"priority_repos={len(self.profile.priority_repos)} "
            f"threshold={self.profile.silence_threshold}",
            (time.perf_counter() - started) * 1000)
        return payload

    def read_action_history(self, pr_key: str, limit: int = 10) -> dict[str, Any]:
        started = time.perf_counter()
        records = self.state_db.action_history(pr_key, limit=limit)
        rejected = self.state_db.rejected_patterns(pr_key)
        self.recorder.record(
            "read_action_history", {"pr_key": pr_key, "limit": limit},
            f"decisions={len(records)} rejected_patterns={len(rejected)}",
            (time.perf_counter() - started) * 1000)
        return {
            "pr_key": pr_key,
            "entries": [record.to_dict() for record in records],
            "rejected_patterns": [pattern.to_dict() for pattern in rejected],
        }


def _matches(path: str, file_filter: str) -> bool:
    """``file_filter`` accepts a glob, a directory prefix or an exact path."""

    if not file_filter:
        return True
    if any(char in file_filter for char in "*?["):
        from fnmatch import fnmatch
        return fnmatch(path, file_filter)
    return path == file_filter or path.startswith(file_filter.rstrip("/") + "/")


def build_tools(fixtures_path: str | Path, profile: UserProfile,
                state_db: Any,
                recorder: ToolRecorder | None = None) -> tuple[GuardianTools, FixtureStore]:
    store = FixtureStore(fixtures_path)
    return GuardianTools(store, profile, state_db, recorder), store
