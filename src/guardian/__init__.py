"""Silent-First PR & CI Guardian — a LangGraph personal agent prototype.

Public entry points:

    GuardianTools       read-only GitHub/replay tools        (tools.py)
    StateDB             dedup / rejection state store        (state_db.py)
    run_pre_gate        stage 1 noise filter                 (pre_gate.py)
    Pipeline            stages 2-4 nodes                     (agent.py)
    DirectEngine        dependency free engine               (agent.py)
    GraphEngine         LangGraph engine with interrupt()    (agent.py)
    main                replay runner CLI                    (runner.py)
"""

from .agent import (DirectEngine, GraphEngine, LANGGRAPH_AVAILABLE, Pipeline,
                    PipelineSettings, make_engine)
from .models import (ApprovalAnswer, ApprovalRequest, Decision, Deliverable,
                     Event, RunRecord, UserProfile)
from .pre_gate import run_pre_gate
from .state_db import StateDB
from .tools import FixtureStore, GuardianTools

__all__ = [
    "DirectEngine",
    "GraphEngine",
    "LANGGRAPH_AVAILABLE",
    "Pipeline",
    "PipelineSettings",
    "make_engine",
    "ApprovalAnswer",
    "ApprovalRequest",
    "Decision",
    "Deliverable",
    "Event",
    "RunRecord",
    "UserProfile",
    "run_pre_gate",
    "StateDB",
    "FixtureStore",
    "GuardianTools",
]

__version__ = "0.1.0"
