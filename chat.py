"""카카오 없이 에이전트와 대화하는 로컬 CLI.

    .venv/bin/python chat.py              # 대화
    .venv/bin/python chat.py tests.txt    # 파일의 각 줄을 순서대로 보냄 (빈 줄은 /reset)

명령: /reset 대화 초기화, /reload 프롬프트·지식 다시 읽기, /resetdata 액션 API 데이터 초기화, /quit 종료
"""

import logging
import os
import sys
import time
from pathlib import Path


def load_env() -> None:
    path = Path(__file__).parent / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip() and not os.getenv(key.strip()):
                os.environ[key.strip()] = value.strip()


load_env()
logging.basicConfig(level=logging.INFO, format="  [%(name)s] %(message)s")

import agent  # noqa: E402  .env를 읽은 뒤 불러온다
import tools  # noqa: E402

USER = "cli"


def send(text: str) -> None:
    started = time.monotonic()
    answer = agent.reply(USER, text)
    print(f"봇> {answer}")
    print(f"    ({len(answer)}자, {time.monotonic() - started:.1f}초)\n")


def handle(line: str) -> bool:
    if line == "/quit":
        return False
    if line == "/reset" or line == "":
        agent.reset(USER)
        print("--- 대화 초기화 ---\n")
    elif line == "/resetdata":
        print(f"--- 액션 데이터 초기화: {tools.reset_action_data()} ---\n")
    elif line == "/reload":
        agent.reload_system()
        print("--- 프롬프트·지식 다시 읽음 ---\n")
    else:
        send(line)
    return True


def main() -> None:
    print(f"model={os.getenv('MODEL', 'claude-haiku-5-5')}")
    if len(sys.argv) > 1:
        for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("#"):
                continue
            if line and not line.startswith("/"):
                print(f"나> {line}")
            handle(line)
        return
    while True:
        try:
            line = input("나> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not handle(line):
            break


if __name__ == "__main__":
    main()
