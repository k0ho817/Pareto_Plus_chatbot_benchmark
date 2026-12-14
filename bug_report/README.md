# Copilot Chat + Pareto Plus 멈춤 조사

벤치마크가 아니라, VS Code Copilot Chat(에이전트 모드)에서 Pareto Plus(`model: auto`)를 쓸 때
단순 요청이 오래 멈추는 문제를 조사하는 임시 도구 모음이다. 모두 표준 라이브러리만 쓴다.

| 파일 | 용도 |
|---|---|
| `truncation_test.py` | max_tokens 별 직접 호출로 게이트웨이 출력 잘림 여부 확인 (결과: `pareto_test_*.json`) |
| `copilot_log_summary.py` | Copilot Chat 출력 로그 → 표/CSV (`out.csv`) |
| `pareto_logging_proxy.py` | VS Code와 Pareto Plus 사이 기록용 로컬 리버스 프록시 |
| `test_pareto_logging_proxy.py` | 프록시 단위 테스트 (로컬 가짜 업스트림, 네트워크 호출 없음) |
| `summary_truncation_matrix.py` | 요약 요청과 비슷한 조건 조합으로 직접 호출해 출력 잘림 찾기 (유료 호출) |
| `test_summary_truncation_matrix.py` | 위 스크립트 단위 테스트 (로컬 가짜 서버, 네트워크 호출 없음) |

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

### 테스트

```bash
python -m unittest bug_report/test_pareto_logging_proxy.py -v
```
