# Pareto Plus 버그 탐색 및 벤치마크 프로젝트

Pareto Plus API를 대상으로 하는 개인 실험 프로젝트입니다. 두 가지 트랙으로 진행합니다.

- **버그 탐색·리포트:** 실제 사용(VS Code Copilot Chat 등)과 재현 가능한 테스트로 API 동작 문제를 찾고, 근거와 함께 [`bug_report/BUG_REPORT.md`](bug_report/BUG_REPORT.md)에 기록합니다.
- **벤치마크:** 통제된 조건에서 응답 품질과 비용을 반복 가능하게 측정하고 비교합니다.

계획과 완료 기준은 [`PLAN.md`](PLAN.md)에 정리합니다.

> **현재 상태:** 버그 탐색용 진단 스크립트(기록용 프록시, 출력 상한 스캔, OpenAI 호환 점검 등)는 `bug_report/`에 있습니다. 벤치마크 실행·채점 도구는 아직 구현되지 않았습니다. 채팅 클라이언트 응답과 진단 스크립트 결과를 벤치마크 결과로 간주하지 마세요.

## Pareto Plus란?

[Pareto Plus](https://pareto-plus.ai/)(운영: LabQ)는 여러 AI 제공사(OpenAI, Anthropic, Google, Qwen, DeepSeek 등)의 모델을 **하나의 OpenAI 호환 API(`https://pareto-plus.ai/v1`)**로 호출할 수 있게 해주는 **통합 AI 게이트웨이 겸 모델 라우터 서비스**입니다.

주요 특징은 다음과 같습니다:

1. **통합 API 게이트웨이:** 단일 API 키와 표준 OpenAI SDK 호환 규격(`POST /v1/chat/completions`, `GET /v1/models`)으로 여러 제공사 모델에 접근합니다.
2. **오토 모델 라우팅 (`model: "auto"`):** 요청 내용, 라우팅 프로필(`X-Router-Profile`), 비용 티어(`X-Router-Cost-Tier`) 설정에 따라 최적의 모델을 자동으로 선택합니다.
3. **자동 폴백 (Fallback):** 1순위 모델 호출이 실패(타임아웃, 429 레이트 리밋, 5xx 오류 등)하면 설정된 풀 내 다른 후보 모델로 최대 3회까지 자동 재시도합니다.
4. **보안 가드레일 & 프롬프트 최적화:**
   - 개인정보(주민번호, 전화번호, 이메일, 카드번호 등) 탐지 및 마스킹/차단
   - 차단어 검사
   - 다중 턴 요청 시 이전 기록 자동 문장 압축(`X-Prompt-Compression`)을 통한 입력 토큰 절감
5. **라우팅 메타데이터 제공:** 비스트리밍 응답의 `x_router` 필드 및 응답 헤더(`X-Router-Model`, `X-Request-Id` 등)를 통해 실제로 응답한 모델, 시도별 지연 시간(latency_ms)과 상태를 투명하게 확인할 수 있습니다.

## 현재 구현: 터미널 채팅

### 준비 및 실행

Python 3.10 이상을 준비한 뒤 프로젝트 루트에서 실행합니다.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

`.env`를 열어 `PARETO_PLUS_API_KEY`에 본인의 API 키를 입력하고 실행합니다.

```sh
python chat.py
```

기본 모델은 Pareto Plus 라우터가 선택하는 `auto`입니다. 특정 모델을 사용하려면 `.env`의 `PARETO_PLUS_MODEL`에 `/v1/models` 응답의 모델 ID를 설정합니다.

- `/clear`: 현재 대화 기록 초기화
- `/exit` 또는 `/quit`: 종료

대화 기록은 실행 중 메모리에 보관되며, 서버가 대화 상태를 유지하지 않으므로 매 요청마다 전체 기록을 보냅니다. API 요청과 답변은 Pareto Plus의 데이터 처리 정책에 따라 저장·처리될 수 있으니 민감하거나 개인정보가 포함된 내용을 입력하지 마세요.

## 프로젝트 구성

| 경로 | 내용 |
|---|---|
| `chat.py` | 수동 확인용 멀티턴 터미널 채팅 클라이언트 |
| `bug_report/` | 버그 탐색 스크립트, 단위 테스트, 원시 결과, [`BUG_REPORT.md`](bug_report/BUG_REPORT.md). 사용법은 [`bug_report/README.md`](bug_report/README.md) |
| `PLAN.md` | 두 트랙의 계획, 완료 기준, 보류 중인 결정 |

## 벤치마크 개발 방향

향후 작업은 재현성 있는 테스트 입력, 명시적인 평가 기준, 요청·응답 메타데이터와 오류 기록, 비교 가능한 결과 보고를 갖춘 벤치마크 도구를 만드는 것입니다. API 비용과 요청 한도, 데이터 사용 권한을 고려해 실행 규모를 통제합니다. 단계별 계획과 완료 기준은 [`PLAN.md`](PLAN.md)를 참고하세요.

## 버그 리포트

VS Code Copilot Chat에서 Pareto Plus를 쓰며 찾은 문제와 조사 결과는 [bug_report/BUG_REPORT.md](bug_report/BUG_REPORT.md)에 정리했습니다. 조사에 쓴 스크립트와 원시 결과도 `bug_report/`에 있습니다.

- 해결: Copilot 에이전트가 터미널 명령마다 5분씩 멈추던 문제. 원인은 로컬 zsh(powerlevel10k)였습니다.
- 확인 중: `max_tokens`를 생략하면 Anthropic 5.x 모델 출력이 4,096토큰에서 잘리는 문제, `response_format` 미지원, `stop` 무시, 내용과 usage가 0인 성공 응답, 429 응답 헤더 누락.

## 보안 및 데이터

- 실제 API 키는 `.env`에만 저장하고 공유하거나 커밋하지 마세요. `.env.example`에는 가짜 값만 둡니다.
- 테스트 프롬프트와 결과에 개인정보, 비밀정보, 사용 권한이 없는 자료를 넣지 마세요.
- 벤치마크 결과를 공유할 때는 모델 ID, 실행 시각, 설정, 데이터셋 버전 등 재현에 필요한 정보를 함께 남기고, API 키와 민감한 응답 내용은 제외하세요.
