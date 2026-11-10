"""인터뷰 현황 대시보드. helper.py가 남긴 상태와 기록을 브라우저로 본다.

    python3 interview/dashboard.py            # http://127.0.0.1:8765
    python3 interview/dashboard.py --port 9000

보기 전용이다. 할 수 있는 조작은 '전송 일시 정지' 하나뿐이다 (interview/live/paused 파일).
이 컴퓨터(127.0.0.1)에서만 열린다. 표준 라이브러리만 쓴다.
"""

import argparse
import json
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LIVE = Path(__file__).resolve().parent / "live"
STATE = LIVE / "state.json"
LOG = LIVE / "log.jsonl"
PAUSED = LIVE / "paused"
PAGE = Path(__file__).resolve().parent / "dashboard.html"
MAX_EVENTS = 3000


def snapshot():
    try:
        state = json.loads(STATE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        state = {"rooms": {}}
    rooms = {name: {k: v for k, v in info.items() if k != "anchor"} for name, info in state["rooms"].items()}
    events = deque(maxlen=MAX_EVENTS)
    if LOG.exists():
        with open(LOG) as stream:
            for line in stream:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return {"paused": PAUSED.exists(), "rooms": rooms, "events": list(events)}


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, kind="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self.send(200, snapshot())
        else:
            self.send(404, {"error": "not found"})

    def do_POST(self):
        # 다른 사이트가 몰래 보내는 요청을 막는다: 사용자 지정 헤더는 브라우저가 사전 확인을 요구하고, 이 서버는 응하지 않는다.
        if self.path != "/api/pause" or self.headers.get("X-Dashboard") != "1":
            self.send(403, {"error": "forbidden"})
            return
        length = min(int(self.headers.get("Content-Length") or 0), 1000)
        try:
            wanted = bool(json.loads(self.rfile.read(length) or b"{}").get("paused"))
        except json.JSONDecodeError:
            self.send(400, {"error": "bad json"})
            return
        LIVE.mkdir(parents=True, exist_ok=True)
        if wanted:
            PAUSED.touch()
        else:
            PAUSED.unlink(missing_ok=True)
        with open(LOG, "a") as stream:
            from datetime import datetime
            event = {"t": datetime.now().isoformat(timespec="seconds"), "room": "",
                     "type": "pause" if wanted else "resume", "text": "대시보드에서"}
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.send(200, {"paused": PAUSED.exists()})

    def log_message(self, *args):
        pass  # 요청마다 찍지 않는다 (2초마다 갱신한다)


def main():
    parser = argparse.ArgumentParser(description="인터뷰 현황 대시보드")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"인터뷰 대시보드: http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
