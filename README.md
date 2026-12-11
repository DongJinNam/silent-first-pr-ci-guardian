# Silent-First PR & CI Guardian — 프로토타입

> 2026 LangChain Personal Agent Hackathon 제출용 **실동작 프로토타입**.
> 설계는 [`ARCHITECTURE_DESIGN.md`](./ARCHITECTURE_DESIGN.md), 이 문서는 그 구현·실행 안내입니다.

GitHub PR 알림을 매일 훑어야 하는 백엔드 개발자를 대신해, **말을 걸 가치가 없는 이벤트는 조용히 넘기고**(중복 커밋·봇·flaky CI·이미 거절한 유형), **진짜 판단이 필요한 이벤트만** diff·CI 로그를 읽어 **바로 붙여넣을 수 있는 패치/회신 초안**을 만듭니다.
GitHub 상태를 바꾸는 행동(코멘트 게시·워크플로 재실행)은 **승인 게이트를 통과해야만** 실행됩니다.

---

## 1. 저장소 구조

```
documents/langchain-personal-agent/
├── ARCHITECTURE_DESIGN.md       설계서 (심사 기준·시나리오 5건 + EDIT 1건 정의)
├── README.md                    이 문서
├── pyproject.toml               패키지/의존성 (src layout, `guardian` CLI)
├── requirements.txt             런타임 의존성 (langgraph>=0.2, PyYAML)
├── requirements-lock.txt        검증 환경 고정 버전 38개 (langgraph==1.3.2 등, pip freeze 기반)
├── config/
│   ├── user_profile.yaml            §4.1 개인화 설정 (기본)
│   └── user_profile.friendly_ko.yaml Case 5용 변형 (톤 변경 + 레포 승격)
├── fixtures/
│   ├── make_fixtures.py         events.json 생성기 (PR 스냅샷 → diff 계산)
│   └── events.json              재생 데이터: PR 6개 · 시나리오 6개 · 이벤트 9건
├── src/guardian/
│   ├── models.py                Event/Profile/Decision/Deliverable/RunRecord 스키마
│   ├── config.py                프로필 로딩·검증
│   ├── state_db.py              §4.2 SQLite (processed_events, rejected_patterns,
│   │                            pending_approvals, posted_actions)
│   ├── pre_gate.py              Stage 1 — 중복·노이즈 Pre-Gate (7개 규칙)
│   ├── tools.py                 읽기 전용 도구 4종 + 픽스처 스토어 + 호출 기록
│   ├── agent.py                 Stage 2/3/4 — 트리아지, 초안 생성, HITL 게이트
│   ├── actions.py               승인 후 실행(현재는 기록만 하는 dry-run)
│   └── runner.py                재생 러너 CLI (`list` / `replay` / `resume`)
└── tests/test_guardian.py       unittest 39개 (엔진·게이트·개인화·승인·패치 품질)
└── runs/                        실행 산출물
    ├── sample/                  전 시나리오 실행 기록 (case_01..06.json, run_log.json, summary.md)
    ├── hitl_demo/               승인 대기(--hold) → 별도 프로세스에서 resume 실행 증빙
    └── test_results.txt         테스트 실행 로그
```

## 2. 실행

```bash
cd documents/langchain-personal-agent
pip install -e .            # 또는: pip install -r requirements.txt, PYTHONPATH=src
pip install -r requirements-lock.txt   # 검증에 쓴 정확한 버전 재현 (langgraph==1.3.2 등)

# 1) 테스트 (39개)
python -m unittest discover -s tests -v

# 2) 시나리오 목록
PYTHONPATH=src python -m guardian list

# 3) 6개 사례 전체 재생 → runs/sample/ 에 기록 export
PYTHONPATH=src python -m guardian replay --out runs/sample --state runs/sample/state

# 4) 승인 게이트를 실제로 세워 두고(대기) → 다른 프로세스에서 승인
PYTHONPATH=src python -m guardian replay --case 1 --hold \
    --out runs/hitl_demo/out --state runs/hitl_demo/state
PYTHONPATH=src python -m guardian resume \
    --state runs/hitl_demo/state/case_01 \
    --deliverable-id dlv_evt_gh_9f31c0 --decision APPROVE

# 5) LangGraph 없이(의존성 프리 상태머신)도 동일 결과
PYTHONPATH=src python -m guardian replay --engine direct --out runs/direct
```

`replay`는 **사례별로 새 SQLite 상태 DB**를 만들어 늘 같은 상태에서 시작하고, 종료 후
`case_XX.json` · `run_log.json` · `summary.md`(표 + 초안/패치 원문 + 상태 DB 스냅샷)를 남깁니다.
`--engine auto`(기본)는 langgraph가 설치돼 있으면 `langgraph`, 없으면 `direct`를 씁니다.

## 3. 파이프라인 (설계 §3 ↔ 코드)

| 단계 | 설계 | 코드 | 하는 일 |
| --- | --- | --- | --- |
| 1 | Dedup & Noise Pre-Gate | `pre_gate.run_pre_gate` | `duplicate_event_id` → `duplicate_commit_sha` → `pr_already_closed` → `ignored_author` → `ignored_label` → `flaky_ci_keyword` → `rejected_pattern`. 매칭된 규칙을 **전부** `matched_rules`에 남기고 첫 번째를 대표 사유로 삼는다. |
| 2 | Deep Agent triage | `Pipeline.node_triage` | `score = severity × repo_weight`, `score < profile.silence_threshold`면 SILENT. 통과 시 하위 계획(`get_pr_metadata → read_pr_diff → [read_ci_failure_log] → read_action_history`)을 세운다. |
| 3 | Deliverable Generator | `Pipeline.node_deliverable` | 실제로 도구를 호출해 diff·CI 로그·이력를 읽고, 근거(`evidence`)·패치(`patch`)·회신 초안(`comment_draft`)을 생성. 초안 톤은 프로필에서 온다. |
| 4 | HITL Approval Gate | `Pipeline.node_approval` / `node_execute` | LangGraph `interrupt()`로 정지 → `APPROVE`/`EDIT`/`REJECT`. `REJECT`는 `rejected_patterns`에 저장돼 같은 유형 재제안을 막는다. |
| 5 | Trace & Export | `runner.py` | 단계별 span, 도구 호출, 상태 DB 스냅샷, LangSmith 설정 여부를 실행 기록에 포함. |

읽기 전용 도구(`tools.GuardianTools`)는 §3 지정 4종 그대로입니다.

```
get_pr_metadata(repo, pr_number)
read_pr_diff(repo, pr_number, file_filter=None, include_content=False)
read_ci_failure_log(repo, run_id)
read_user_profile() · read_action_history(pr_key)
```

`read_pr_diff`는 픽스처의 base/head 파일 스냅샷에서 `difflib`로 diff를 계산합니다(라이브 어댑터는
GitHub가 주는 diff를 그대로 반환하면 되고, `FixtureStore`가 유일한 교체 지점입니다).

## 4. 재생 시나리오 (설계 §5 · 5건 + EDIT 1건)

| Case | 이벤트 | 결과 | 근거 |
| --- | --- | --- | --- |
| 1 | `anthropics/claude-agent-sdk-python#1529` 리뷰 코멘트 (falsy non-string 버그) | **APPROVED** — 패치 2파일 + 영문 회신 초안 | `runs/sample/case_01.json` |
| 2 | `dependabot[bot]` 의존성 PR + `ETIMEDOUT` CI 실패 | **SILENT** @ pre_gate (`ignored_author`, +`ignored_label`, +`flaky_ci_keyword`) | `case_02.json` |
| 3 | Case 1과 같은 `commit_sha` 웹훅 재전송 / 이미 머지된 PR 코멘트 | **SILENT** @ pre_gate (`duplicate_commit_sha`, `pr_already_closed`) | `case_03.json` |
| 4 | `dev-team-skills#187` ruff 스타일 실패 → **REJECT**("사소한 스타일 수정은 코멘트 달지 마") → 다음 push에서 같은 유형 | **REJECTED** → 이후 **SILENT** (`rejected_pattern`) | `case_04.json` |
| 5 | `NomaDamas/k-skill#57` 리뷰 코멘트 | 기본 프로필 **SILENT**(점수 0.42 < 0.55) / `friendly_korean` 프로필 **APPROVED** + 한국어 초안 | `case_05.json` |
| 6 | `dev-team-skills#180` 리뷰 코멘트 → **EDIT** | **EDITED** — 사용자가 고친 문장으로 실행 | `case_06.json` |

합계: `SILENT 5 · APPROVED 2 · REJECTED 1 · EDITED 1` (이벤트 9건).
`summary.md`에는 사례별 도구 호출 내역, 패치 원문, 회신 초안, 상태 DB 스냅샷이 함께 들어 있습니다.

## 5. 개인화 — `config/user_profile.yaml`

§4.1 키는 그대로 유지하고, 아래 확장 키를 더했습니다(주석에 `(ext)` 표시).

| 키 | 의미 |
| --- | --- |
| `priority_repos` | 우선 레포. `repo_weight_priority`(1.0) 적용 |
| `ignore_authors` / `ignore_labels` | 무조건 침묵할 봇·라벨 |
| `silent_on_ci_flaky_keywords` | CI 로그에 이 문구가 있으면 일시 오류로 보고 침묵 |
| `draft_tone` | `concise_technical_en` ↔ `friendly_korean` — 초안 언어와 말투가 즉시 바뀐다 |
| `require_approval_for` | 승인이 필요한 외부 행동 목록(게이트가 이 값을 그대로 사용자에게 보여 줌) |
| `silence_threshold` (ext) | `score = severity × repo_weight`가 이 값 미만이면 침묵 |
| `repo_weight_priority` / `repo_weight_default` (ext) | 레포 가중치 |

`--profile <yaml>`로 프로필 파일을 통째로 바꿔 끼울 수 있어, 심사위원이 자기 취향으로 바꿔
같은 이벤트의 판단이 달라지는 것을 바로 확인할 수 있습니다.

## 6. 상태 DB (§4.2)

```sql
processed_events(event_id, pr_key, commit_sha, decision, stage, reason_code,
                 reason, deliverable_id, timestamp)
rejected_patterns(pr_key, repo, pattern_hash, pattern_signature, user_feedback,
                  event_id, created_at)          -- UNIQUE(pr_key, pattern_hash)
pending_approvals(deliverable_id, event_id, pr_key, commit_sha, status, created_at, payload)  -- (ext)
posted_actions(deliverable_id, action_type, target, mode, status, body, detail, executed_at)  -- (ext)
```

핵심 규칙(§4.2)은 `StateDB.find_handled_commit()` 하나에 모여 있습니다.
같은 `pr_key + commit_sha`에 `SILENT`/`DRAFT_READY`/`APPROVED`/`EDITED`/`REJECTED` 중 하나라도
있으면 Deep Agent 단계로 가지 않습니다. 거절 패턴은 커밋이 아니라 **이벤트 유형**
(`ci_failure:ruff`, `review_comment:<labels>`)으로 저장해, 다음 push에도 같은 유형이면 조용합니다.

## 7. LangGraph 사용 지점

`agent.GraphEngine`이 `StateGraph`를 컴파일하고 `MemorySaver` 체크포인터로 상태를 보존합니다.

```
START → pre_gate ─(SILENT)→ END
              └─→ triage ─(SILENT)→ END
                        └─→ deliverable → approval[interrupt()] → execute → END
```

* 승인 노드는 `langgraph.types.interrupt(request)`로 멈추고, 재개는 `Command(resume=answer)`입니다
  (`runner.resume`이 프로세스를 넘어 이어서 실행하는 증빙: `runs/hitl_demo/`).
* `thread_id`는 이벤트 ID라서 이벤트끼리 상태가 섞이지 않습니다.
* langgraph가 없으면 `DirectEngine`이 **같은 노드 함수**를 순서대로 실행하고, 승인 지점에서
  멈췄다가 `approval`이 들어오면 `execute`를 이어서 돌립니다(테스트에서 두 엔진 결과 동일 확인).

## 8. LangSmith / LLM 연결 (아직 필요한 것)

| 항목 | 현재 상태 | 연결 방법 |
| --- | --- | --- |
| LangSmith trace | **미설정** — 실행 기록에는 `langsmith.enabled=false`와 사유, 대신 `local_spans`가 남습니다 | `LANGSMITH_API_KEY`(+ `LANGSMITH_PROJECT`)를 넣고 `pip install -e .[langsmith]`. 트레이싱 환경변수는 `runner._trace_settings()`가 자동으로 세팅하고, LangGraph가 실행마다 전송합니다 |
| LLM 초안 | **휴리스틱 모델**(`agent.HeuristicDraftModel`, `draft_model="heuristic/v1"`, LLM 호출 없음) — 같은 근거면 같은 초안이 나와 재현 가능 | `HeuristicDraftModel.draft(ctx)` 자리에 LangChain `ChatOpenAI`/`ChatAnthropic` 호출을 넣으면 됩니다. `ctx`에 이미 근거·규칙 불릿·톤이 구조화돼 있고, 필요한 키는 `OPENAI_API_KEY` 또는 `ANTHROPIC_API_KEY` |
| 실제 GitHub 읽기 | 픽스처 재생 | `tools.FixtureStore`를 `gh api`/PyGithub 어댑터로 교체(도구 시그니처 동일) |
| 실제 코멘트 게시 | `actions.ActionExecutor`는 **항상 dry-run 기록만** 합니다(`LiveActionDisabled`) | 승인 후 실행할 어댑터를 `_dispatch`에 추가. 승인 게이트가 유일한 통로라는 설계는 유지 |

LLM/ LangSmith 키 없이도 **테스트·재생·산출물 생성이 전부 동작**하도록 만들었습니다(오프라인 실행 가능).

## 9. 검증 결과

```
python -m unittest discover -s tests -v     # 39 tests, OK
PYTHONPATH=src python -m guardian replay --out runs/repro    # 9 events → APPROVED 2 · SILENT 5 · REJECTED 1 · EDITED 1
# 검증 버전: langgraph==1.3.2 · langchain-core==1.9.4 · PyYAML==6.0.3 → requirements-lock.txt
```

테스트가 확인하는 것:

* 픽스처 기대값(판단·단계·사유·톤·문구·실행 결과) **9건 전부**
* Pre-Gate 규칙 단위 검증(중복 이벤트, 봇+라벨+flaky, 정상 통과, 거절 패턴, 다른 PR로 누출 없음)
* 개인화가 **살아 있음**: 임계치만 바꿔도, 레포만 승격해도, 톤만 바꿔도 결과가 달라진다
* 승인/거절/수정의 **영속성**: DB를 닫았다 다시 열어도(새 프로세스) 대기 건을 이어서 처리
* 생성된 패치가 **실제로 적용되고**(자체 unified-diff 적용기) 파이썬 파일이면 `compile()` 통과
* 외부 효과 없음: 모든 실행이 `mode=dry_run`, `status=simulated`, 읽기 도구에 쓰기 메서드 없음
* LangGraph `interrupt()` → `Command(resume=...)` 경로와 SILENT 시 인터럽트 없음

## 10. 한계 / 다음 단계

1. 라이브 GitHub 어댑터와 실제 코멘트 게시(별도 승인 후 실행) — 이 프로토타입은 재생·기록까지만.
2. LLM 초안 모델 — 지금은 규칙 기반이라 등록된 버그 유형(falsy 순서, E501/I001, lru_cache)에
   강하고 그 밖의 코드 형태에는 "수동 수정 필요"를 남깁니다(초안이 근거 없는 추측을 하지 않도록).
3. 이벤트 소스는 JSON 재생이며, 웹훅 서버(`Event Source`)는 범위 밖입니다.
4. 다중 프로세스 동시 실행 시 SQLite 잠금 — 운영에서는 `pending_approvals`를 큐로 교체.
