# 2026 LangChain Personal Agent Hackathon 상세 설계서

> **목표**: 별도 본선 발표 없이 제출본(코드·10쪽 설명서·3분 영상·실행 기록 5건)만으로 평가받는 해커톤 규정에 맞춰, 심사 기준 100점을 정조준한 **실동작 퍼스널 에이전트** 설계.

---

## 1. 작품 개요
- **작품명**: **Silent-First PR & CI Guardian**
- **타깃 사용자**: 다수의 GitHub 저장소·오픈소스 PR·CI 알림을 매일 확인해야 하는 **백엔드/소프트웨어 개발자**
- **사용자 목표 & 선호**:
  - 사소한 봇 알림·중복 이벤트·이미 처리된 PR로는 방해받지 않고(**Silence-First**),
  - 진짜 내 판단이나 코드 수정이 필요한 이벤트(리뷰 코멘트 요청, CI 실패, Breaking Change)만 원문 Diff/로그까지 읽어서 **바로 복붙 가능한 회신·패치 초안**까지 준비해 주길 원함.
  - 단, GitHub에 코멘트를 게시하거나 워크플로우를 재실행하는 등 **외부 상태를 바꾸는 행동은 반드시 사용자 승인 후 실행**함.

---

## 2. 심사 기준(100점) 대응 전략
| 심사 항목 | 배점 | 핵심 설계 반영 |
| --- | --- | --- |
| **실제 유용성** | 30 | GitHub PR 알림·CI 로그를 일일이 열어보는 수고를 없애고, 즉시 적용 가능한 패치 코드·리뷰 답변 초안을 산출물로 제공 |
| **판단 정확성** | 25 | **2단계 판단 관문(Pre-Gate + Deep Agent)**: 이미 처리한 커밋 SHA·단순 Dependabot/Linter 봇 노이즈·닫힌 PR은 개입하지 않고 `SILENT` 기록만 남김 |
| **작업 완수** | 20 | `Deep Agents`가 이벤트 수신 → `read_pr_diff` / `read_ci_log` / `read_state_history` 도구 호출 → 수정 초안 생성 → 로컬/GitHub 재현 가능 |
| **개인화** | 15 | `user_profile.yaml`(관심 레포 가중치, 무시할 봇/라벨, 답변 톤, 침묵 임계치)을 바꾸면 동일 이벤트에서도 개입/침묵/초안 톤이 즉시 달라짐 |
| **통제 · 추적** | 10 | `LangSmith Trace` 연결(선택, 미설정 시 로컬 span 기록) + 외부 액션(코멘트 등록) 전 `interrupt()` 승인 대기 + 거절(`REJECT`) 시 상태에 반영해 재제안 방지 |

---

## 3. 시스템 아키텍처
```text
[Event Source: GitHub Webhook / Local Event Replay JSON]
   │
   ▼
[1. Dedup & Noise Pre-Gate (Rule + State DB)]
   ├─ 동일 commit_sha / 기처리 event_id / 사용자 거절 이력 존재? ──▶ [SILENT (로그만 기록)]
   │
   ▼ (신규·유효 후보만 통과)
[2. LangChain Deep Agents Core]
   ├─ Planning & Sub-steps (Deep Agents)
   ├─ Read-only Tools:
   │    • get_pr_metadata(repo, pr_number)
   │    • read_pr_diff(repo, pr_number, file_filter)
   │    • read_ci_failure_log(repo, run_id)
   │    • read_user_profile() & read_action_history(pr_key)
   └─ 판단: 개입 불필요(단순 오타/무관 코멘트) ──▶ [SILENT (보류 사유 기록)]
   │
   ▼ (실질적 대응 필요 시)
[3. Deliverable Generator]
   └─ 근거(파일명·라인·CI 에러 요약) + 수정 패치/리뷰 회신 초안 생성
   │
   ▼
[4. Human-in-the-Loop Approval Gate (LangGraph Interrupt)]
   ├─ [APPROVE] ──▶ post_github_comment / trigger_action (실제 실행)
   ├─ [EDIT]    ──▶ 사용자 수정본으로 실행
   └─ [REJECT]  ──▶ 거절 사유를 State DB에 영구 기록 (유사 건 재개입 차단)
   │
   ▼
[5. LangSmith Trace & Run Log Exporter (5건 이상 실행 기록 자동 추출)]
```

---

## 4. 핵심 상태 및 개인화 스키마
### 4.1 `user_profile.yaml` (개인화 설정)
```yaml
user_id: "dongjin_backend"
preferences:
  priority_repos:
    - "DongJinNam/dev-team-skills"
    - "anthropics/claude-agent-sdk-python"
  ignore_authors:
    - "dependabot[bot]"
    - "github-actions[bot]"
  silent_on_ci_flaky_keywords:
    - "ETIMEDOUT"
    - "rate limit exceeded"
  draft_tone: "concise_technical_en"   # 변경 시 한국어/정중체 등으로 즉시 전환
  require_approval_for:
    - "post_pr_comment"
    - "rerun_workflow"
```

### 4.2 `state.sqlite` (중복·침묵·거절 추적)
- `processed_events(event_id, pr_key, commit_sha, decision, reason, timestamp)`
- `rejected_patterns(pr_key, pattern_hash, user_feedback, created_at)`
- **핵심 규칙**: 동일 `pr_key + commit_sha`에 대해 이미 `DRAFT_READY` 또는 `REJECTED`가 있으면 Deep Agent 호출 전 단계 또는 읽기 도구 확인 단계에서 즉시 `SILENT` 반환.

---

## 5. 필수 제출물: 핵심 실행 기록 6건 시나리오 설계
공고상 **"행동한 사례, 침묵·보류·승인 거절 사례 등 5건 이상"** 요건을 충족하는 로컬 재생(Replay) 시나리오 세트:

1. **Case 1 (정상 개입 + 승인 실행)**:
   - 이벤트: `anthropics/claude-agent-sdk-python#1529`에 리뷰어 코멘트("isinstance 체크 순서로 falsy non-string 통과 버그") 도착.
   - 에이전트 동작: `read_pr_diff`로 해당 함수 원문 확인 → 수정 코드 패치 + 리뷰어 회신 영문 초안 생성 → 승인 요청 → 사용자 `APPROVE` → 기록 완료.
2. **Case 2 (침묵 - 노이즈 필터링)**:
   - 이벤트: `dependabot[bot]`의 마이너 버전 업 PR 생성 + `ETIMEDOUT` 일시적 네트워크 CI 실패.
   - 에이전트 동작: `user_profile.yaml` 및 로그 확인 후 일시적 flaky 오류·무시 대상 봇으로 판정 → 사용자에게 말 걸지 않고 `SILENT` 로그만 기록.
3. **Case 3 (침묵 - 중복·기해결 차단)**:
   - 이벤트: Case 1과 동일한 `commit_sha`에 대해 10분 뒤 웹훅 재전송(또는 이미 머지 완료된 PR 이벤트).
   - 에이전트 동작: `read_action_history` 조회 결과 기처리 상태 확인 → 중복 알림 없이 `SILENT` 종료.
4. **Case 4 (승인 거절 반영 및 학습)**:
   - 이벤트: CI 스타일 체크(`ruff`) 경고 발생 → 에이전트가 자동 수정 코멘트 초안 제안.
   - 사용자 동작: `REJECT` ("사소한 스타일 수정은 코멘트 달지 마") → `rejected_patterns`에 저장 → 이후 동일 유형 이벤트 재발 시 자동 `SILENT`.
5. **Case 5 (개인화 설정 변경 반응)**:
   - 변화: `user_profile.yaml`의 `draft_tone`을 `concise_technical_en` → `friendly_korean`으로 변경하고, 무시했던 레포를 `priority_repos`에 추가.
   - 결과: 동일 유형 리뷰 이벤트에서 침묵 대신 한국어 친절한 톤의 회신 초안을 생성함을 재현.
6. **Case 6 (수정 승인 `EDIT` 경로)**:
   - 이벤트: 에이전트가 생성한 회신 초안을 사용자가 직접 다듬어 `Command(resume={"decision": "EDIT", ...})`로 재개.
   - 결과: 사용자 수정본을 최종 결과물로 채택·기록하고 이후 승인 이력에 반영.

---

## 6. 구현 스택 & 추후 개발 일정 (12/21 마감 기준)
- **언어/프레임워크**: Python 3.11+, `langchain`, `deepagents`, `langgraph`, `langsmith`
- **저장소 구조**:
  - `src/guardian/` (`agent.py`, `pre_gate.py`, `state_db.py`, `models.py`, `tools.py`, `config.py`, `actions.py`, `runner.py` 등 10개 파일: LangGraph 파이프라인, Pre-Gate 7규칙, HITL `interrupt()`/`Command(resume=...)`, SQLite 영속성)
  - `config/` (`user_profile.yaml`, `user_profile.friendly_ko.yaml` 개인화 프로필)
  - `fixtures/` (로컬 JSON 이벤트 재생 데이터 — 선택적 GitHub/LLM 하이브리드 연동 지원)
  - `tests/` (39개 단위·통합 테스트)
  - `requirements-lock.txt` (검증 환경에서 실제 설치된 버전 고정 — `langgraph==1.3.2`, `langchain-core==1.9.4`, `PyYAML==6.0.3` 등 38개)
  - `runs/` (`sample/`, `hitl_demo/`, `test_results.txt` 실행 기록 및 리플레이 결과)
- **일정 (안)**:
  - **12/11 (완료)**: 핵심 코드(`src/guardian/` + `state.sqlite` + 6사례 9이벤트 리플레이 + 39개 테스트 통과) 구현 및 공개 GitHub 저장소(`DongJinNam/silent-first-pr-ci-guardian`) 구축, `requirements-lock.txt`로 검증 버전 고정, 제출 원고 초안(`05_submission_doc_draft.md`, 10쪽 구성) 및 3분 데모 스크립트 초안(`06_demo_script.md`) 작성 완료
  - **12/12 ~ 12/14**: AIFactory + Luma(`https://luma.com/qh5j0yhv`) 참가 신청, 선택적 Case 1 실 LLM·LangSmith 하이브리드 트레이스 연동(시간 허용 시)
  - **12/15 ~ 12/17**: **제출 산출물 마감 구간** — (1) `05_submission_doc_draft.md`를 10쪽 PDF로 변환·교정(스크린샷·표 삽입), (2) `06_demo_script.md`대로 3분 데모 영상 촬영·편집(침묵 → 개입/`--hold`·`resume` → 거절 학습 → 개인화), (3) PDF·영상 Drive 제출 폴더 반영
  - **12/18 ~ 12/20**: 최종 커밋 고정 및 사전 제출 완료 (마감 12/21 20:00)
