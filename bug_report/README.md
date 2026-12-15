# Pareto Plus 버그 탐색 도구

VS Code Copilot Chat 등에서 Pareto Plus(`model: auto`)를 쓰며 발견한 문제를 재현하고 원인을 좁히는 도구 모음이다.
벤치마크 도구가 아니며, 결과를 벤치마크 결과로 쓰지 않는다. 모두 표준 라이브러리만 쓴다.
찾은 이슈와 근거는 [`BUG_REPORT.md`](BUG_REPORT.md)에 정리한다.

실제 API를 부르는 스크립트는 모두 유료 호출이다. 실행 전에 요청 수를 보여 주고 확인을 묻는다(`--yes`로 생략).
`--dry-run`은 계획만 보여 준다. API 키는 `--env-file`(기본 `.env`)의 `PARETO_PLUS_API_KEY`에서 읽고, 결과 파일에 남기지 않는다.

| 파일 | 용도 |
|---|---|
| `truncation_test.py` | max_tokens 별 직접 호출로 게이트웨이 출력 잘림 여부 확인 (결과: `pareto_test_*.json`) |
| `copilot_log_summary.py` | Copilot Chat 출력 로그 → 표/CSV (`out.csv`) |
| `pareto_logging_proxy.py` | VS Code와 Pareto Plus 사이 기록용 로컬 리버스 프록시 |
| `test_pareto_logging_proxy.py` | 프록시 단위 테스트 (로컬 가짜 업스트림, 네트워크 호출 없음) |
| `summary_truncation_matrix.py` | 요약 요청과 비슷한 조건 조합으로 직접 호출해 출력 잘림 찾기 (유료 호출) |
| `test_summary_truncation_matrix.py` | 위 스크립트 단위 테스트 (로컬 가짜 서버, 네트워크 호출 없음) |
| `model_cap_scan.py` | `max_tokens` 생략 시 모델별 기본 출력 상한 스캔 (결과: `model_cap_scan_*.json`, 유료 호출) |
| `api_conformance.py` | OpenAI 호환 동작 점검, 15개 케이스 + 오류 처리 (결과: `api_conformance_*.json`, 유료 호출) |
| `test_api_conformance.py` | 위 스크립트 단위 테스트 (로컬 가짜 서버, 네트워크 호출 없음) |

## 모델별 기본 출력 상한 스캔

`max_tokens`를 빼고 긴 글을 요청해, 각 모델이 몇 토큰에서 `length`로 끝나는지 본다.
비용을 줄이려고 출력이 `--stop-chars`(기본 16000자, 약 9천 토큰)를 넘으면 스트림을 끊는다.

```bash
python bug_report/model_cap_scan.py --dry-run
```

- 기본 대상은 `/models` 목록에서 `auto` 계열을 뺀 전부다. `--models`로 지정하거나 `--exclude`로 뺀다.
- 기본 동시 요청 4개, 타임아웃 240초.
- 판정:

| 판정 | 뜻 |
|---|---|
| `capped` | `finish_reason: length`로 끝남. 이 토큰 수가 기본 상한 |
| `no_cap_below_threshold` | `--stop-chars`까지 잘리지 않음. 상한이 그보다 크거나 없음 |
| `finished` | 모델이 스스로 `stop`으로 일찍 끝냄. 상한 판단 불가 |
| `error` | HTTP 오류, 타임아웃 등 |
| `unknown` | 그 밖의 `finish_reason`, 또는 `finish_reason` 없이 끝남 |

단위 테스트는 없다. 가짜 서버를 띄워 직접 확인만 했다.

## OpenAI 호환 동작 점검

에이전트·라이브러리가 기대하는 OpenAI chat-completions 동작을 케이스별로 확인한다.
`auto`는 요청마다 라우팅이 바뀔 수 있어 케이스마다 반복하고, 결과를 실제 라우팅 모델(`X-Router-Model`)별로 묶는다.

```bash
python bug_report/api_conformance.py --list
```

```bash
python bug_report/api_conformance.py --dry-run
```

| 케이스 | 확인 내용 |
|---|---|
| `max_tokens`, `max_completion_tokens` | 출력 상한을 지키고 `length`로 끝나는지 |
| `nonstream_basic`, `stream_basic` | 기본 응답, SSE 형식, `[DONE]`, usage |
| `tool_nonstream`, `tool_stream` | 도구 호출 인자가 올바른 JSON으로 오는지 |
| `tool_roundtrip` | 도구 결과를 돌려준 뒤 이어서 답하는지 |
| `parallel_tools` | 한 번에 여러 도구를 호출하는지 |
| `tool_choice_forced`, `tool_choice_none` | `tool_choice`를 따르는지 |
| `tool_no_properties` | `properties` 없는 도구 스키마를 받는지 |
| `json_mode` | `response_format: json_object` |
| `stop_sequence` | `stop`을 지키는지 |
| `developer_role` | `developer` 역할 메시지 |
| `vision` | 이미지 입력 |

오류 처리 케이스 4개(없는 모델, 잘못된 키, messages 누락, 깨진 JSON)도 함께 돈다. `--no-error-cases`로 뺀다.

- 기본값: 모델 `auto`, 케이스당 5회, 동시 요청 1개, 타임아웃 120초. 전체 79건이다.
- 판정은 `pass`, `fail`, `warn`, `error`다. 서버가 요청 형식을 거부(400·404·415·422)하거나 응답이 기대와 다르면 `fail`이다.
  429·5xx·타임아웃은 판단할 수 없으므로 `error`로 둔다.
- 429는 5초부터 2배씩 기다리며 `--retries`(기본 3)회 다시 시도한다. 재시도 횟수는 결과에 남는다.
  동시 요청 3개로 돌리면 429가 잦았다.
- 케이스당 출력은 30~300토큰으로 제한한다. 추론 모델은 이 안에서 추론 토큰을 먼저 써서 내용 없이 끝날 수 있다(`warn`).
- 특정 모델이나 케이스만 보려면 다음처럼 실행한다.

```bash
python bug_report/api_conformance.py --models openai/gpt-6-luna anthropic/claude-haiku-5-5 --cases stop_sequence json_mode --reps 1 --no-error-cases
```

결과 JSON에는 실행 설정(`meta`)과 요청별 상태, 응답 헤더(`X-Request-Id`, `X-Router-*`), finish_reason, usage, 내용 앞부분, 오류 본문이 남는다.

## 요약 요청 잘림 조건 조합 테스트

Copilot은 요약 요청에도 `max_tokens`를 보내지 않는다(프록시로 확인). `truncation_test.py`는 항상
`max_tokens`를 넣고 짧은 입력으로 하나씩 호출했으므로, 아래 조합은 아직 검증되지 않았다.

| 조건 | 기본값 |
|---|---|
| `--max-tokens` | `none`(요청에서 생략) / `16000` |
| `--concurrency` | `1` / `2`(같은 요청 2개 동시) |
| `--models` | `auto` / `openai/gpt-6-luna` |
| `--reps` | `3` |
| `--input-tokens` | `30000` (시드 고정 합성 코딩 대화, 영문 4글자≈1토큰 추정) |

기본값이면 그룹 24개, 요청 36건, 입력만 약 109만 토큰을 쓴다. 출력도 긴 요약을 요구해 상한까지 나올 수 있다.
먼저 `--dry-run`으로 계획을 보고, 필요하면 `--reps 1`이나 `--input-tokens`로 줄인다. 실행 전에 확인을 묻는다.

```bash
python bug_report/summary_truncation_matrix.py --dry-run
```

결과는 `summary_matrix_<시각>.json`에 원시 결과(요청별 상태·라우팅 헤더·finish_reason·usage·TTFT·전체 시간·오류)와
조건별 요약, 실행 설정(시드·입력 해시·프롬프트)을 함께 저장한다. `finish_reason` 없이 끝난 스트림은 오류로 기록한다.
입력은 합성 텍스트라 Copilot의 실제 요약 프롬프트·도구 정의와는 다르다.

## 기록용 프록시

```bash
python bug_report/pareto_logging_proxy.py --label A-auto
```

VS Code에서 Pareto Plus 엔드포인트의 앞부분만 바꾼다.

```
https://pareto-plus.ai/clients/vscode/v1/chat/completions
→ http://127.0.0.1:8787/clients/vscode/v1/chat/completions
```

- 경로·헤더·본문을 그대로 업스트림에 넘기고, SSE 스트림은 받는 즉시 그대로 전달한다.
  단, SSE를 읽을 수 있도록 업스트림에 `Accept-Encoding: identity`를 보낸다.
- 요청이 끝날 때마다 `proxy_log_<시각>.csv`에 한 줄을 추가한다. 주요 열:
  `max_tokens`, `max_completion_tokens`, `n_messages`, `n_tools`, `system_prefix`(첫 system 메시지 앞 120자),
  `x_request_id`, `x_router_model`, `x_router_profile`, `response_model`, `finish_reason`,
  `tool_calls`(모델이 호출을 요청한 도구 이름, 쉼표 구분. 인자는 기록하지 않음),
  `prompt_tokens`/`completion_tokens`/`total_tokens`, `ttfb_s`, `ttft_s`, `total_s`,
  `concurrent_at_start`(시작 시점에 진행 중이던 다른 요청 수), `client_disconnected`(VS Code 취소), `error`.
- 요청을 받는 즉시 터미널에 `→ #n 시작` 줄을 찍는다. 시작 줄만 있고 완료 줄이 없으면 업스트림 응답을 기다리는 중이다.
  https로 잘못 접속하면 `[프록시 오류] ... TLS(https) 접속 시도` 경고를 찍는다.
- `ttft_s`는 프록시가 요청을 받은 때부터 첫 content/tool_calls/reasoning 델타까지의 시간이다.
- Authorization 헤더는 기록하지 않는다. 오류 본문에 키가 섞여 오면 CSV에는 `***`로 가린다.
- `system_prefix`에는 Copilot 시스템 프롬프트 일부가 들어간다. 외부 공유 전 내용을 확인하고,
  필요 없으면 `--system-chars 0`으로 끈다.
- 기본 바인딩은 `127.0.0.1:8787`이다 (`--port`, `--host`, `--upstream`, `--timeout`).

### A/B 비교

```bash
python bug_report/pareto_logging_proxy.py --label A-auto --csv ab_auto.csv
```

```bash
python bug_report/pareto_logging_proxy.py --label B-luna --model openai/gpt-6-luna --csv ab_luna.csv
```

`--model`은 요청 본문의 `model`만 바꿔 보낸다. CSV에 `requested_model`(Copilot이 보낸 값)과
`sent_model`(실제로 보낸 값)이 함께 남는다. 두 실행은 같은 VS Code 요청(같은 작업 폴더·같은 프롬프트)으로
재현해야 비교가 의미 있다.

## 테스트

모든 단위 테스트는 로컬 가짜 서버를 쓰므로 네트워크 호출과 비용이 없다.

```bash
python -m unittest discover -s bug_report -p "test_*.py"
```
