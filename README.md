# Pareto Plus 벤치마크 프로젝트

Pareto Plus API와 모델의 성능·응답 품질을 반복 가능하게 측정하고, 결과를 비교·분석하기 위한 프로젝트입니다. 개인 실험 프로젝트이며 벤치마크 절차와 평가 기준은 [`PLAN.md`](PLAN.md)에 단계적으로 정리합니다.

> **현재 상태:** 벤치마크 실행·채점 도구는 아직 구현되지 않았습니다. 현재 저장소에는 API를 직접 사용해 볼 수 있는 멀티턴 터미널 채팅 클라이언트만 있습니다. 채팅 응답을 공식 벤치마크 결과로 간주하지 마세요.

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

## 벤치마크 개발 방향

향후 작업은 재현성 있는 테스트 입력, 명시적인 평가 기준, 요청·응답 메타데이터와 오류 기록, 비교 가능한 결과 보고를 갖춘 벤치마크 도구를 만드는 것입니다. API 비용과 요청 한도, 데이터 사용 권한을 고려해 실행 규모를 통제합니다. 단계별 계획과 완료 기준은 [`PLAN.md`](PLAN.md)를 참고하세요.

## 해결된 이슈 기록

- **VS Code Copilot Chat 에이전트 응답 멈춤 (해결됨)**
  - 증상: Copilot Chat 에이전트 모드에서 `model: auto` 사용 시 간단한 요청도 5분 이상 끝나지 않았습니다.
  - 원인: zsh(powerlevel10k) 셸 통합 문제로 터미널 명령 완료 신호를 받지 못해 타임아웃까지 대기한 것입니다. Pareto Plus 쪽 문제는 아니었습니다.
  - 결과: 해결되었으며 Pareto Plus에는 문제가 없었습니다.
  - 관련 조사 자료(`bug_report/`)는 작업 트리에서 삭제했습니다. 필요하면 커밋 `42e988b`에서 복구할 수 있습니다.

## 확인할 이슈

- **Copilot Chat 응답이 `length`로 잘린 뒤 "Sorry, no response was returned" 표시 (미확인)**
  - 증상: 2026-12-14 17:43, 파일 4개를 읽은 다음 요청이 19초 만에 `finish_reason: length`로 잘렸고, Copilot이 에이전트 루프를 멈췄습니다(`Stop hook result: shouldContinue=false`).
  - 17:46에 "Try Again"으로 다시 보낸 요청도 19.7초 만에 `length`로 잘렸습니다. 이번에는 "테스트를 작성하겠습니다"라는 앞부분 문장만 화면에 남고 파일 생성은 일어나지 않았습니다. 테스트 파일 내용을 도구 호출 인자로 쓰던 중에 잘려서 도구 호출이 버려진 것으로 보입니다(추정). 이후 "왜 멈췄니"에 답한 모델(`openai/gpt-6.2-sol`)은 "제 실수"라고 설명했지만, 로그상 원인은 잘림입니다.
  - 같은 날 잘린 요청이 이 두 건을 포함해 7건입니다(19~41초). 나머지 5건은 대화 기록 요약 요청이었습니다. 두 건 모두 직전 요청이 `anthropic/claude-haiku-5-5`로 라우팅됐지만, Copilot 로그에는 잘린 요청의 라우팅 모델이 `auto`로만 남습니다.
  - Copilot은 `max_tokens`와 `max_completion_tokens`를 보내지 않습니다. 그래서 게이트웨이나 라우팅된 모델의 기본 출력 상한에 걸렸을 가능성이 있습니다(추정).
  - 직접 호출 결과 (2026-12-15, `bug_report/truncation_test.py --max-tokens none`, 입력 27토큰, 모델별 1회):

    | 요청 모델 | 라우팅 | finish_reason | completion_tokens | 전체 시간 |
    |---|---|---|---|---|
    | `auto` | `openai/gpt-6-luna` | stop | 14,297 | 65.4초 |
    | `anthropic/claude-haiku-5-5` | `anthropic/claude-haiku-5-5` | **length** | **4,096** | 12.6초 |
    | `openai/gpt-6-luna` | `openai/gpt-6-luna` | stop | 14,175 | 65.2초 |
    | `anthropic/claude-haiku-5-5` (`max_tokens: 16000` 명시) | `anthropic/claude-haiku-5-5` | stop | 14,165 | 39.4초 |

    `max_tokens`를 생략하면 `anthropic/claude-haiku-5-5`는 정확히 4,096토큰에서 잘렸고, 명시하면 같은 프롬프트를 14,165토큰까지 끝냈습니다. 4,096은 모델 한계가 아니라 `max_tokens`를 생략했을 때 적용되는 기본값입니다. `gpt-6-luna`는 생략해도 상한 없이 끝까지 생성했습니다.
  - 모델별 스캔 (2026-12-15 13:19, `bug_report/model_cap_scan.py`, `max_tokens` 생략, 모델별 1회, 출력 16,000자(약 9천 토큰)에서 중단):

    | 결과 | 모델 |
    |---|---|
    | 4,096토큰에서 잘림 | `anthropic/claude-opus-5-5`, `anthropic/claude-sonnet-5-5`, `anthropic/claude-haiku-5-5`, `anthropic/claude-fable-5-2` |
    | 8,192토큰에서 잘림 | `perceptron/perceptron-mk1.5` |
    | 약 9천 토큰까지 잘리지 않음 | `openai/gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6.2-astra`, `upstage/solar-mini4`, `qwen/qwen3.6-plus`, `qwen3.6-35b-a3b`, `qwen3.7-max`, `qwen3.7-flash`, `glm/glm-5.3`, `glm-5.3-flash`, `kimi/kimi-k3.1-pro`, `deepseek/deepseek-v4-pro`, `deepseek-v4-flash`, `grok/grok-4.3`, `grok-4.7` |
    | 판단 불가 (모델이 일찍 스스로 끝냄) | `anthropic/claude-sonnet-5`(1,272), `google/gemini-3.8-flash`(1,299), `gemma/gemma-4-26b-a4b-it`(251), `gemma/gemma-4-31b`(135), `upstage/solar-pro4`(40) |
    | 오류 | `qwen/qwen3.7-plus`, `qwen/qwen3.8-max-0902`, `kimi/kimi-k2.6` (30초 `upstream_timeout`), `google/gemini-robotics-er-2` (`upstream rejected the request`) |

    잘리는 모델은 Anthropic 5.x 계열 4개와 perceptron입니다. `auto`가 이 모델들로 라우팅되면 Copilot 요청이 잘릴 수 있습니다.
  - 남은 확인:
    1. Copilot에서 잘린 요청이 실제로 위 모델로 라우팅됐는지 프록시로 확인합니다. 지금은 직전 요청이 haiku-5-5였다는 것까지만 확인했습니다.
    2. Pareto Plus에 문의합니다: `max_tokens`가 없을 때 Anthropic 계열은 4,096, perceptron은 8,192가 적용되는 이유와, 다른 모델처럼 모델 최대 출력을 기본값으로 쓸 수 있는지.
    3. 판단 불가·오류 모델은 필요하면 다시 확인합니다.
  - 도구: `bug_report/pareto_logging_proxy.py`, `bug_report/truncation_test.py`, `bug_report/model_cap_scan.py`

## 보안 및 데이터

- 실제 API 키는 `.env`에만 저장하고 공유하거나 커밋하지 마세요. `.env.example`에는 가짜 값만 둡니다.
- 테스트 프롬프트와 결과에 개인정보, 비밀정보, 사용 권한이 없는 자료를 넣지 마세요.
- 벤치마크 결과를 공유할 때는 모델 ID, 실행 시각, 설정, 데이터셋 버전 등 재현에 필요한 정보를 함께 남기고, API 키와 민감한 응답 내용은 제외하세요.
