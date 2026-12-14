# VS Code Copilot Chat에서 Pareto Plus 사용 시 에이전트가 멈추는 문제

작성일: 2026-12-14

## 증상

VS Code Copilot Chat 에이전트 모드에서 Pareto Plus(`model: auto`)를 쓰면 "커밋해줘" 같은 간단한 요청도 5~10분 넘게 끝나지 않는다.

## 환경

- VS Code Copilot Chat, 에이전트 모드
- 엔드포인트: `https://pareto-plus.ai/clients/vscode/v1/chat/completions`, `model: auto`
- 설정: maxInputTokens 128000, maxOutputTokens 16000
- macOS, zsh (oh-my-zsh, powerlevel10k, conda, zsh-autosuggestions, zsh-syntax-highlighting)

## 원인

멈춘 시간은 Pareto Plus 응답을 기다린 시간이 아니다. Copilot의 터미널 도구(`run_in_terminal`)가 명령이 끝났다는 신호를 받지 못해 매번 300초 타임아웃까지 기다렸다.

| 명령 | 실행 시작 | 다음 단계 | 걸린 시간 |
|---|---|---|---|
| `git status --short --branch && git diff --stat ...` | 16:50:35 | 16:55:35 | 300초 |
| `mv ab_auto.csv bug_report/ && git status --short` | 16:59:59 | 17:04:59 | 300초 |
| `python3 -m unittest ...` (평소 8초) | 17:05:06 | 17:10:12 | 306초 |

- 1초도 안 걸리는 명령도 똑같이 5분이 걸렸다.
- 첫 번째 명령은 자동 승인이라 확인 창이 뜨지 않았는데도 5분을 기다렸다. 그래서 사용자 확인을 기다린 시간은 아니다.
- 같은 구간에 VS Code 로그에 `Shell integration failed to add capabilities within 10 seconds` 경고가 반복됐다.
- 같은 시간대 Pareto 호출 10건은 모두 2.5~13초 안에 정상 종료했다. 출력 잘림은 없었다.

"커밋해줘" 한 번에 터미널 명령이 2~3번 실행되므로, 5분씩 쌓여 10분 넘게 걸린다.

셸 통합이 왜 실패하는지는 아직 확인하지 않았다. zsh 설정(p10k instant prompt, oh-my-zsh 등)과의 충돌을 의심하고 있다.

## Pareto Plus 쪽 확인 결과

출력 잘림도 함께 의심했지만 이번 멈춤의 원인은 아니다.

- 직접 호출(`pareto_test_20261214_161646.json`): max_tokens 1000/2500/8000 모두 요청한 만큼 생성됐다. 게이트웨이가 출력을 자르지는 않는다. 27토큰 입력에도 TTFT가 3.2~4.6초였다.
- Copilot 로그(`out.csv`): Pareto 호출 150건 중 `length` 잘림이 5건(34~41초)이었다. 5건 모두 대화 기록 요약 요청(ConversationHistorySummarizer)이었다.
  - 15:20에는 잘린 응답에 `<summary>` 태그가 없어 백그라운드 요약이 실패했다(`background compaction failed`).
  - 15:28에 잘린 뒤에는 simple 모드 요약이 정상으로 끝났다(`openai/gpt-6-luna`, completion 4996, stop).
- 프록시 기록(`ab_auto.csv`): Copilot은 요청에 `max_tokens`와 `max_completion_tokens`를 넣지 않는다. 그래서 요약 요청이 잘린 상한은 Copilot 설정이 아니라 게이트웨이나 모델의 기본값일 가능성이 있다. 아직 검증하지 않았다.
- 응답 헤더에 `X-Request-Id`, `X-Router-Model`, `X-Router-Profile`이 온다. 같은 대화 안에서도 라우팅이 `openai/gpt-6-luna`에서 `google/gemini-3.8-flash`로 바뀌었다.

## 해결 방법 (미검증)

1. `.zshrc` 끝에 VS Code 셸 통합을 직접 불러오는 줄을 추가한다.
   ```bash
   [[ "$TERM_PROGRAM" == "vscode" ]] && . "$(code --locate-shell-integration-path zsh)"
   ```
2. 그래도 안 되면 VS Code 안에서만 p10k instant prompt나 플러그인을 하나씩 꺼서 원인을 좁힌다.

적용한 뒤에는 같은 요청을 다시 실행해서 터미널 명령 하나가 몇 초 안에 끝나는지 확인한다.

## 남은 일

- 셸 통합 실패 원인을 확인하고, 해결 방법을 적용해 재현 테스트하기
- 요약 요청 잘림: max_tokens 생략, 긴 입력, 동시 요청 조건에서 잘리는지 확인하기(`summary_truncation_matrix.py`, 아직 실행 안 함)
- 요약 요청이 잘렸을 때 어떤 모델로 라우팅됐는지 확인하기. Copilot 로그에는 `auto`로만 남는다.

## 자료

| 파일 | 내용 |
|---|---|
| `truncation_test.py`, `pareto_test_20261214_161646.json` | max_tokens별 직접 호출 결과 |
| `copilot_log_summary.py`, `out.csv` | Copilot Chat 로그 정리 (14:41~15:46 잘림 5건 포함) |
| `pareto_logging_proxy.py`, `ab_auto.csv` | 기록용 프록시와 16:49~17:10 재현 기록 |
| `summary_truncation_matrix.py` | 요약 요청 잘림 조건 조합 테스트 (미실행) |

`ab_auto.csv`의 `system_prefix` 열에는 Copilot 시스템 프롬프트 앞부분이 들어 있다. 외부에 공유하기 전에 확인한다.
