"""Automated verification of the Silent-First PR & CI Guardian.

Run from the project root:

    python -m unittest discover -s tests -v

Every test is written against a *fresh* SQLite state store, so the order of tests
does not matter.  The suite covers, in this order:

1. the fixture set itself (6 cases / 9 events, the 5 required ones present)
2. all five (+1) replay scenarios against the expectations stored in the fixture
3. the pre-gate rules one by one (dedup, bot, label, flaky CI, rejection)
4. the personalisation toggle (same event, two profiles)
5. HITL approve / reject / edit persistence, including a restart
6. that the generated patches actually apply and compile
7. the LangGraph interrupt()/Command(resume=...) engine, when installed
8. that no external action is performed in replay mode
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from guardian.actions import ActionExecutor, LiveActionDisabled  # noqa: E402
from guardian.agent import (LANGGRAPH_AVAILABLE, Pipeline,  # noqa: E402
                            PipelineSettings, make_engine)
from guardian.config import ProfileError, load_profile, profile_for_scenario  # noqa: E402
from guardian.models import (ApprovalAnswer, Decision, Event,  # noqa: E402
                             UserProfile)
from guardian.pre_gate import run_pre_gate  # noqa: E402
from guardian.runner import replay, resume  # noqa: E402
from guardian.state_db import StateDB  # noqa: E402
from guardian.tools import FixtureStore, ToolRecorder  # noqa: E402

FIXTURES = ROOT / "fixtures" / "events.json"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def load_fixtures() -> dict:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def scenario(data: dict, case_id: int) -> dict:
    return next(s for s in data["scenarios"] if int(s["case_id"]) == case_id)


class Runtime:
    """One isolated pipeline (own state DB) for unit-level tests."""

    def __init__(self, tmp: str, profile_name: str = "default",
                 engine: str = "direct") -> None:
        self.tmp = Path(tmp)
        self.store = FixtureStore(FIXTURES)
        self.db = StateDB(self.tmp / "guardian_state.sqlite")
        self.recorder = ToolRecorder()
        self.executor = ActionExecutor(self.db, dry_run=True)
        self.pipeline = Pipeline(self.store, self.db, self.recorder,
                                 self.executor, PipelineSettings(engine=engine))
        self.engine = make_engine(engine, self.pipeline)
        self.profile = profile_for_scenario(profile_name, self.store.profile_paths,
                                            base_dir=ROOT)
        self.pipeline.begin_event(self.profile)

    def run(self, event: Event, profile: UserProfile | None = None,
            approval: dict | None = None) -> dict:
        self.pipeline.begin_event(profile or self.profile)
        return self.engine.run(event, profile or self.profile, approval)

    def close(self) -> None:
        self.db.close()


def apply_patch(diff: str, base: str) -> str:
    """Minimal unified-diff applier, used to prove the drafts are applicable."""

    base_lines = base.splitlines()
    result: list[str] = []
    cursor = 0
    lines = diff.splitlines()
    index = 0
    while index < len(lines):
        if not lines[index].startswith("@@"):
            index += 1
            continue
        match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[index])
        start = int(match.group(1)) - 1
        result.extend(base_lines[cursor:start])
        cursor = start
        index += 1
        while index < len(lines) and not lines[index].startswith("@@"):
            line = lines[index]
            if line.startswith("-"):
                cursor += 1
            elif line.startswith("+"):
                result.append(line[1:])
            elif line.startswith(" "):
                result.append(base_lines[cursor])
                cursor += 1
            index += 1
    result.extend(base_lines[cursor:])
    return "\n".join(result) + ("\n" if base.endswith("\n") else "")


def split_patch(patch: str) -> dict[str, str]:
    """``{path: diff}`` from a concatenation of per-file unified diffs."""

    chunks = re.split(r"(?m)^(?=--- )", patch)
    out: dict[str, str] = {}
    for chunk in chunks:
        if not chunk.strip():
            continue
        header = chunk.splitlines()[0]
        path = header.split("a/", 1)[-1].strip()
        out[path] = chunk
    return out


# --------------------------------------------------------------------------
# 1. fixture integrity
# --------------------------------------------------------------------------
class FixtureTests(unittest.TestCase):
    def test_required_cases_present(self):
        data = load_fixtures()
        ids = {int(s["case_id"]) for s in data["scenarios"]}
        # §5 requires 5 execution records; case 6 covers the EDIT branch of §3[4]
        self.assertTrue({1, 2, 3, 4, 5}.issubset(ids), ids)
        self.assertEqual(len(data["scenarios"]), 6)
        events = sum(len(s["events"]) for s in data["scenarios"])
        self.assertEqual(events, 9)

    def test_every_scenario_has_expectation(self):
        for scenario_ in load_fixtures()["scenarios"]:
            for spec in scenario_["events"]:
                self.assertIn("expect", spec, spec["event"]["event_id"])
                self.assertIn("final_decision", spec["expect"])

    def test_profiles_exist(self):
        data = load_fixtures()
        for name, relative in data["profiles"].items():
            profile = load_profile(ROOT / relative)
            self.assertTrue(profile.user_id, name)


# --------------------------------------------------------------------------
# 2-5. end-to-end replay of every case
# --------------------------------------------------------------------------
class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.summary = replay(FIXTURES, cls.tmp / "out", engine_kind="auto",
                             state_root=cls.tmp / "state")
        cls.records = {record["event"]["event_id"]: record
                       for record in cls.summary["records"]}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    # -- expectations from the fixture -----------------------------------
    def test_all_fixture_expectations(self):
        data = load_fixtures()
        for scenario_ in data["scenarios"]:
            for spec in scenario_["events"]:
                expect = spec["expect"]
                event_id = spec["event"]["event_id"]
                record = self.records[event_id]
                label = f"case {scenario_['case_id']} / {event_id}"
                self.assertEqual(record["final_decision"],
                                 expect["final_decision"], label)
                self.assertEqual(record["stage_reached"],
                                 expect["stage_reached"], label)
                if expect.get("reason_code"):
                    self.assertEqual(record["reason_code"],
                                     expect["reason_code"], label)

                deliverable = record["deliverable"] or {}
                if expect.get("deliverable_kind") is None:
                    self.assertEqual(record["deliverable"], None, label)
                else:
                    self.assertEqual(deliverable["kind"],
                                     expect["deliverable_kind"], label)
                for key in ("tone", "language"):
                    if expect.get(key):
                        self.assertEqual(deliverable[key], expect[key], label)
                for needle in expect.get("patch_must_contain", []):
                    self.assertIn(needle, deliverable.get("patch") or "", label)
                added = "\n".join(line for line in (deliverable.get("patch") or "").splitlines()
                                   if line.startswith("+") and not line.startswith("+++"))
                for needle in expect.get("patch_must_not_contain", []):
                    self.assertNotIn(needle, added, label)
                for needle in expect.get("draft_must_contain", []):
                    self.assertIn(needle, deliverable.get("comment_draft") or "",
                                  label)
                for needle in expect.get("draft_must_not_contain", []):
                    self.assertNotIn(needle, deliverable.get("comment_draft") or "",
                                     label)
                if expect.get("action_type"):
                    self.assertEqual(record["action"]["action_type"],
                                     expect["action_type"], label)
                    if expect.get("action_status"):
                        self.assertEqual(record["action"]["status"],
                                         expect["action_status"], label)
                    self.assertEqual(record["action"]["mode"],
                                     expect.get("action_mode", "dry_run"), label)
                if expect.get("action_body_must_contain"):
                    body = record["action"]["body"] or ""
                    for needle in expect["action_body_must_contain"]:
                        self.assertIn(needle, body, label)
                if expect.get("rejected_pattern"):
                    patterns = [row["pattern_signature"] for row in
                                record["state_snapshot"]["rejected_patterns"]]
                    self.assertIn(expect["rejected_pattern"], patterns, label)
                for rule in expect.get("matched_rules", []):
                    rules = [match["rule"] for match in record["gate"]["matched_rules"]]
                    self.assertIn(rule, rules, label)
                if expect.get("no_deep_agent"):
                    names = {call["name"] for call in record["tool_calls"]}
                    self.assertNotIn("read_pr_diff", names, label)
                if expect.get("tools_used"):
                    names = {call["name"] for call in record["tool_calls"]}
                    for name in expect["tools_used"]:
                        self.assertIn(name, names, label)

    def test_totals(self):
        self.assertEqual(self.summary["totals"],
                         {"APPROVED": 2, "SILENT": 5, "REJECTED": 1, "EDITED": 1})

    def test_silent_cases_never_reach_the_deliverable_stage(self):
        for record in self.summary["records"]:
            if record["final_decision"] == Decision.SILENT.value:
                self.assertIn(record["stage_reached"], ("pre_gate", "triage"))
                self.assertIsNone(record["deliverable"])
                self.assertIsNone(record["action"])
                self.assertFalse(
                    [call for call in record["tool_calls"]
                     if call["name"] == "read_pr_diff"])

    def test_exported_files(self):
        out = self.tmp / "out"
        self.assertTrue((out / "run_log.json").exists())
        self.assertTrue((out / "summary.md").exists())
        for case_id in range(1, 7):
            self.assertTrue((out / f"case_{case_id:02d}.json").exists())
        summary_md = (out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("Case 1", summary_md)
        self.assertIn("SILENT", summary_md)

    # -- case specifics ---------------------------------------------------
    def test_case1_patch_content_and_action(self):
        record = self.records["evt_gh_9f31c0"]
        patch = record["deliverable"]["patch"]
        self.assertIn("+    if value is None:", patch)
        self.assertIn("+    if isinstance(value, bytes):", patch)
        self.assertNotIn("+    if not value:", patch)
        self.assertEqual(set(record["deliverable"]["patch_files"]),
                         {"src/claude_agent_sdk/_types.py", "tests/test_types.py"})
        # only one hunk set per file (no overlapping duplicates)
        self.assertEqual(patch.count("--- a/src/claude_agent_sdk/_types.py"), 1)
        self.assertEqual(patch.count("--- a/tests/test_types.py"), 1)
        self.assertEqual(record["action"]["target"],
                         "anthropics/claude-agent-sdk-python#1529")
        self.assertIn("Thanks for the review", record["action"]["body"])
        self.assertIn("diff --git", record["action"]["body"].replace("--- a/", "diff --git") )

    def test_case2_records_every_reason(self):
        record = self.records["evt_gh_2c8b11"]
        rules = {match["rule"]: match["detail"]
                 for match in record["gate"]["matched_rules"]}
        self.assertEqual(rules["ignored_author"], "dependabot[bot]")
        self.assertIn("dependencies", rules["ignored_label"])
        self.assertIn("ETIMEDOUT", rules["flaky_ci_keyword"])

    def test_case3_both_duplicate_flavours(self):
        duplicate = self.records["evt_gh_9f31c0_resend"]
        self.assertEqual(duplicate["reason_code"], "duplicate_commit_sha")
        self.assertIn("DRAFT_READY", duplicate["gate"]["matched_rules"][0]["detail"])
        merged = self.records["evt_gh_7a0f22"]
        self.assertEqual(merged["reason_code"], "pr_already_closed")
        self.assertIn("merged=True", merged["gate"]["matched_rules"][0]["detail"])

    def test_case4_rejection_is_learned(self):
        rejected = self.records["evt_gh_4d11aa"]
        self.assertEqual(rejected["final_decision"], Decision.REJECTED.value)
        self.assertIsNone(rejected["action"])
        snapshot = rejected["state_snapshot"]
        self.assertEqual(snapshot["rejected_patterns"][0]["pattern_signature"],
                         "ci_failure:ruff")
        self.assertIn("코멘트 달지 마",
                      snapshot["rejected_patterns"][0]["user_feedback"])
        repeat = self.records["evt_gh_4d11bb"]
        self.assertEqual(repeat["reason_code"], "rejected_pattern")

    def test_case5_personalisation_pair(self):
        silenced = self.records["evt_gh_5a0011"]
        answered = self.records["evt_gh_5b0022"]
        self.assertEqual(silenced["reason_code"], "below_priority_threshold")
        self.assertEqual(silenced["triage"]["priority_repo"], False)
        self.assertEqual(silenced["triage"]["score"], 0.42)
        self.assertEqual(answered["final_decision"], Decision.APPROVED.value)
        self.assertTrue(answered["triage"]["priority_repo"])
        self.assertEqual(answered["deliverable"]["tone"], "friendly_korean")
        self.assertEqual(answered["deliverable"]["language"], "ko")
        self.assertIn("리뷰 남겨 주셔서 감사합니다",
                      answered["deliverable"]["comment_draft"])

    def test_case6_edit_uses_the_user_text(self):
        record = self.records["evt_gh_6e0101"]
        self.assertEqual(record["final_decision"], Decision.EDITED.value)
        self.assertIn("cache_clear()", record["action"]["body"])
        self.assertIn("@lru_cache(maxsize=1)", record["deliverable"]["patch"])

    def test_no_external_effect(self):
        for record in self.summary["records"]:
            if record["action"]:
                self.assertEqual(record["action"]["mode"], "dry_run")
                self.assertEqual(record["action"]["status"], "simulated")


# --------------------------------------------------------------------------
# 3. pre-gate rules in isolation
# --------------------------------------------------------------------------
class PreGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.runtime = Runtime(self._tmp.name)
        self.data = load_fixtures()

    def tearDown(self):
        self.runtime.close()
        self._tmp.cleanup()

    def _event(self, event_id):
        for scenario_ in self.data["scenarios"]:
            for spec in scenario_["events"]:
                if spec["event"]["event_id"] == event_id:
                    return Event.from_dict(spec["event"])
        raise KeyError(event_id)

    def test_duplicate_event_id(self):
        event = self._event("evt_gh_9f31c0")
        self.runtime.db.record_event(event, Decision.SILENT.value, "pre_gate")
        verdict = run_pre_gate(event, self.runtime.pipeline.tools, self.runtime.db)
        self.assertTrue(verdict.silent)
        self.assertEqual(verdict.reason_code, "duplicate_event_id")

    def test_bot_pr_with_flaky_ci(self):
        event = self._event("evt_gh_2c8b11")
        verdict = run_pre_gate(event, self.runtime.pipeline.tools, self.runtime.db)
        self.assertTrue(verdict.silent)
        self.assertEqual(verdict.reason_code, "ignored_author")
        rules = {match["rule"] for match in verdict.matched_rules}
        self.assertEqual(rules, {"ignored_author", "ignored_label",
                                 "flaky_ci_keyword"})

    def test_clean_review_passes_the_gate(self):
        event = self._event("evt_gh_9f31c0")
        verdict = run_pre_gate(event, self.runtime.pipeline.tools, self.runtime.db)
        self.assertFalse(verdict.silent)
        self.assertEqual(verdict.matched_rules, [])

    def test_rejection_blocks_the_same_pattern(self):
        first = Event.from_dict(self.data["scenarios"][3]["events"][0]["event"])
        self.runtime.db.add_rejected_pattern(first, "사소한 스타일 수정은 코멘트 달지 마")
        repeat = Event.from_dict(self.data["scenarios"][3]["events"][1]["event"])
        verdict = run_pre_gate(repeat, self.runtime.pipeline.tools, self.runtime.db)
        self.assertTrue(verdict.silent)
        self.assertEqual(verdict.reason_code, "rejected_pattern")

    def test_rejection_does_not_leak_to_another_pr(self):
        first = Event.from_dict(self.data["scenarios"][3]["events"][0]["event"])
        self.runtime.db.add_rejected_pattern(first, "no style comments")
        other = Event.from_dict(self.data["scenarios"][0]["events"][0]["event"])
        verdict = run_pre_gate(other, self.runtime.pipeline.tools, self.runtime.db)
        self.assertFalse(verdict.silent)


# --------------------------------------------------------------------------
# 4. personalisation is live, not baked into the fixture
# --------------------------------------------------------------------------
class PersonalisationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = load_fixtures()

    def tearDown(self):
        self._tmp.cleanup()

    def _review_event(self):
        return Event.from_dict(self.data["scenarios"][4]["events"][0]["event"])

    def test_threshold_change_flips_the_decision(self):
        runtime = Runtime(str(Path(self._tmp.name) / "a"))
        try:
            silent = runtime.run(self._review_event())
            self.assertEqual(silent["decision"], Decision.SILENT.value)
        finally:
            runtime.close()

        runtime = Runtime(str(Path(self._tmp.name) / "b"))
        try:
            permissive = replace(runtime.profile, silence_threshold=0.4)
            state = runtime.run(self._review_event(), profile=permissive)
            self.assertEqual(state["decision"], Decision.DRAFT_READY.value)
            self.assertEqual(state["triage"]["score"], 0.42)
        finally:
            runtime.close()

    def test_priority_repo_promotion_flips_the_decision(self):
        runtime = Runtime(str(Path(self._tmp.name) / "c"))
        try:
            promoted = replace(runtime.profile, priority_repos=[
                *runtime.profile.priority_repos, "NomaDamas/k-skill"])
            state = runtime.run(self._review_event(), profile=promoted)
            self.assertEqual(state["decision"], Decision.DRAFT_READY.value)
            self.assertEqual(state["deliverable"]["tone"],
                             "concise_technical_en")
        finally:
            runtime.close()

    def test_tone_change_only_changes_the_language(self):
        drafts = {}
        for name in ("default", "friendly_ko"):
            runtime = Runtime(str(Path(self._tmp.name) / name), profile_name=name)
            try:
                # both runs see the repo as a priority repo, so only the tone differs
                profile = replace(runtime.profile, priority_repos=[
                    *runtime.profile.priority_repos, "NomaDamas/k-skill"])
                state = runtime.run(self._review_event(), profile=profile,
                                    approval={"decision": "APPROVE"})
                drafts[name] = state["deliverable"]["comment_draft"]
            finally:
                runtime.close()
        self.assertIn("Thanks for the review", drafts["default"])
        self.assertIn("리뷰 남겨 주셔서 감사합니다", drafts["friendly_ko"])
        self.assertEqual(len(set(drafts.values())), 2)

    def test_invalid_tone_is_rejected(self):
        profile = UserProfile(user_id="x", draft_tone="shouty_klingon")
        from guardian.config import validate_profile
        with self.assertRaises(ProfileError):
            validate_profile(profile)


# --------------------------------------------------------------------------
# 5. HITL: approve / reject / edit persistence, and a restart
# --------------------------------------------------------------------------
class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.data = load_fixtures()
        self.event = Event.from_dict(self.data["scenarios"][0]["events"][0]["event"])

    def tearDown(self):
        self._tmp.cleanup()

    def _pending(self, db_path: Path) -> tuple[str, dict]:
        runtime = Runtime(str(db_path))
        try:
            state = runtime.run(self.event)          # no approval yet
            self.assertEqual(state["decision"], Decision.DRAFT_READY.value)
            self.assertIn("awaiting_approval", state)
            pending = runtime.db.pending_items()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["status"], "pending")
            return pending[0]["deliverable_id"], state
        finally:
            runtime.close()

    def test_approval_persists_across_a_restart(self):
        case_dir = self.dir / "restart"
        case_dir.mkdir()
        deliverable_id, _ = self._pending(case_dir)
        # a brand new process (new StateDB handle) answers the gate
        result = resume(case_dir, deliverable_id, "APPROVE")
        self.assertEqual(result["decision"], Decision.APPROVED.value)
        self.assertEqual(result["action"]["mode"], "dry_run")
        db = StateDB(case_dir / "guardian_state.sqlite")
        try:
            decisions = [row["decision"] for row in
                         db.snapshot()["processed_events"]]
            self.assertIn(Decision.DRAFT_READY.value, decisions)
            self.assertIn(Decision.APPROVED.value, decisions)
            self.assertEqual(db.pending_items()[0]["status"], "approved")
        finally:
            db.close()

    def test_rejection_is_persisted_and_reused(self):
        case_dir = self.dir / "reject"
        case_dir.mkdir()
        deliverable_id, _ = self._pending(case_dir)
        resume(case_dir, deliverable_id, "REJECT",
               feedback="사소한 스타일 수정은 코멘트 달지 마")
        db = StateDB(case_dir / "guardian_state.sqlite")
        try:
            snapshot = db.snapshot()
            self.assertEqual(len(snapshot["rejected_patterns"]), 1)
            self.assertEqual(snapshot["posted_actions"], [])
            # the same commit is now already handled -> silence, never re-ask
            verdict = run_pre_gate(
                self.event,
                _tools_for(db),
                db)
            self.assertTrue(verdict.silent)
        finally:
            db.close()

    def test_edit_keeps_the_user_wording(self):
        runtime = Runtime(str(self.dir / "edit"))
        try:
            state = runtime.run(self.event,
                                approval={"decision": "EDIT",
                                          "edited_comment": "제가 다듬은 문장입니다."})
            self.assertEqual(state["decision"], Decision.EDITED.value)
            self.assertEqual(state["action"]["body"],
                             "제가 다듬은 문장입니다.\n\n```diff\n"
                             + state["deliverable"]["patch"].strip() + "\n```")
        finally:
            runtime.close()

    def test_unknown_decision_leaves_it_pending(self):
        runtime = Runtime(str(self.dir / "weird"))
        try:
            state = runtime.run(self.event, approval={"decision": "MAYBE"})
            self.assertEqual(state["decision"], Decision.PENDING.value)
            self.assertIsNone(state.get("action"))
        finally:
            runtime.close()


def _tools_for(db: StateDB):
    store = FixtureStore(FIXTURES)
    from guardian.tools import GuardianTools
    return GuardianTools(store, load_profile(), db)


# --------------------------------------------------------------------------
# 6. the drafts are applicable and syntactically valid
# --------------------------------------------------------------------------
class PatchQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.summary = replay(FIXTURES, Path(cls._tmp.name) / "out",
                             engine_kind="direct",
                             state_root=Path(cls._tmp.name) / "state")
        cls.fixtures = load_fixtures()
        cls.records = {record["event"]["event_id"]: record
                       for record in cls.summary["records"]}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _heads(self, pr_key: str) -> dict[str, str | None]:
        return {entry["path"]: entry["head_content"]
                for entry in self.fixtures["pull_requests"][pr_key]["files"]}

    def test_patches_apply_and_compile(self):
        checked = 0
        for record in self.records.values():
            deliverable = record["deliverable"] or {}
            patch = deliverable.get("patch")
            if not patch:
                continue
            pr_key = record["event"]["repo"] + "#" + str(record["event"]["pr_number"])
            heads = self._heads(pr_key)
            for path, diff in split_patch(patch).items():
                original = heads.get(path) or ""
                patched = apply_patch(diff, original)
                self.assertNotEqual(patched, original, f"{path} unchanged")
                if path.endswith(".py"):
                    compile(patched, path, "exec")  # SyntaxError would fail here
                checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_no_patch_outside_the_pr(self):
        for record in self.records.values():
            deliverable = record["deliverable"] or {}
            if not deliverable.get("patch_files"):
                continue
            pr_key = record["event"]["repo"] + "#" + str(record["event"]["pr_number"])
            allowed = set(self._heads(pr_key))
            self.assertTrue(set(deliverable["patch_files"]).issubset(allowed))

    def test_evidence_carries_file_and_line(self):
        for event_id in ("evt_gh_9f31c0", "evt_gh_4d11aa", "evt_gh_6e0101"):
            evidence = self.records[event_id]["deliverable"]["evidence"]
            self.assertTrue(evidence, event_id)
            files = {item.get("file") for item in evidence if item.get("file")}
            self.assertTrue(files, event_id)
            self.assertTrue(any(item.get("line") for item in evidence), event_id)

    def test_summary_line_is_short(self):
        for record in self.records.values():
            if record["final_decision"] in (Decision.APPROVED.value,
                                            Decision.EDITED.value):
                self.assertLessEqual(len(record["reason"]), 161)
                self.assertNotIn("\n", record["reason"])


# --------------------------------------------------------------------------
# 7. LangGraph engine (interrupt / resume) when installed
# --------------------------------------------------------------------------
@unittest.skipUnless(LANGGRAPH_AVAILABLE, "langgraph is not installed")
class LangGraphEngineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.runtime = Runtime(self._tmp.name, engine="langgraph")
        self.event = Event.from_dict(
            load_fixtures()["scenarios"][0]["events"][0]["event"])

    def tearDown(self):
        self.runtime.close()
        self._tmp.cleanup()

    def test_engine_is_a_compiled_langgraph(self):
        from langgraph.graph.state import CompiledStateGraph
        self.assertIsInstance(self.runtime.engine.app, CompiledStateGraph)

    def test_interrupt_pauses_before_any_action(self):
        state = self.runtime.run(self.event)
        self.assertEqual(state["decision"], Decision.DRAFT_READY.value)
        self.assertIsNone(state.get("action"))
        self.assertTrue(self.runtime.db.pending_items())
        self.assertEqual(self.runtime.db.actions(), [])

    def test_resume_with_command_executes(self):
        from guardian.agent import initial_state
        from langgraph.types import Command

        self.runtime.pipeline.begin_event(self.runtime.profile)
        thread = self.event.event_id
        first = self.runtime.engine.app.invoke(
            initial_state(self.event, self.runtime.profile),
            {"configurable": {"thread_id": thread}})
        self.assertIn("__interrupt__", first)
        state = self.runtime.engine.app.invoke(
            Command(resume=ApprovalAnswer(decision="APPROVE").to_dict()),
            {"configurable": {"thread_id": thread}})
        self.assertEqual(state["decision"], Decision.APPROVED.value)
        self.assertEqual(state["action"]["status"], "simulated")

    def test_silent_path_never_interrupts(self):
        silent_event = Event.from_dict(
            load_fixtures()["scenarios"][1]["events"][0]["event"])
        state = self.runtime.run(silent_event)
        self.assertEqual(state["decision"], Decision.SILENT.value)
        self.assertNotIn("__interrupt__", state)

    def test_thread_ids_do_not_collide(self):
        other = Event.from_dict(
            load_fixtures()["scenarios"][5]["events"][0]["event"])
        self.runtime.run(self.event, approval={"decision": "APPROVE"})
        state = self.runtime.run(other, approval={"decision": "APPROVE"})
        self.assertEqual(state["decision"], Decision.APPROVED.value)
        self.assertEqual(state["deliverable"]["pr_key"], other.pr_key)


# --------------------------------------------------------------------------
# 8. no external side effects are possible from the replay path
# --------------------------------------------------------------------------
class SafetyTests(unittest.TestCase):
    def test_live_actions_are_disabled(self):
        db = StateDB(":memory:")
        executor = ActionExecutor(db, dry_run=False)
        with self.assertRaises(LiveActionDisabled):
            executor.post_pr_comment("dlv", "repo#1", "body")
        self.assertEqual(db.actions(), [])
        db.close()

    def test_replay_writes_nothing_outside_the_out_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            replay(FIXTURES, base / "out", engine_kind="direct",
                   state_root=base / "state")
            written = {path.relative_to(base).parts[0] for path in base.rglob("*")
                       if path.is_file()}
            self.assertTrue(written.issubset({"out", "state"}), written)

    def test_tools_are_read_only(self):
        """The tool class must not expose any write method."""
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Runtime(tmp)
            try:
                names = [name for name in dir(runtime.pipeline.tools)
                         if not name.startswith("_")]
                for forbidden in ("post_comment", "rerun_workflow", "merge",
                                  "push", "create_commit"):
                    self.assertNotIn(forbidden, names)
            finally:
                runtime.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
