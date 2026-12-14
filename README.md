# Pareto Plus 터미널 채팅

Pareto Plus의 OpenAI 호환 Chat Completions API를 사용하는 간단한 멀티턴 터미널 채팅 프로그램입니다.

## 준비

1. Python 3.10 이상을 준비합니다.
2. 의존성을 설치합니다.
3. `.env.example`을 `.env`로 복사하고 `PARETO_PLUS_API_KEY`에 발급받은 키를 입력합니다.
4. 실행합니다.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python chat.py
```

기본 모델은 라우터가 선택하는 `auto`입니다. 다른 모델을 쓰려면 `.env`의 `PARETO_PLUS_MODEL`에 `/v1/models` 응답의 모델 ID를 설정하세요.

- `/clear`: 현재 대화 기록 초기화
- `/exit` 또는 `/quit`: 종료

대화는 실행 중 메모리에 보관하고 매 요청에 전체 대화 기록을 보냅니다. API 요청과 답변은 Pareto Plus 서비스의 데이터 처리 정책에 따라 저장·처리될 수 있으므로 민감한 정보를 입력하지 마세요. `.env`는 Git에 커밋하지 않도록 `.gitignore`에 포함되어 있습니다.
