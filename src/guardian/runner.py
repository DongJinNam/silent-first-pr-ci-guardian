"""Replay runner — CLI entry point for the five (+1) execution records.

    python -m guardian.runner list
    python -m guardian.runner replay --out runs/sample
    python -m guardian.runner replay --case 1,4 --engine direct
    python -m guardian.runner resume --state runs/sample/state/case_01 \
        --deliverable-id dlv_evt_gh_9f31c0 --decision APPROVE

``replay`` runs every scenario in ``fixtures/events.json`` against a *fresh* state
database per case (so a demo starts from a known state), drives the approval gate
with the answers recorded in the fixture, and exports one JSON record per event
plus a Markdown summary that can be pasted into the 10-page write-up.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .actions import ActionExecutor
from .agent import (LANGGRAPH_AVAILABLE, DirectEngine, GraphEngine, Pipeline,
                    PipelineSettings, engine_name, initial_state, make_engine)
from .config import PROJECT_ROOT, load_profile, profile_for_scenario
from .models import (ApprovalAnswer, Decision, Deliverable, Event, RunRecord,
                     UserProfile, utcnow_iso)
from .state_db import StateDB
from .tools import FixtureStore, ToolRecorder

LOGGER = logging.getLogger("guardian.runner")
DEFAULT_FIXTURES = PROJECT_ROOT / "fixtures" / "events.json"
DEFAULT_OUT = PROJECT_ROOT / "runs" / "sample"


# --------------------------------------------------------------------------
# replay
# --------------------------------------------------------------------------
def replay(fixtures_path: Path, out_dir: Path, engine_kind: str = "auto",
           state_root: Path | None = None, cases: list[int] | None = None,
           ephemeral: bool = False, profile_override: Path | None = None,
           hold: bool = False) -> dict[str, Any]:
    store = FixtureStore(fixtures_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    trace = _trace_settings()

    scenarios = [s for s in store.scenarios
                 if not cases or int(s["case_id"]) in cases]
    if not scenarios:
        raise SystemExit(f"no scenario matched cases={cases}")

    run_id = "run_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    records: list[RunRecord] = []
    case_meta: list[dict[str, Any]] = []
    tmp_root: Path | None = None
    if ephemeral:
        tmp_root = Path(tempfile.mkdtemp(prefix="guardian_state_"))

    for scenario in scenarios:
        case_id = int(scenario["case_id"])
        case_state = _state_dir(state_root, tmp_root, case_id)
        case_state.mkdir(parents=True, exist_ok=True)
        db = StateDB(case_state / "guardian_state.sqlite")
        try:
            for seed in scenario.get("seed_state") or []:
                db.seed(seed)
            recorder = ToolRecorder()
            executor = ActionExecutor(db, dry_run=True)
            settings = PipelineSettings(engine=engine_kind)
            pipeline = Pipeline(store, db, recorder, executor, settings)
            engine = make_engine(engine_kind, pipeline)
            case_meta.append({
                "case_id": case_id,
                "title": scenario["title"],
                "design_ref": scenario.get("design_ref", ""),
                "engine": engine_name(engine),
                "state_db": str(db.path),
            })
            for index, spec in enumerate(scenario["events"], start=1):
                record = _run_one(scenario, spec, index, pipeline, engine,
                                  store, run_id, profile_override, hold)
                record.state_snapshot = db.snapshot()
                records.append(record)
        finally:
            db.close()

    summary = _assemble(run_id, engine_kind, fixtures_path, records, case_meta, trace)
    _export(out_dir, summary, records, case_meta)
    return summary


def _state_dir(state_root: Path | None, tmp_root: Path | None, case_id: int) -> Path:
    base = state_root or tmp_root or (PROJECT_ROOT / "runs" / "state")
    return base / f"case_{case_id:02d}"


def _run_one(scenario: dict[str, Any], spec: dict[str, Any], index: int,
             pipeline: Pipeline, engine: DirectEngine | GraphEngine,
             store: FixtureStore, run_id: str,
             profile_override: Path | None, hold: bool = False) -> RunRecord:
    event = Event.from_dict(spec["event"])
    profile_name = spec.get("profile") or scenario.get("profile") or "default"
    if profile_override:
        profile: UserProfile = load_profile(profile_override)
        profile_name = f"{profile_name} (override: {profile_override.name})"
    else:
        profile = profile_for_scenario(profile_name, store.profile_paths,
                                       base_dir=PROJECT_ROOT)
    pipeline.begin_event(profile)

    state = engine.run(event, profile, None if hold else spec.get("approval"))

    tool_calls = state.get("tool_calls", [])
    spans = state.get("spans", [])
    durations = {span["node"]: span["duration_ms"] for span in spans
                 if isinstance(span, dict) and "node" in span}
    record = RunRecord(
        run_id=run_id,
        case_id=int(scenario["case_id"]),
        case_title=scenario["title"],
        engine=engine_name(engine),
        profile_name=profile_name,
        event=event.to_dict(),
        stage_reached=state.get("stage", ""),
        final_decision=state.get("decision", "PENDING"),
        reason_code=state.get("reason_code"),
        reason=state.get("reason", ""),
        gate=state.get("gate"),
        triage=state.get("triage"),
        deliverable=state.get("deliverable"),
        approval=state.get("approval"),
        action=state.get("action"),
        tool_calls=tool_calls,
        plan=state.get("plan", []),
        state_trail=state.get("trail", []),
        trace={
            "engine": engine_name(engine),
            "thread_id": event.event_id,
            "replay_event_id": f"{scenario['case_id']}.{index}",
            "langsmith": _trace_settings(),
            "local_spans": spans,
        },
        durations_ms=durations,
        notes=([f"approval_request: {state['awaiting_approval'].get('deliverable_id')}"]
               if state.get("awaiting_approval") else []),
    )
    if state.get("approval"):
        record.approval = state["approval"]
    return record


# --------------------------------------------------------------------------
# assembly / export
# --------------------------------------------------------------------------
def _trace_settings() -> dict[str, Any]:
    key = os.environ.get("LANGSMITH_API_KEY") or os.environ.get("LANGCHAIN_API_KEY")
    if key:
        os.environ.setdefault("LANGSMITH_TRACING", "true")
        os.environ.setdefault("LANGSMITH_PROJECT", "silent-first-guardian")
        return {"enabled": True, "project": os.environ["LANGSMITH_PROJECT"],
                "note": "LangGraph가 실행마다 trace를 전송합니다."}
    return {
        "enabled": False,
        "project": None,
        "reason": ("LANGSMITH_API_KEY / LANGCHAIN_API_KEY 미설정 — 이 실행은 "
                   "로컬 span(local_spans)으로만 추적했습니다."),
    }


def _assemble(run_id: str, engine_kind: str, fixtures_path: Path,
              records: list[RunRecord], case_meta: list[dict[str, Any]],
              trace: dict[str, Any]) -> dict[str, Any]:
    totals: dict[str, int] = {}
    for record in records:
        totals[record.final_decision] = totals.get(record.final_decision, 0) + 1
    return {
        "run_id": run_id,
        "generated_at": utcnow_iso(),
        "engine_requested": engine_kind,
        "engine_used": case_meta[0]["engine"] if case_meta else "unknown",
        "langgraph_available": LANGGRAPH_AVAILABLE,
        "fixtures": str(fixtures_path),
        "langsmith": trace,
        "cases": case_meta,
        "totals": totals,
        "records": [record.to_dict() for record in records],
    }


def _export(out_dir: Path, summary: dict[str, Any], records: list[RunRecord],
            case_meta: list[dict[str, Any]]) -> None:
    (out_dir / "run_log.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    by_case: dict[int, list[RunRecord]] = {}
    for record in records:
        by_case.setdefault(int(record.case_id), []).append(record)
    for case_id, case_records in by_case.items():
        payload = {
            "case_id": case_id,
            "title": case_records[0].case_title,
            "engine": case_records[0].engine,
            "records": [record.to_dict() for record in case_records],
        }
        (out_dir / f"case_{case_id:02d}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")

    (out_dir / "summary.md").write_text(
        render_markdown(summary, records, case_meta), encoding="utf-8")


def render_markdown(summary: dict[str, Any], records: list[RunRecord],
                    case_meta: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    add = lines.append
    add("# Silent-First PR & CI Guardian — 실행 기록 (replay)")
    add("")
    add(f"- 실행 ID: `{summary['run_id']}` ({summary['generated_at']})")
    add(f"- 엔진: **{summary['engine_used']}** "
        f"(요청: {summary['engine_requested']}, "
        f"langgraph installed: {summary['langgraph_available']})")
    add(f"- 픽스처: `{Path(summary['fixtures']).name}` "
        f"— 사례 {len(case_meta)}개 / 이벤트 {len(records)}건")
    add(f"- LangSmith: "
        f"{'활성 (' + str(summary['langsmith'].get('project')) + ')' if summary['langsmith']['enabled'] else '비활성 — ' + summary['langsmith']['reason']}")
    add("")
    add("## 한눈에 보기")
    add("")
    add("| # | 사례 | 이벤트 | 최종 판단 | 도달 단계 | 사유 | 도구 호출 | 승인 | 실행 |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for record in records:
        tools = ", ".join(sorted({call["name"] for call in record.tool_calls})) or "—"
        approval = (record.approval or {}).get("decision") or "—"
        action = record.action["action_type"] if record.action else "—"
        add(f"| {record.case_id} | {record.case_title.split(' (')[0]} | "
            f"`{record.event['event_id']}` | **{record.final_decision}** | "
            f"{record.stage_reached} | `{record.reason_code or '—'}` | {tools} | "
            f"{approval} | {action} |")
    add("")
    totals = ", ".join(f"{key} {value}" for key, value in sorted(summary["totals"].items()))
    add(f"합계: {totals}")
    add("")

    for case in case_meta:
        case_id = case["case_id"]
        add(f"## Case {case_id} — {case['title']}")
        if case.get("design_ref"):
            add(f"> 설계서: {case['design_ref']}")
        add("")
        for record in [r for r in records if int(r.case_id) == case_id]:
            add(f"### `{record.event['event_id']}` — {record.final_decision}")
            add("")
            add(f"- 이벤트: `{record.event['kind']}` · `{record.event['repo']}`"
                f"#{record.event.get('pr_number')} · 작성자 `{record.event['author']}`"
                f" · 프로필 `{record.profile_name}`")
            add(f"- 판단: **{record.final_decision}** @ `{record.stage_reached}` — "
                f"`{record.reason_code}` {record.reason}")
            if record.plan:
                add("- 계획: " + " → ".join(f"`{step}`" for step in record.plan))
            if record.tool_calls:
                add("- 도구 호출:")
                for call in record.tool_calls:
                    add(f"  - `{call['name']}({json.dumps(call['args'], ensure_ascii=False)})`"
                        f" → {call['summary']} ({call['duration_ms']} ms)")
            else:
                add("- 도구 호출: 없음 (규칙/상태만으로 판단)")
            deliverable = record.deliverable or {}
            if deliverable:
                add(f"- 산출물 `{deliverable['deliverable_id']}` ({deliverable['kind']}, "
                    f"tone={deliverable['tone']}, confidence={deliverable['confidence']}): "
                    f"{deliverable['summary']}")
                if deliverable.get("patch"):
                    add("")
                    add("<details><summary>패치 초안</summary>")
                    add("")
                    add("```diff")
                    for line in deliverable["patch"].splitlines():
                        add(line)
                    add("```")
                    add("")
                    add("</details>")
                if deliverable.get("comment_draft"):
                    add("")
                    add("**회신 초안**")
                    add("")
                    for line in deliverable["comment_draft"].splitlines():
                        add(f"> {line}")
            if record.approval:
                add(f"- 승인: `{record.approval.get('decision')}`"
                    + (f" — {record.approval.get('feedback')}"
                       if record.approval.get("feedback") else ""))
            if record.action:
                add(f"- 실행: `{record.action['action_type']}` → "
                    f"{record.action['target']} · {record.action['status']} "
                    f"({record.action['mode']})")
            if record.durations_ms:
                add("- 단계 소요(ms): " + ", ".join(
                    f"{node} {value}" for node, value in record.durations_ms.items()))
            add("")
    add("## 상태 DB (중복·거절 추적 증빙)")
    add("")
    add("사례마다 별도 SQLite 파일을 쓴다(재생은 늘 같은 상태에서 시작). 각 사례의 전체 스냅샷은 "
        "`case_XX.json`의 `state_snapshot`에 있고, 아래는 거절 패턴이 기록된 사례"
        "(없으면 마지막 사례)의 값이다.")
    add("")
    interesting = next((r for r in records
                        if (r.state_snapshot or {}).get("rejected_patterns")), None)
    sample_record = interesting or (records[-1] if records else None)
    snapshot = (sample_record.state_snapshot if sample_record else {})
    if sample_record:
        add(f"기준 사례: Case {sample_record.case_id} / `{sample_record.event['event_id']}` "
            f"(`{snapshot.get('path')}`)")
        add("")
    add("```json")
    add(json.dumps({"processed_events": snapshot.get("processed_events", []),
                    "rejected_patterns": snapshot.get("rejected_patterns", []),
                    "pending_approvals": snapshot.get("pending_approvals", []),
                    "posted_actions": [
                        {key: value for key, value in action.items()
                         if key in ("action_type", "target", "mode", "status")}
                        for action in snapshot.get("posted_actions", [])]},
                   ensure_ascii=False, indent=2))
    add("```")
    add("")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# resume (cross-process approval, proves persistence)
# --------------------------------------------------------------------------
def resume(state_dir: Path, deliverable_id: str, decision: str,
           comment: str | None = None, feedback: str | None = None) -> dict[str, Any]:
    db = StateDB(state_dir / "guardian_state.sqlite")
    try:
        pending = db.get_pending(deliverable_id)
        if pending is None:
            raise SystemExit(f"pending deliverable not found: {deliverable_id}")
        payload = pending
        event = Event.from_dict(payload["event"])
        profile = UserProfile(**{k: v for k, v in payload["profile"].items()
                                 if k in UserProfile.__dataclass_fields__})
        deliverable = Deliverable(**{k: v for k, v in payload["deliverable"].items()
                                     if k in Deliverable.__dataclass_fields__})
        recorder = ToolRecorder()
        store = FixtureStore(DEFAULT_FIXTURES)
        pipeline = Pipeline(store, db, recorder, ActionExecutor(db, dry_run=True),
                            PipelineSettings(engine="direct"))
        pipeline.begin_event(profile)
        state = initial_state(event, profile)
        state["deliverable"] = deliverable.to_dict()
        state["decision"] = Decision.DRAFT_READY.value
        state["approval"] = ApprovalAnswer(
            decision=decision.upper(), edited_comment=comment,
            feedback=feedback).to_dict()
        state = {**state, **pipeline.node_execute(state)}
        return {"deliverable_id": deliverable_id,
                "decision": state.get("decision"),
                "action": state.get("action"),
                "state_snapshot": db.snapshot()}
    finally:
        db.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="guardian",
                                     description="Silent-First PR & CI Guardian")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list the replay scenarios")

    replay_cmd = sub.add_parser("replay", help="run the replay scenarios")
    replay_cmd.add_argument("--fixtures", default=str(DEFAULT_FIXTURES))
    replay_cmd.add_argument("--out", default=str(DEFAULT_OUT))
    replay_cmd.add_argument("--engine", default="auto",
                            choices=["auto", "langgraph", "direct"])
    replay_cmd.add_argument("--state", default=None,
                            help="state directory root (default: runs/state)")
    replay_cmd.add_argument("--case", default=None,
                            help="comma separated case ids, e.g. 1,4")
    replay_cmd.add_argument("--ephemeral", action="store_true",
                            help="use a temp dir for state instead of --state")
    replay_cmd.add_argument("--profile", default=None,
                            help="override every profile with this YAML file")
    replay_cmd.add_argument("--hold", action="store_true",
                            help="leave drafts pending at the approval gate "
                                 "(answer later with `guardian resume`)")
    replay_cmd.add_argument("--quiet", action="store_true")

    resume_cmd = sub.add_parser("resume", help="answer a pending approval")
    resume_cmd.add_argument("--state", required=True,
                            help="state directory of the case, e.g. runs/sample/state/case_01")
    resume_cmd.add_argument("--deliverable-id", required=True)
    resume_cmd.add_argument("--decision", required=True,
                            choices=["APPROVE", "EDIT", "REJECT"])
    resume_cmd.add_argument("--comment", default=None)
    resume_cmd.add_argument("--feedback", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING if getattr(args, "quiet", False)
                        else logging.INFO,
                        format="%(levelname)s %(message)s")

    if args.command == "list":
        store = FixtureStore(Path(args.fixtures) if hasattr(args, "fixtures") else DEFAULT_FIXTURES)
        for scenario in store.scenarios:
            print(f"Case {scenario['case_id']}: {scenario['title']}")
            for spec in scenario["events"]:
                event = spec["event"]
                expect = spec.get("expect", {})
                print(f"  - {spec.get('label', event['event_id'])}: "
                      f"{event['event_id']} → {expect.get('final_decision')} "
                      f"@ {expect.get('stage_reached')}")
        return 0

    if args.command == "replay":
        cases = ([int(part) for part in args.case.split(",")]
                 if args.case else None)
        summary = replay(
            fixtures_path=Path(args.fixtures),
            out_dir=Path(args.out),
            engine_kind=args.engine,
            state_root=Path(args.state) if args.state else None,
            cases=cases,
            ephemeral=args.ephemeral,
            profile_override=Path(args.profile) if args.profile else None,
            hold=args.hold,
        )
        print(json.dumps({"run_id": summary["run_id"],
                          "engine_used": summary["engine_used"],
                          "totals": summary["totals"],
                          "out": str(Path(args.out))}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "resume":
        result = resume(Path(args.state), args.deliverable_id, args.decision,
                        comment=args.comment, feedback=args.feedback)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    raise SystemExit(f"unknown command {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
