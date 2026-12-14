import os
import sys

from dotenv import load_dotenv
from openai import APIError, AuthenticationError, OpenAI, RateLimitError
from openai.types.chat import ChatCompletionMessageParam


# Pareto Plus의 OpenAI 호환 API 기본 주소
BASE_URL = "https://pareto-plus.ai/v1"


def main() -> int:
    # 현재 디렉터리의 .env 파일에서 API 키와 선택적 모델 설정을 읽습니다.
    load_dotenv()
    # 키가 없으면 요청을 보내지 않고 설정 방법을 안내합니다.
    api_key = os.getenv("PARETO_PLUS_API_KEY", "").strip()
    if not api_key:
        print("오류: .env 파일에 PARETO_PLUS_API_KEY를 설정해 주세요.", file=sys.stderr)
        return 1

    # 모델을 지정하지 않으면 Pareto Plus 라우터가 선택하는 auto를 사용합니다.
    model = os.getenv("PARETO_PLUS_MODEL", "auto").strip() or "auto"
    # 연결 제한 시간과 SDK의 자동 재시도 횟수를 설정합니다.
    client = OpenAI(
        api_key=api_key,
        base_url=BASE_URL,
        timeout=60.0,
        max_retries=2,
    )
    # 서버는 대화 상태를 저장하지 않으므로 매 요청에 전체 기록을 보냅니다.
    messages: list[ChatCompletionMessageParam] = []

    print(f"Pareto Plus 터미널 채팅 (모델: {model})")
    print("메시지를 입력하세요. 종료하려면 /exit 또는 /quit을 입력하세요.\n")

    try:
        while True:
            try:
                user_text = input("나> ").strip()
            except EOFError:
                # 입력 스트림이 끝나도 정상적으로 종료합니다.
                print()
                break

            # 빈 입력은 무시하고, 슬래시 명령으로 대화를 제어합니다.
            if not user_text:
                continue
            if user_text.lower() in {"/exit", "/quit"}:
                break
            if user_text == "/clear":
                messages.clear()
                print("대화 기록을 지웠습니다.\n")
                continue

            # 새 질문을 기록에 추가한 뒤 전체 대화 내용을 API에 전송합니다.
            messages.append({"role": "user", "content": user_text})
            try:
                response = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=2048,
                )
                # 첫 번째 응답의 본문을 대화 기록에 보관하고 화면에 출력합니다.
                answer = response.choices[0].message.content or "(응답 내용이 없습니다)"
                messages.append({"role": "assistant", "content": answer})
                print(f"\nPareto Plus> {answer}\n")
            # 요청이 실패하면 방금 추가한 질문을 기록에서 제거합니다.
            except AuthenticationError:
                messages.pop()
                print("인증 실패: API 키가 올바른지 .env 파일을 확인하세요.\n", file=sys.stderr)
            except RateLimitError as exc:
                messages.pop()
                print(f"요청 한도에 도달했습니다: {exc}\n", file=sys.stderr)
            except APIError as exc:
                messages.pop()
                print(f"API 오류: {exc}\n", file=sys.stderr)
            except Exception as exc:
                messages.pop()
                print(f"요청 중 오류가 발생했습니다: {exc}\n", file=sys.stderr)
    except KeyboardInterrupt:
        # Ctrl+C를 누르면 종료 안내 후 정리 단계로 이동합니다.
        print("\n채팅을 종료합니다.")
    finally:
        # 정상 종료와 예외 종료 모두에서 HTTP 연결을 닫습니다.
        client.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
