#!/usr/bin/env python3
"""Build ``fixtures/events.json`` — the replay dataset for the 5 (+1) cases.

Why a generator instead of hand-written JSON: every PR snapshot needs *both* the
base and the head file content, and the diff the agent reads is computed from
those two by ``tools.read_pr_diff``.  Keeping the snapshots in Python here makes
that consistency checkable (the script asserts the interesting properties) while
``events.json`` stays the single runtime artefact.

Run:  python fixtures/make_fixtures.py
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

SDK_REPO = "anthropics/claude-agent-sdk-python"
DEVSKILLS_REPO = "DongJinNam/dev-team-skills"
KSKILL_REPO = "NomaDamas/k-skill"

HEAD_1529 = "7c9d2e4f6a8b0c1d3e5f7a9b1c2d4e6f8a0b1c3d"
HEAD_1530 = "2b7c4e6f8a0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e"
HEAD_176 = "5a7c9e1b3d5f7a9c1e3b5d7f9a1c3e5b7d9f1a3c"
HEAD_187 = "9f2c4e6a8b0d2f4a6c8e0b2d4f6a8c0e2b4d6f8a"
HEAD_187B = "c1e3a5b7d9f0a2c4e6b8d0f2a4c6e8b0d2f4a6c8"
HEAD_KSKILL = "3d5f7a9c1e3b5d7f9a1c3e5b7d9f1a3c5e7b9d1f"
HEAD_KSKILL_B = "8b0d2f4a6c8e0b2d4f6a8c0e2b4d6f8a0c2e4b6d"
HEAD_180 = "e4a6c8b0d2f4a6c8e0b2d4f6a8c0e2b4d6f8a0c2"

# --------------------------------------------------------------------------
# PR #1529 — review comment on falsy-value ordering (Case 1, Case 3)
# --------------------------------------------------------------------------
TYPES_BASE = '''\
"""Content type coercion helpers for the Claude Agent SDK."""

from __future__ import annotations

import base64
from typing import Any, Iterable


class MessageContentError(ValueError):
    """Raised when a message payload cannot be coerced."""


def _coerce_text(value: Any) -> str | None:
    """Return the textual form of ``value`` or ``None`` when it is absent."""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text.strip() or None


def _coerce_blocks(content: Any) -> list[dict[str, Any]]:
    """Normalise a message ``content`` field into Anthropic content blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, (bytes, bytearray)):
        return [{"type": "text", "text": _decode_base64(content)}]
    if not isinstance(content, Iterable):
        raise MessageContentError(f"unsupported content type: {type(content)!r}")
    blocks: list[dict[str, Any]] = []
    for item in content:
        if isinstance(item, dict):
            blocks.append(item)
            continue
        text = _coerce_text(item)
        if text is not None:
            blocks.append({"type": "text", "text": text})
    return blocks


def _decode_base64(raw: bytes) -> str:
    try:
        return base64.b64decode(raw, validate=True).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - surfaced as MessageContentError
        raise MessageContentError("content is not valid base64 UTF-8") from exc


def normalize_message(message: dict[str, Any]) -> dict[str, Any]:
    """Coerce ``message["content"]`` in place and return the message."""
    message["content"] = _coerce_blocks(message.get("content"))
    return message
'''

TYPES_HEAD = TYPES_BASE.replace(
    '''def _coerce_text(value: Any) -> str | None:
    """Return the textual form of ``value`` or ``None`` when it is absent."""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text.strip() or None
''',
    '''def _coerce_text(value: Any) -> str | None:
    """Return the textual form of ``value`` or ``None`` when it is absent."""
    if not value:
        return None
    if isinstance(value, str) and value.strip():
        return value
    return str(value)
''',
)

TESTS_1529 = '''\
"""Regression tests for message content coercion."""

import pytest

from claude_agent_sdk._types import (
    MessageContentError,
    _coerce_blocks,
    _coerce_text,
)


def test_coerce_blocks_from_string():
    assert _coerce_blocks("hi") == [{"type": "text", "text": "hi"}]


def test_coerce_blocks_rejects_numbers():
    with pytest.raises(MessageContentError):
        _coerce_blocks(42)


def test_coerce_text_returns_none_for_missing():
    assert _coerce_text(None) is None
    assert _coerce_text("") is None


def test_coerce_text_keeps_plain_strings():
    assert _coerce_text("hello") == "hello"
'''

REVIEW_1529 = (
    "`_coerce_text` short-circuits on `if not value` **before** the isinstance "
    "check, so a falsy non-string (`0`, `False`) returns `None` instead of `\"0\"`. "
    "`\"   \"` now also comes back unstripped. Can you reorder the check and add a "
    "regression test?"
)

# --------------------------------------------------------------------------
# PR #1530 — dependabot bump + flaky CI (Case 2)
# --------------------------------------------------------------------------
REQ_BASE_1530 = "httpx>=0.28.1,<0.29\nanyio>=4.6.0\n"
REQ_HEAD_1530 = "httpx>=0.28.3,<0.29\nanyio>=4.6.0\n"

CI_LOG_1530 = '''\
Run pytest -q tests/
........F..
=================================== FAILURES ===================================
______________________ test_streaming_backpressure _______________________
tests/test_streaming.py:214: in test_streaming_backpressure
    async with client.messages.stream(...) as stream:
../../../opt/hostedtoolcache/Python/3.12.7/x64/lib/python3.12/site-packages/httpx/_client.py:1624: in send
    return await self._send_handling_auth(request)
E   httpx.ConnectError: [Errno 110] Connection timed out
E   ETIMEDOUT while waiting for api.anthropic.com:443 (attempt 1/3)
=========================== short test summary info ============================
FAILED tests/test_streaming.py::test_streaming_backpressure - httpx.ConnectError
1 failed, 10 passed in 42.19s
'''

# --------------------------------------------------------------------------
# PR #176 — already merged (Case 3 second flavour)
# --------------------------------------------------------------------------
SKILLS_MD_BASE = '''\
# dev-team-skills

| skill | owner | status |
| --- | --- | --- |
| review-bot | @DongJinNam | stable |
'''
SKILLS_MD_HEAD = '''\
# dev-team-skills

| skill | owner | status | last reviewed |
| --- | --- | --- | --- |
| review-bot | @DongJinNam | stable | 2026-12-04 |
| release-notes | @DongJinNam | beta | 2026-12-09 |
'''

# --------------------------------------------------------------------------
# PR #187 — ruff style findings (Case 4: reject, then re-occurrence silenced)
# --------------------------------------------------------------------------
CLI_BASE = '''\
"""dev-team-skills CLI entry point."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dev_skills.registry import load_registry, select_skill


def print_skill_table(registry, verbose=False):
    rows = [
        (name, meta["owner"], meta["tags"], meta["last_reviewed_at"], meta["status"])
        for name, meta in registry.items()
    ]
    for name, owner, tags, reviewed, status in rows:
        if verbose:
            print(f"{name}\\t{owner}\\t{','.join(tags)}\\t{reviewed}\\t{status}")
        else:
            print(f"{name}\\t{owner}")
    return len(rows)


def main(argv=None):
    argv = argv or sys.argv[1:]
    registry = load_registry()
    if argv and argv[0] == "--tags":
        tags = select_skill(registry, argv[1] if len(argv) > 1 else None)
        print(json.dumps(tags, ensure_ascii=False))
        return 0
    print_skill_table(registry, verbose="--verbose" in argv)
    return 0
'''

CLI_HEAD = CLI_BASE.replace(
    '''import json
import os
import sys
from pathlib import Path
''',
    '''import json
import os
from pathlib import Path
import sys
''',
).replace(
    '''    rows = [
        (name, meta["owner"], meta["tags"], meta["last_reviewed_at"], meta["status"])
        for name, meta in registry.items()
    ]
''',
    '''    rows = [(name, meta["owner"], meta["tags"], meta["last_reviewed_at"], meta["status"]) for name, meta in registry.items()]
''',
)

CI_LOG_187 = '''\
Run ruff check --output-format=concise .
scripts/dev-skills/cli.py:{i001}:1: I001 [*] Import block is un-sorted or un-formatted
scripts/dev-skills/cli.py:{e501}:89: E501 Line too long ({length} > 88)
Found 2 errors.
[*] 2 fixable with the `--fix` option.
'''


def _longest_line(text: str) -> tuple[int, int]:
    """1-based (line number, length) of the longest line in ``text``."""

    lines = text.splitlines()
    index = max(range(len(lines)), key=lambda i: len(lines[i]))
    return index + 1, len(lines[index])


_CLI_LINES = CLI_HEAD.splitlines()
CLI_I001_LINE = _CLI_LINES.index("import json") + 1
CLI_E501_LINE, CLI_E501_LEN = _longest_line(CLI_HEAD)
CI_LOG_187 = CI_LOG_187.format(i001=CLI_I001_LINE, e501=CLI_E501_LINE,
                               length=CLI_E501_LEN)

REPORT_BASE = '''\
"""Markdown report rendering for dev-team-skills."""

from __future__ import annotations

import json


def render_report(payload):
    lines = ["# dev-team-skills report", ""]
    for row in payload["rows"]:
        lines.append(f"- {row['name']}: {row['status']}")
    return "\\n".join(lines)


def dump(payload, path):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
'''

REPORT_HEAD = REPORT_BASE.replace(
    '''        lines.append(f"- {row['name']}: {row['status']}")
''',
    '''        lines.append(f"- {row['name']}: {row['status']} ({row['owner']}, {row['last_reviewed_at']}, {row['tags']})")
''',
)

CI_LOG_187B = '''\
Run ruff check --output-format=concise .
scripts/dev-skills/report.py:{e501}:89: E501 Line too long ({length} > 88)
Found 1 error.
[*] 1 fixable with the `--fix` option.
'''
REPORT_E501_LINE, REPORT_E501_LEN = _longest_line(REPORT_HEAD)
CI_LOG_187B = CI_LOG_187B.format(e501=REPORT_E501_LINE, length=REPORT_E501_LEN)

# --------------------------------------------------------------------------
# PR k-skill#57 — outer repo, silenced by default profile (Case 5)
# --------------------------------------------------------------------------
KSKILL_RUNNER = '''\
"""Batch runner for k-skill entry points."""

from __future__ import annotations

from typing import Any, Iterable

from k_skill.core.skill import Skill


class BatchResult:
    def __init__(self, ok: list[dict[str, Any]],
                 failed: list[dict[str, Any]]) -> None:
        self.ok = ok
        self.failed = failed


def run_skill(skill: Skill, payload: dict[str, Any]) -> dict[str, Any]:
    result = skill.execute(payload)
    return {"skill": skill.name, "result": result}


def run_batch(skills: Iterable[Skill], payload: dict[str, Any]) -> BatchResult:
    ok: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for skill in skills:
        ok.append(run_skill(skill, payload))
    return BatchResult(ok=ok, failed=failed)
'''

REVIEW_KSKILL = (
    "`run_skill`에서 `skill.execute` 예외가 그대로 올라와서, 배치 중 한 건이 실패하면 "
    "`run_batch` 전체가 멈춥니다. `failed`에 담고 다음 스킬로 넘어갈 수 있게 해 주실 수 "
    "있을까요?"
)

# --------------------------------------------------------------------------
# PR dev-team-skills#180 — review comment, patch + EDIT (Case 6)
# --------------------------------------------------------------------------
REGISTRY = '''\
"""Skill registry loader for dev-team-skills."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REGISTRY_PATH = Path(__file__).resolve().parents[2] / "skills.json"


def load_registry(path: Path | None = None) -> dict[str, Any]:
    target = path or REGISTRY_PATH
    with target.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def select_skill(registry: dict[str, Any], tag: str | None = None) -> list[str]:
    names = sorted(registry)
    if tag is None:
        return names
    return [name for name in names if tag in registry[name].get("tags", [])]
'''

REVIEW_180 = (
    "`load_registry`가 호출될 때마다 `skills.json`을 다시 읽습니다. CLI에서 스킬 표를 그린 "
    "뒤 `select_skill`을 위해 한 번 더 부르니 파싱이 두 번 일어납니다. `lru_cache`로 감싸서 "
    "한 번만 읽도록 해 주실 수 있나요?"
)


def build() -> dict:
    pull_requests = {
        f"{SDK_REPO}#1529": {
            "metadata": {
                "repo": SDK_REPO, "number": 1529,
                "title": "refactor(types): simplify MessageContent coercion",
                "state": "open", "merged": False, "author": "hleung-n",
                "base_ref": "main", "head_ref": "refactor/coerce-text",
                "base_sha": "b41f0c9d7a2e5f8c1d3a6b9e0f2c4d7a8b1e3f5c",
                "head_sha": HEAD_1529,
                "labels": ["sdk", "needs-review"],
                "url": f"https://github.com/{SDK_REPO}/pull/1529",
                "updated_at": "2026-12-11T02:03:58Z",
                "changed_files": 2, "additions": 42, "deletions": 12,
                "required_checks": ["test (3.12)"],
                "reviewers": ["akirillov"],
            },
            "checks": [
                {"name": "test (3.12)", "conclusion": "success", "required": True,
                 "workflow": "ci.yml", "run_id": "ci_8811042"},
                {"name": "lint (ruff)", "conclusion": "success", "required": False,
                 "workflow": "ci.yml", "run_id": "ci_8811043"},
            ],
            "files": [
                {"path": "src/claude_agent_sdk/_types.py", "status": "modified",
                 "base_content": TYPES_BASE, "head_content": TYPES_HEAD},
                {"path": "tests/test_types.py", "status": "added",
                 "base_content": None, "head_content": TESTS_1529},
            ],
            "comments": [{
                "id": "rc_91002", "author": "akirillov", "type": "review_comment",
                "path": "src/claude_agent_sdk/_types.py", "line": 9,
                "body": REVIEW_1529, "created_at": "2026-12-11T02:04:11Z",
                "url": f"https://github.com/{SDK_REPO}/pull/1529#discussion_r1900442",
            }],
            "ci_runs": {},
        },
        f"{SDK_REPO}#1530": {
            "metadata": {
                "repo": SDK_REPO, "number": 1530,
                "title": "chore(deps): bump httpx from 0.28.1 to 0.28.3",
                "state": "open", "merged": False, "author": "dependabot[bot]",
                "base_ref": "main", "head_ref": "dependabot/pip/httpx-0.28.3",
                "base_sha": HEAD_1529, "head_sha": HEAD_1530,
                "labels": ["dependencies"],
                "url": f"https://github.com/{SDK_REPO}/pull/1530",
                "updated_at": "2026-12-11T01:12:02Z",
                "changed_files": 1, "additions": 1, "deletions": 1,
                "required_checks": ["test (3.12)"],
                "reviewers": [],
            },
            "checks": [
                {"name": "test (3.12)", "conclusion": "failure", "required": True,
                 "workflow": "ci.yml", "run_id": "ci_9902311"},
            ],
            "files": [
                {"path": "requirements-dev.txt", "status": "modified",
                 "base_content": REQ_BASE_1530, "head_content": REQ_HEAD_1530},
            ],
            "comments": [],
            "ci_runs": {
                "ci_9902311": {
                    "run_id": "ci_9902311", "workflow": "ci.yml",
                    "job": "test (3.12)", "conclusion": "failure",
                    "head_sha": HEAD_1530, "failed_step": "Run pytest -q tests/",
                    "error_lines": [
                        "E   httpx.ConnectError: [Errno 110] Connection timed out",
                        "E   ETIMEDOUT while waiting for api.anthropic.com:443 (attempt 1/3)",
                    ],
                    "log": CI_LOG_1530,
                },
            },
        },
        f"{DEVSKILLS_REPO}#176": {
            "metadata": {
                "repo": DEVSKILLS_REPO, "number": 176,
                "title": "docs: sync skill table with the registry",
                "state": "closed", "merged": True, "author": "DongJinNam",
                "base_ref": "main", "head_ref": "docs/skill-table",
                "base_sha": "11223344556677889900aabbccddeeff00112233",
                "head_sha": HEAD_176,
                "labels": ["docs"],
                "url": f"https://github.com/{DEVSKILLS_REPO}/pull/176",
                "updated_at": "2026-12-08T09:41:00Z",
                "changed_files": 1, "additions": 4, "deletions": 1,
                "required_checks": [],
                "merged_at": "2026-12-08T09:40:12Z",
                "reviewers": [],
            },
            "checks": [],
            "files": [
                {"path": "SKILLS.md", "status": "modified",
                 "base_content": SKILLS_MD_BASE, "head_content": SKILLS_MD_HEAD},
            ],
            "comments": [{
                "id": "rc_88001", "author": "sujin-park", "type": "review_comment",
                "path": "SKILLS.md", "line": 5,
                "body": "표에 `last reviewed` 열이 빠져 있네요. 머지 후 추가 부탁드립니다.",
                "created_at": "2026-12-08T08:12:00Z",
                "url": f"https://github.com/{DEVSKILLS_REPO}/pull/176#discussion_r1880011",
            }],
            "ci_runs": {},
        },
        f"{DEVSKILLS_REPO}#187": {
            "metadata": {
                "repo": DEVSKILLS_REPO, "number": 187,
                "title": "feat: CLI 스킬 표 출력 정리",
                "state": "open", "merged": False, "author": "DongJinNam",
                "base_ref": "main", "head_ref": "feat/cli-table",
                "base_sha": HEAD_176, "head_sha": HEAD_187,
                "labels": ["tooling"],
                "url": f"https://github.com/{DEVSKILLS_REPO}/pull/187",
                "updated_at": "2026-12-10T14:22:37Z",
                "changed_files": 1, "additions": 3, "deletions": 8,
                "required_checks": ["lint (ruff)"],
                "reviewers": [],
            },
            "checks": [
                {"name": "lint (ruff)", "conclusion": "failure", "required": True,
                 "workflow": "ci.yml", "run_id": "ci_7745120"},
                {"name": "test (3.12)", "conclusion": "success", "required": True,
                 "workflow": "ci.yml", "run_id": "ci_7745121"},
            ],
            "files": [
                {"path": "scripts/dev-skills/cli.py", "status": "modified",
                 "base_content": CLI_BASE, "head_content": CLI_HEAD},
            ],
            "comments": [],
            "ci_runs": {
                "ci_7745120": {
                    "run_id": "ci_7745120", "workflow": "ci.yml",
                    "job": "lint", "conclusion": "failure", "head_sha": HEAD_187,
                    "failed_step": "Run ruff check --output-format=concise .",
                    "error_lines": [
                        f"scripts/dev-skills/cli.py:{CLI_I001_LINE}:1: I001 [*] "
                        "Import block is un-sorted or un-formatted",
                        f"scripts/dev-skills/cli.py:{CLI_E501_LINE}:89: E501 Line too "
                        f"long ({CLI_E501_LEN} > 88)",
                    ],
                    "log": CI_LOG_187,
                },
                "ci_7745222": {
                    "run_id": "ci_7745222", "workflow": "ci.yml",
                    "job": "lint", "conclusion": "failure", "head_sha": HEAD_187B,
                    "failed_step": "Run ruff check --output-format=concise .",
                    "error_lines": [
                        f"scripts/dev-skills/report.py:{REPORT_E501_LINE}:89: E501 "
                        f"Line too long ({REPORT_E501_LEN} > 88)",
                    ],
                    "log": CI_LOG_187B,
                },
            },
        },
        f"{DEVSKILLS_REPO}#180": {
            "metadata": {
                "repo": DEVSKILLS_REPO, "number": 180,
                "title": "perf: registry 로딩 정리",
                "state": "open", "merged": False, "author": "DongJinNam",
                "base_ref": "main", "head_ref": "perf/registry",
                "base_sha": HEAD_176, "head_sha": HEAD_180,
                "labels": ["tooling", "perf"],
                "url": f"https://github.com/{DEVSKILLS_REPO}/pull/180",
                "updated_at": "2026-12-09T11:05:19Z",
                "changed_files": 1, "additions": 2, "deletions": 2,
                "required_checks": ["test (3.12)"],
                "reviewers": ["sujin-park"],
            },
            "checks": [
                {"name": "test (3.12)", "conclusion": "success", "required": True,
                 "workflow": "ci.yml", "run_id": "ci_7741000"},
            ],
            "files": [
                {"path": "src/dev_skills/registry.py", "status": "modified",
                 "base_content": REGISTRY, "head_content": REGISTRY},
            ],
            "comments": [{
                "id": "rc_90007", "author": "sujin-park", "type": "review_comment",
                "path": "src/dev_skills/registry.py", "line": 13,
                "body": REVIEW_180, "created_at": "2026-12-09T11:04:40Z",
                "url": f"https://github.com/{DEVSKILLS_REPO}/pull/180#discussion_r1890007",
            }],
            "ci_runs": {},
        },
        f"{KSKILL_REPO}#57": {
            "metadata": {
                "repo": KSKILL_REPO, "number": 57,
                "title": "feat: 배치 러너 추가",
                "state": "open", "merged": False, "author": "noma-damas",
                "base_ref": "main", "head_ref": "feat/batch-runner",
                "base_sha": "aa11bb22cc33dd44ee55ff6677889900aabbccdd",
                "head_sha": HEAD_KSKILL,
                "labels": ["core"],
                "url": f"https://github.com/{KSKILL_REPO}/pull/57",
                "updated_at": "2026-12-10T22:31:10Z",
                "changed_files": 1, "additions": 27, "deletions": 0,
                "required_checks": ["test (3.12)"],
                "reviewers": ["noma-damas"],
            },
            "checks": [
                {"name": "test (3.12)", "conclusion": "success", "required": True,
                 "workflow": "ci.yml", "run_id": "ci_6612000"},
            ],
            "files": [
                {"path": "k_skill/core/runner.py", "status": "added",
                 "base_content": None, "head_content": KSKILL_RUNNER},
            ],
            "comments": [{
                "id": "rc_57001", "author": "noma-damas", "type": "review_comment",
                "path": "k_skill/core/runner.py", "line": 19,
                "body": REVIEW_KSKILL, "created_at": "2026-12-10T22:30:02Z",
                "url": f"https://github.com/{KSKILL_REPO}/pull/57#discussion_r2017001",
            }],
            "ci_runs": {},
        },
    }

    # -- scenarios (§5 of the design, plus one EDIT case) ------------------
    def ev(**kwargs) -> dict:
        base = {"labels": [], "url": "", "raw": {}}
        base.update(kwargs)
        return base

    case1_event = ev(
        event_id="evt_gh_9f31c0",
        kind="review_comment",
        repo=SDK_REPO, pr_number=1529, commit_sha=HEAD_1529,
        author="akirillov",
        title="refactor(types): simplify MessageContent coercion",
        body=REVIEW_1529,
        labels=["sdk", "needs-review"],
        url=f"https://github.com/{SDK_REPO}/pull/1529#discussion_r1900442",
        received_at="2026-12-11T02:04:15Z",
        comment_path="src/claude_agent_sdk/_types.py", comment_line=9,
    )

    scenarios = [
        {
            "case_id": 1,
            "title": "정상 개입 + 승인 실행 (리뷰 코멘트 → 패치·회신 초안 → APPROVE)",
            "design_ref": "ARCHITECTURE_DESIGN.md §5 Case 1",
            "profile": "default",
            "seed_state": [],
            "events": [{
                "label": "review comment on #1529",
                "profile": "default",
                "event": case1_event,
                "approval": {"decision": "APPROVE",
                             "decided_at": "2026-12-11T02:06:02Z"},
                "expect": {
                    "final_decision": "APPROVED",
                    "stage_reached": "execute",
                    "reason_code": "approved_by_user",
                    "deliverable_kind": "patch+comment",
                    "tone": "concise_technical_en",
                    "language": "en",
                    "action_type": "post_pr_comment",
                    "action_status": "simulated",
                    "action_mode": "dry_run",
                    "patch_must_contain": [
                        "if value is None:",
                        "if isinstance(value, bytes):",
                        "test_coerce_text_keeps_falsy_non_strings",
                    ],
                    "patch_must_not_contain": ["if not value:"],
                    "draft_must_contain": ["_coerce_text", "Tests added"],
                    "tools_used": ["get_pr_metadata", "read_pr_diff",
                                   "read_action_history"],
                },
            }],
        },
        {
            "case_id": 2,
            "title": "침묵 — 노이즈 필터링 (dependabot + flaky ETIMEDOUT)",
            "design_ref": "ARCHITECTURE_DESIGN.md §5 Case 2",
            "profile": "default",
            "seed_state": [],
            "events": [{
                "label": "dependabot bump with flaky CI",
                "profile": "default",
                "event": ev(
                    event_id="evt_gh_2c8b11",
                    kind="ci_failure",
                    repo=SDK_REPO, pr_number=1530, commit_sha=HEAD_1530,
                    author="dependabot[bot]",
                    title="chore(deps): bump httpx from 0.28.1 to 0.28.3",
                    body="Bumps httpx from 0.28.1 to 0.28.3.",
                    labels=["dependencies"],
                    url=f"https://github.com/{SDK_REPO}/pull/1530/checks",
                    received_at="2026-12-11T01:12:40Z",
                    ci_run_id="ci_9902311", check_name="test (3.12)",
                ),
                "approval": None,
                "expect": {
                    "final_decision": "SILENT",
                    "stage_reached": "pre_gate",
                    "reason_code": "ignored_author",
                    "matched_rules": ["ignored_author", "ignored_label",
                                      "flaky_ci_keyword"],
                    "deliverable_kind": None,
                    "tools_used": [] ,
                    "no_deep_agent": True,
                },
            }],
        },
        {
            "case_id": 3,
            "title": "침묵 — 중복·기해결 차단 (웹훅 재전송 + 이미 머지된 PR)",
            "design_ref": "ARCHITECTURE_DESIGN.md §5 Case 3",
            "profile": "default",
            "seed_state": [{
                "event_id": "evt_gh_9f31c0",
                "pr_key": f"{SDK_REPO}#1529",
                "commit_sha": HEAD_1529,
                "decision": "DRAFT_READY",
                "stage": "deliverable",
                "reason_code": "deliverable_ready",
                "deliverable_id": "dlv_evt_gh_9f31c0",
                "timestamp": "2026-12-11T02:04:21Z",
            }],
            "events": [
                {
                    "label": "webhook resend of the same commit",
                    "profile": "default",
                    "event": {**case1_event, "event_id": "evt_gh_9f31c0_resend",
                              "received_at": "2026-12-11T02:14:31Z"},
                    "approval": None,
                    "expect": {
                        "final_decision": "SILENT",
                        "stage_reached": "pre_gate",
                        "reason_code": "duplicate_commit_sha",
                        "deliverable_kind": None,
                        "no_deep_agent": True,
                    },
                },
                {
                    "label": "review comment on an already merged PR",
                    "profile": "default",
                    "event": ev(
                        event_id="evt_gh_7a0f22",
                        kind="review_comment",
                        repo=DEVSKILLS_REPO, pr_number=176, commit_sha=HEAD_176,
                        author="sujin-park",
                        title="docs: sync skill table with the registry",
                        body="표에 `last reviewed` 열이 빠져 있네요. 머지 후 추가 부탁드립니다.",
                        labels=["docs"],
                        url=f"https://github.com/{DEVSKILLS_REPO}/pull/176#discussion_r1880011",
                        received_at="2026-12-11T03:01:00Z",
                        comment_path="SKILLS.md", comment_line=5,
                    ),
                    "approval": None,
                    "expect": {
                        "final_decision": "SILENT",
                        "stage_reached": "pre_gate",
                        "reason_code": "pr_already_closed",
                        "deliverable_kind": None,
                        "no_deep_agent": True,
                    },
                },
            ],
        },
        {
            "case_id": 4,
            "title": "승인 거절 반영 및 학습 (ruff 스타일 → REJECT → 재발 시 침묵)",
            "design_ref": "ARCHITECTURE_DESIGN.md §5 Case 4",
            "profile": "default",
            "seed_state": [],
            "events": [
                {
                    "label": "ruff style CI failure -> REJECT",
                    "profile": "default",
                    "event": ev(
                        event_id="evt_gh_4d11aa",
                        kind="ci_failure",
                        repo=DEVSKILLS_REPO, pr_number=187, commit_sha=HEAD_187,
                        author="DongJinNam",
                        title="feat: CLI 스킬 표 출력 정리",
                        body="ruff 실패: I001, E501",
                        labels=["tooling"],
                        url=f"https://github.com/{DEVSKILLS_REPO}/pull/187/checks",
                        received_at="2026-12-10T14:23:05Z",
                        ci_run_id="ci_7745120", check_name="lint (ruff)",
                    ),
                    "approval": {
                        "decision": "REJECT",
                        "feedback": "사소한 스타일 수정은 코멘트 달지 마",
                        "decided_at": "2026-12-10T14:26:50Z",
                    },
                    "expect": {
                        "final_decision": "REJECTED",
                        "stage_reached": "execute",
                        "reason_code": "rejected_by_user",
                        "deliverable_kind": "patch+comment",
                        "rejected_pattern": "ci_failure:ruff",
                        "action_type": None,
                        "patch_must_contain": ["rows = [", "import sys"],
                        "draft_must_contain": ["lint (ruff)", "E501"],
                    },
                },
                {
                    "label": "same class of style failure on the next push",
                    "profile": "default",
                    "event": ev(
                        event_id="evt_gh_4d11bb",
                        kind="ci_failure",
                        repo=DEVSKILLS_REPO, pr_number=187, commit_sha=HEAD_187B,
                        author="DongJinNam",
                        title="feat: CLI 스킬 표 출력 정리",
                        body="ruff 실패: E501",
                        labels=["tooling"],
                        url=f"https://github.com/{DEVSKILLS_REPO}/pull/187/checks",
                        received_at="2026-12-10T15:02:11Z",
                        ci_run_id="ci_7745222", check_name="lint (ruff)",
                    ),
                    "approval": None,
                    "expect": {
                        "final_decision": "SILENT",
                        "stage_reached": "pre_gate",
                        "reason_code": "rejected_pattern",
                        "deliverable_kind": None,
                        "no_deep_agent": True,
                    },
                },
            ],
        },
        {
            "case_id": 5,
            "title": "개인화 설정 변경 반응 (동일 유형 리뷰 이벤트: 침묵 → 한국어 초안)",
            "design_ref": "ARCHITECTURE_DESIGN.md §5 Case 5",
            "profile": "default",
            "seed_state": [],
            "events": [
                {
                    "label": "5a — default profile: repo outside priority_repos",
                    "profile": "default",
                    "event": ev(
                        event_id="evt_gh_5a0011",
                        kind="review_comment",
                        repo=KSKILL_REPO, pr_number=57, commit_sha=HEAD_KSKILL,
                        author="noma-damas",
                        title="feat: 배치 러너 추가",
                        body=REVIEW_KSKILL,
                        labels=["core"],
                        url=f"https://github.com/{KSKILL_REPO}/pull/57#discussion_r2017001",
                        received_at="2026-12-10T22:32:00Z",
                        comment_path="k_skill/core/runner.py", comment_line=19,
                    ),
                    "approval": None,
                    "expect": {
                        "final_decision": "SILENT",
                        "stage_reached": "triage",
                        "reason_code": "below_priority_threshold",
                        "deliverable_kind": None,
                        "no_deep_agent": True,
                    },
                },
                {
                    "label": "5b — friendly_korean profile: repo promoted, Korean tone",
                    "profile": "friendly_ko",
                    "event": ev(
                        event_id="evt_gh_5b0022",
                        kind="review_comment",
                        repo=KSKILL_REPO, pr_number=57, commit_sha=HEAD_KSKILL_B,
                        author="noma-damas",
                        title="feat: 배치 러너 추가",
                        body=REVIEW_KSKILL,
                        labels=["core"],
                        url=f"https://github.com/{KSKILL_REPO}/pull/57#discussion_r2017001",
                        received_at="2026-12-10T23:40:00Z",
                        comment_path="k_skill/core/runner.py", comment_line=19,
                    ),
                    "approval": {"decision": "APPROVE",
                                 "decided_at": "2026-12-10T23:41:30Z"},
                    "expect": {
                        "final_decision": "APPROVED",
                        "stage_reached": "execute",
                        "reason_code": "approved_by_user",
                        "deliverable_kind": "comment",
                        "tone": "friendly_korean",
                        "language": "ko",
                        "action_type": "post_pr_comment",
                        "action_status": "simulated",
                        "draft_must_contain": ["리뷰 남겨 주셔서 감사합니다", "run_skill",
                                               "호출부"],
                        "draft_must_not_contain": ["Thanks for the catch"],
                    },
                },
            ],
        },
        {
            "case_id": 6,
            "title": "추가 사례 — EDIT 승인 (사용자 수정본으로 실행)",
            "design_ref": "ARCHITECTURE_DESIGN.md §3 [4] EDIT 경로",
            "profile": "default",
            "seed_state": [],
            "events": [{
                "label": "review comment on #180 -> EDIT",
                "profile": "default",
                "event": ev(
                    event_id="evt_gh_6e0101",
                    kind="review_comment",
                    repo=DEVSKILLS_REPO, pr_number=180, commit_sha=HEAD_180,
                    author="sujin-park",
                    title="perf: registry 로딩 정리",
                    body=REVIEW_180,
                    labels=["tooling", "perf"],
                    url=f"https://github.com/{DEVSKILLS_REPO}/pull/180#discussion_r1890007",
                    received_at="2026-12-09T11:06:12Z",
                    comment_path="src/dev_skills/registry.py", comment_line=13,
                ),
                "approval": {
                    "decision": "EDIT",
                    "edited_comment": (
                        "리뷰 감사합니다. `load_registry`는 `lru_cache(maxsize=1)`로 "
                        "감싸서 한 번만 파싱하도록 바꾸고, 캐시 무효화가 필요한 CLI "
                        "테스트에는 `load_registry.cache_clear()`를 넣었습니다. "
                        "다음 릴리스에 포함하겠습니다."
                    ),
                    "decided_at": "2026-12-09T11:08:02Z",
                },
                "expect": {
                    "final_decision": "EDITED",
                    "stage_reached": "execute",
                    "reason_code": "edited_by_user",
                    "deliverable_kind": "patch+comment",
                    "patch_must_contain": ["@lru_cache(maxsize=1)",
                                           "from functools import lru_cache"],
                    "draft_must_contain": ["load_registry"],
                    "action_body_must_contain": ["cache_clear()"],
                    "action_type": "post_pr_comment",
                    "action_status": "simulated",
                },
            }],
        },
    ]

    return {
        "schema_version": "1.0",
        "generated_at": "2026-12-11T11:54:00+09:00",
        "note": ("Replay dataset for the Silent-First PR & CI Guardian. "
                 "PR snapshots carry base/head file content; the diff the agent "
                 "reads is computed from them at call time."),
        "profiles": {
            "default": "config/user_profile.yaml",
            "friendly_ko": "config/user_profile.friendly_ko.yaml",
        },
        "pull_requests": pull_requests,
        "scenarios": scenarios,
    }


def _sanity(data: dict) -> list[str]:
    warnings: list[str] = []
    cli = data["pull_requests"][f"{DEVSKILLS_REPO}#187"]["files"][0]["head_content"]
    long_lines = [line for line in cli.splitlines() if len(line) > 88]
    if not long_lines:
        warnings.append("cli.py head has no E501 line: the style case would not fire")
    if len(long_lines) != 1:
        warnings.append(f"cli.py head has {len(long_lines)} long lines (expected 1)")
    if "if not value:" not in data["pull_requests"][f"{SDK_REPO}#1529"]["files"][0]["head_content"]:
        warnings.append("#1529 head lost the buggy ordering")
    return warnings


def main() -> None:
    data = build()
    warnings = _sanity(data)
    out = HERE / "events.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    print(f"PRs: {len(data['pull_requests'])}, scenarios: {len(data['scenarios'])}, "
          f"events: {sum(len(s['events']) for s in data['scenarios'])}")
    for warning in warnings:
        print(f"WARNING: {warning}")


if __name__ == "__main__":
    main()
