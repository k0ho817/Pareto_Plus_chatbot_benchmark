# Pareto Plus / VS Code Copilot Chat 이슈 정리

갱신일: 2026-12-15

## 요약

| # | 이슈 | 상태 | 원인 위치 |
|---|---|---|---|
| 1 | Copilot 에이전트가 터미널 명령마다 5분씩 멈춤 | 해결 | 로컬 zsh (powerlevel10k) |
| 2 | `max_tokens`를 생략하면 일부 모델 출력이 4,096·8,192토큰에서 잘림 → Copilot "응답 없음"·작업 중단 | 원인 확인, 문의 필요 | Pareto Plus 기본값 + Copilot |
| 3 | `response_format` 미지원 (400) | 확인 | Pareto Plus 게이트웨이 |
| 4 | `openai/gpt-6-luna`가 `stop`을 조용히 무시 | 확인 (luna만) | Pareto Plus 또는 업스트림 |
| 5 | HTTP 200인데 내용과 usage가 모두 0인 응답 | 재현됨 (10회 중 2회) | Pareto Plus |
| 6 | 429 응답에 `Retry-After`·요청 ID 없음 | 확인 | Pareto Plus 게이트웨이 |

## 환경

- VS Code Copilot Chat 에이전트 모드, `chatLanguageModels.json`의 사용자 지정 모델
  - `apiType: chat-completions`, `model: auto`, `maxInputTokens: 128000`, `maxOutputTokens: 16000`
- 엔드포인트: `https://pareto-plus.ai/clients/vscode/v1/chat/completions`
- macOS, zsh (oh-my-zsh, powerlevel10k, conda)
- 직접 호출 테스트는 모두 표준 라이브러리 스크립트로 했고, 별도 표시가 없으면 조건마다 1회 실행이다.

---

## 1. Copilot 에이전트가 터미널 명령마다 5분씩 멈춤 (해결)

**증상**: "커밋해줘" 같은 간단한 요청도 10분 넘게 끝나지 않았다.

**원인**: Pareto Plus와 관계없다. Copilot의 `run_in_terminal`이 명령 종료 신호를 받지 못해, 매번 정해진 대기 시간(10·15·60·300초)이 끝날 때까지 기다렸다.

- 2026-12-14 VS Code 로그에 남은 터미널 명령 21건 모두 대기 시간이 실제 실행 시간과 관계없이 10.001초, 15.003초, 60.007초, 300.3초처럼 딱 떨어졌다.
- 대기하는 동안 Pareto Plus로 나간 요청은 없었다. 대기가 끝나면 0.1~3초 안에 다음 요청이 나갔다.
- pty로 VS Code 셸 통합을 재현해 보니, 2022년 버전 powerlevel10k가 프롬프트를 다시 그리면서 VS Code가 심어 둔 프롬프트 신호(`OSC 633;A/B`)를 지웠다. p10k만 끄면 신호가 돌아왔다. instant prompt와 transient prompt만 끄는 것으로는 돌아오지 않았다.

**해결**: powerlevel10k를 1.21.1로 업데이트했다. 새 버전은 VS Code 셸 통합을 감지하면 자체 신호(`OSC 133`)를 보낸다. 업데이트 뒤 `git status`가 3.1초 만에 끝났다.

- 셸 통합은 `rich`가 아니라 `basic`으로 잡힌다.
- 문제가 생기면 Copilot 터미널에서만 p10k를 끄는 방법이 있다. Copilot은 자기 터미널에 `COPILOT_AGENT=1`을 넣으므로, `.zshrc`에서 이 값으로 분기하면 된다. pty 재현에서 효과를 확인했다.

## 2. `max_tokens` 생략 시 출력이 잘림 (원인 확인, 문의 필요)

**증상**

- 파일 4개를 읽은 다음 요청이 19초 만에 `finish_reason: length`로 잘렸고, 화면에 "Sorry, no response was returned"가 떴다(2026-12-14 17:43).
- "Try Again"을 눌러도 19.7초 만에 다시 잘렸다. 이번에는 "테스트를 작성하겠습니다"라는 문장만 남고 파일은 만들어지지 않았다.
- 같은 날 Copilot의 대화 기록 요약 요청도 5건이 34~41초에 `length`로 잘렸다. 그중 한 건은 `<summary>` 태그가 없어 백그라운드 요약이 실패했다.
- Copilot 로그에는 잘린 요청의 라우팅 모델이 `auto`로만 남는다. 앞의 두 건은 직전 요청이 `anthropic/claude-haiku-5-5`였다.

**원인**

1. Copilot은 `chat-completions` 방식에서 요청의 `max_tokens`를 일부러 지운다. 확장 코드에 `this.useMessagesApi || delete n.max_tokens`가 있고, 프록시 기록에서도 `max_tokens`가 늘 비어 있었다. 그래서 `maxOutputTokens: 16000` 설정은 서버로 전달되지 않는다.
2. Pareto Plus는 `max_tokens`가 없을 때 모델마다 다른 기본값을 쓴다.

| 요청 | finish_reason | 출력 토큰 |
|---|---|---|
| `anthropic/claude-haiku-5-5`, `max_tokens` 생략 | length | 4,096 |
| `anthropic/claude-haiku-5-5`, `max_tokens: 16000` | stop | 14,165 |
| `openai/gpt-6-luna`, `max_tokens` 생략 | stop | 14,175 |
| `auto`(→ gpt-6-luna), `max_tokens` 생략 | stop | 14,297 |

31개 모델을 `max_tokens` 없이 1회씩 호출한 결과(출력 약 9천 토큰에서 중단):

| 결과 | 모델 |
|---|---|
| 4,096에서 잘림 | `anthropic/claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `claude-fable-5-2` |
| 8,192에서 잘림 | `perceptron/perceptron-mk1.5` |
| 약 9천 토큰까지 안 잘림 | OpenAI 5개, Qwen 4개, GLM 2개, DeepSeek 2개, Grok 2개, `kimi-k3.1-pro`, `solar-mini4` |
| 판단 불가 (모델이 일찍 끝냄) | `claude-sonnet-5`, `gemini-3.8-flash`, `gemma` 2개, `solar-pro4` |
| 오류 | `qwen3.7-plus`, `qwen3.8-max-0902`, `kimi-k2.6` (30초 `upstream_timeout`), `gemini-robotics-er-2` (요청 거부) |

`auto`가 위 모델로 라우팅되면, 파일 작성처럼 출력이 긴 작업이 중간에 잘린다. 도구 호출 인자를 쓰던 중에 잘리면 그 호출은 버려진다. Copilot은 잘림을 화면에 알리지 않아서 "응답 없음"이나 작업 중단으로 보인다.

**확인하지 못한 것**

- Copilot에서 잘린 요청 자체가 위 모델로 라우팅됐는지. 프록시로 재현해야 한다.
- 4,096·8,192를 게이트웨이가 채워 넣는지, 업스트림에서 정해지는지.

**우회 방법**

| 방법 | 비고 |
|---|---|
| `max_tokens`를 항상 명시 (직접 만드는 클라이언트) | haiku는 16000을 주면 정상 |
| Copilot 모델을 잘리지 않는 모델로 고정 (예: `openai/gpt-6-luna`) | auto의 이점이 사라짐 |
| 로컬 프록시가 `max_tokens`를 채워서 전달 | 프록시를 항상 켜 둬야 함 |
| 사용자 지정 모델에 `"thinking": true` 추가 | Copilot 코드상 `max_completion_tokens`로 보냄. 실제 동작과 부작용은 미검증 |

## 3. `response_format` 미지원

`{"type": "json_object"}`를 넣으면 모델과 관계없이 400이 난다.

```
{"error":{"message":"response_format is not supported","type":"invalid_request_error","code":"unsupported_parameter"}}
```

`auto` 9회와, luna·haiku·gemini·qwen를 지정한 4회가 모두 같았다. JSON 모드를 쓰는 에이전트나 라이브러리는 이 요청에서 실패한다.

## 4. `openai/gpt-6-luna`가 `stop`을 무시

`stop: ["7"]`을 주고 1~10을 쓰게 하면, luna는 10회 모두 10까지 출력하고 `finish_reason: stop`을 돌려줬다. 오류는 없었다. `claude-haiku-5-5`는 6에서 멈췄다. `gemini-3.8-flash`와 `qwen3.7-flash`는 `max_tokens: 100`을 추론에 다 써서 출력이 비어 판단하지 못했다.

## 5. 내용과 usage가 0인 성공 응답

같은 케이스(`max_tokens: 30`, auto→gpt-6-luna) 10회 중 2회, 다음 응답이 왔다.

- HTTP 200, `finish_reason: length`
- content 빈 문자열, usage `0/0/0`
- 0.6~0.7초 만에 응답
- 요청 ID: `req_bded5f03af6a812fd6bb`, `req_97c4bcfae6be0411fc0a`

정상 응답은 같은 조건에서 usage가 `26/30/56`이다. 클라이언트는 이 응답을 "잘린 정상 응답"으로 받아들인다. 재현 조건은 아직 모른다.

## 6. 429 응답에 재시도 정보가 없음

동시 3개로 보내면 18초 동안 79건 중 17건이 429였다. 순차로 보내면 79건 중 재시도가 1회였다. 429 응답에는 `Retry-After`나 한도 관련 헤더가 없고, `X-Request-Id`도 없다. 클라이언트가 언제 다시 보내야 할지 알 수 없다.

## 참고 (버그 아님)

- 추론 모델은 출력 한도 안에서 추론 토큰을 먼저 쓴다. `max_tokens`가 작으면(30~100) 내용 없이 `length`로 끝난다.
- 27토큰짜리 입력에도 첫 토큰까지 2~4.6초가 걸린다.
- `auto` 라우팅 모델은 대화와 시점에 따라 바뀐다. 같은 대화 안에서 gpt-6-luna가 gemini-3.8-flash로 바뀌었고, 다른 대화에서는 gemma-4-31b, claude-haiku-5-5로 갔다. 짧은 테스트 프롬프트는 126건 모두 gpt-6-luna로 갔다.
- 정상 확인: 도구 호출(스트림·비스트림·결과 왕복·병렬·`tool_choice`), properties 없는 도구 스키마, developer 역할, 이미지 입력, `max_tokens`·`max_completion_tokens` 명시, 오류 처리(없는 모델 404, 잘못된 키 401, 잘못된 본문 400). 대부분 gpt-6-luna 기준이다.

## Pareto Plus 문의 초안

1. `max_tokens`가 없을 때 Anthropic 5.x 모델은 4,096, perceptron-mk1.5는 8,192로 출력이 잘린다. 다른 모델은 제한이 없다. VS Code Copilot은 `max_tokens`를 보내지 않으므로 auto 사용 시 작업이 중간에 끊긴다. 모델 최대 출력을 기본값으로 쓸 수 있는지 궁금하다.
2. `response_format`을 지원할 계획이 있는지.
3. `openai/gpt-6-luna`에서 `stop`이 적용되지 않는다.
4. 200 응답인데 내용과 usage가 0인 경우가 있다 (`req_bded5f03af6a812fd6bb`, `req_97c4bcfae6be0411fc0a`).
5. 429 응답에 `Retry-After`나 요청 ID를 넣어 줄 수 있는지.

## 남은 확인

- 프록시를 켜고 Copilot에서 잘림을 재현해, 잘린 요청의 `X-Router-Model`과 `completion_tokens` 확인 (이슈 2)
- `"thinking": true` 설정으로 Copilot이 `max_completion_tokens`를 보내는지 확인 (이슈 2)
- 다른 모델로 라우팅될 때의 도구 호출 동작
- 빈 성공 응답의 재현 조건 (이슈 5)
- gemini·qwen의 `stop`을 더 큰 `max_tokens`로 재확인 (이슈 4)

## 자료 (`bug_report/`)

| 파일 | 내용 |
|---|---|
| `pareto_logging_proxy.py`, `ab_auto.csv` | Copilot ↔ Pareto Plus 기록용 프록시와 2026-12-14 재현 기록 |
| `copilot_log_summary.py`, `out.csv` | Copilot Chat 로그 정리 (요약 요청 잘림 5건 포함) |
| `truncation_test.py`, `pareto_test_*.json` | `max_tokens`별·생략 직접 호출 |
| `model_cap_scan.py`, `model_cap_scan_20261215_131955.json` | 31개 모델 기본 출력 상한 스캔 |
| `api_conformance.py`, `api_conformance_20261215_*.json` | OpenAI 호환 동작 점검 (15개 케이스 + 오류 처리) |
| `summary_truncation_matrix.py` | 요약 요청 잘림 조건 조합 테스트 (미실행) |
| `test_*.py` | 위 스크립트 단위 테스트 (가짜 서버, 네트워크 호출 없음) |

`ab_auto.csv`의 `system_prefix` 열에는 Copilot 시스템 프롬프트 앞부분이 들어 있다. 외부에 공유하기 전에 확인한다.
