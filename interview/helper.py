"""카톡 인터뷰 도우미. 인물 챗봇 방을 읽고, 보내고, 답을 기다리고, 질문 수를 센다.

질문을 쓰고 사실을 정리하는 판단은 이 도구가 하지 않는다 (Claude Code 메인 세션이 한다).
카카오톡 Mac 앱을 손쉬운 사용(AX)으로 조작한다 (vendor/kakaotalk-ax). DB는 읽지 않는다.

    .venv-kax/bin/python interview/helper.py chats [검색어]     # 대화방 이름 목록
    .venv-kax/bin/python interview/helper.py add 구방만 ...      # 인터뷰 방 등록 (기존 대화는 기록하지 않음)
    .venv-kax/bin/python interview/helper.py status             # 방별 상태
    .venv-kax/bin/python interview/helper.py read 구방만         # 새 메시지 읽기 (--all: 등록된 모든 방)
    .venv-kax/bin/python interview/helper.py ask 구방만 "질문"   # 1~2초 쉬고 전송, 화면에서 전송 확인
    .venv-kax/bin/python interview/helper.py wait [방...]        # 답 대기 중인 방에 답이 올 때까지 대기
    .venv-kax/bin/python interview/helper.py resolve 구방만 sent|notsent   # 전송 결과 불명 해소
    .venv-kax/bin/python interview/helper.py pause|resume       # 전송 일시 정지 (대시보드에서도 가능)

데이터: interview/live/state.json (방 상태), interview/live/log.jsonl (보내고 받은 모든 메시지와 사건).
"""

import argparse
import fcntl
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

LIVE = Path(__file__).resolve().parent / "live"
STATE = LIVE / "state.json"
LOG = LIVE / "log.jsonl"
PAUSED = LIVE / "paused"
LOCK = LIVE / ".lock"

MAX_CHARS = 200            # 대회 규칙: 메시지당 200자
SEND_DELAY = (1.0, 2.0)    # 전송 전 무작위 대기 (초)
VERIFY_SECONDS = 6         # 보낸 문구가 화면에 나타나기를 기다리는 시간
ANCHOR_SIZE = 8            # 마지막으로 읽은 위치를 기억하는 메시지 수
TAIL_ROWS = 24             # 평소 읽는 최근 행 수 (24행 약 0.9초, 60행 약 4초)
WIDE_ROWS = 150            # 마지막 읽은 위치가 24행 밖이면 이만큼 다시 읽는다
READ_RETRIES = 4           # 일시적인 AX 읽기 실패 때 다시 읽는 횟수
TRANSIENT_READ = ("accessibility_read_failed", "accessibility_batch_read_failed", "transcript_changed_during_read")
QUOTA = re.compile(r"질문수\s*(\d+)\s*/\s*(\d+)")
RATE = re.compile(r"지식발굴율\s*(\d+)\s*%")

_ax = None


def ax():
    global _ax
    if _ax is None:
        from kakaotalk_automation import NativeAX
        _ax = NativeAX()
    return _ax


# ---------- 상태와 기록 ----------

def now():
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def locked():
    """상태 파일을 한 번에 한 프로세스만 고치게 한다."""
    LIVE.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = json.loads(STATE.read_text()) if STATE.exists() else {"rooms": {}}
        try:
            yield state
        finally:
            # 중간에 멈춰도 저장한다: 기록한 메시지 위치와 '전송 중' 표시를 잃으면 중복 기록·재전송 위험이 생긴다.
            tmp = STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
            os.replace(tmp, STATE)
            fcntl.flock(handle, fcntl.LOCK_UN)


def log(room, kind, text="", **extra):
    LIVE.mkdir(parents=True, exist_ok=True)
    event = {"t": now(), "room": room, "type": kind, "text": text, **extra}
    with open(LOG, "a") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def paused():
    return PAUSED.exists()


def norm(text):
    return " ".join((text or "").split())


# ---------- 카톡 읽기 ----------

def messages(room, tail=None):
    """방의 메시지를 위에서부터 순서대로. side: left=상대(봇), right=나."""
    from kakaotalk_automation import ax_row
    opened = ax().open_room(room)
    if opened.get("status") != "ok":
        raise RuntimeError(f"방 열기 실패: {opened.get('reason') or opened.get('status')}")
    # 최근 TAIL_ROWS행만 읽는다 (vendor 수정: tailRows). 전체를 읽으면 방이 커질수록 느려진다.
    request = {"action": "read", "windowTitles": [room], "tailRows": tail or TAIL_ROWS}
    # 전송 직후에는 입력창 AXDescription 읽기 실패(-25200)나 transcript_changed_during_read가
    # 잠깐 난다 (2026-11-15 확인). 몇 번 쉬었다 다시 읽는다.
    for attempt in range(READ_RETRIES):
        done = subprocess.run([str(ax().build("read"))], input=json.dumps(request, ensure_ascii=False),
                              capture_output=True, text=True, timeout=12)
        data = json.loads(done.stdout or "{}")
        reason = str(data.get("reason") or data.get("status"))
        if data.get("status") == "ok" or not reason.startswith(TRANSIENT_READ):
            break
        time.sleep(0.8)
    if data.get("status") != "ok":
        raise RuntimeError(f"읽기 실패: {reason}")
    result = []
    for item in (ax_row(row) for row in data["rows"]):
        if item["kind"] == "unclassified":
            continue
        parts = item["axParts"]
        sides = [p.get("AXSide") for p in parts if p.get("AXSide")]
        if sides:
            side = sides[0]
        elif any(p["role"] == "AXButton" and p.get("AXDescription") == "프로필" for p in parts):
            side = "left"
        else:
            side = "?"
        text = item["text"] if item["kind"] == "text" else "[첨부] " + " ".join(
            a.get("description") or a.get("title") or "이미지" for a in item["attachments"])
        result.append({"side": side, "text": text, "time": item["timeText"],
                       "sig": side + "|" + norm(text)})
    return result


def after_anchor(msgs, anchor):
    """기억해 둔 마지막 메시지들 뒤에 온 것만. 위치를 못 찾으면 None."""
    sigs = [m["sig"] for m in msgs]
    for k in range(len(anchor), min(3, len(anchor)) - 1, -1):  # 1~2개만 맞는 건 우연일 수 있다
        tail = anchor[-k:]
        for i in range(len(sigs) - k, -1, -1):
            if sigs[i:i + k] == tail:
                return msgs[i + k:]
    return None


def catch_up(state, room):
    """새 메시지를 기록하고 방 상태를 갱신한다. 새 메시지 목록을 돌려준다."""
    info = state["rooms"][room]
    msgs = messages(room)
    new = after_anchor(msgs, info["anchor"]) if info["anchor"] else msgs
    if new is None:
        msgs = messages(room, WIDE_ROWS)
        new = after_anchor(msgs, info["anchor"])
    if new is None:
        log(room, "warn", "마지막 읽은 위치를 찾지 못해 현재 화면을 기준으로 다시 잡음")
        new = []
    for m in new:
        who = {"left": "bot", "right": "me"}.get(m["side"], "other")
        log(room, who, m["text"], time=m["time"])
        pending = info.get("pending")
        if who == "me" and pending and not pending.get("confirmed") and norm(m["text"]) == norm(pending["text"]):
            pending["confirmed"] = True
            info["status"] = "waiting"
            info["sent"] += 1
            log(room, "sent", pending["text"], op=pending["op"])
        if who == "bot":
            quota, rate = QUOTA.search(m["text"]), RATE.search(m["text"])
            if quota:
                info["quota"] = {"used": int(quota[1]), "limit": int(quota[2])}
            if rate:
                info["rate"] = int(rate[1])
            info["lastReplyAt"] = now()
            if info["status"] == "waiting":
                info["status"] = "idle"
                info["pending"] = None
    if msgs:
        info["anchor"] = [m["sig"] for m in msgs[-ANCHOR_SIZE:]]
    info["readAt"] = now()
    return new


def show(room, new):
    for m in new:
        who = {"left": "봇", "right": "나"}.get(m["side"], "?")
        print(f"[{room} {m['time'] or ''}] {who}: {m['text']}")


def room_line(name, info):
    quota = info.get("quota")
    used = f"{quota['used']}/{quota['limit']}" if quota else "-"
    rate = f"{info['rate']}%" if info.get("rate") is not None else "-"
    return f"{name}: {info['status']}  보냄 {info['sent']}  질문수 {used}  발굴율 {rate}"


# ---------- 명령 ----------

def cmd_chats(args):
    data = ax().rooms(args.query or "")
    if data.get("status") != "ok":
        sys.exit(f"목록 읽기 실패: {data.get('reason') or data.get('status')}")
    for item in data["items"]:
        print(item["name"] + ("  (나와의 채팅)" if item.get("isSelf") else ""))


def cmd_add(args):
    with locked() as state:
        for room in args.rooms:
            if room in state["rooms"]:
                print(f"{room}: 이미 등록됨")
                continue
            msgs = messages(room)
            state["rooms"][room] = {"status": "idle", "sent": 0, "quota": None, "rate": None,
                                    "anchor": [m["sig"] for m in msgs[-ANCHOR_SIZE:]],
                                    "pending": None, "addedAt": now(), "readAt": now(), "lastReplyAt": None}
            log(room, "added", f"기존 메시지 {len(msgs)}개는 기록하지 않음")
            print(f"{room}: 등록 (기존 메시지 {len(msgs)}개)")


def cmd_remove(args):
    with locked() as state:
        for room in args.rooms:
            if state["rooms"].pop(room, None) is not None:
                log(room, "removed")
                print(f"{room}: 등록 해제")


def cmd_status(args):
    state = json.loads(STATE.read_text()) if STATE.exists() else {"rooms": {}}
    print("전송 일시 정지 중" if paused() else "전송 가능")
    for name, info in state["rooms"].items():
        print(room_line(name, info))


def cmd_read(args):
    with locked() as state:
        rooms = list(state["rooms"]) if args.all else [args.room]
        for room in rooms:
            if room not in state["rooms"]:
                sys.exit(f"{room}: 등록되지 않은 방. 먼저 add")
            new = catch_up(state, room)
            show(room, new)
            print(room_line(room, state["rooms"][room]) + ("" if new else "  (새 메시지 없음)"))


def cmd_ask(args):
    room, text = args.room, args.text.strip()
    if paused():
        sys.exit("전송 일시 정지 중 (resume 또는 대시보드에서 해제)")
    if not text:
        sys.exit("빈 질문")
    if len(text) > MAX_CHARS:
        sys.exit(f"{len(text)}자: {MAX_CHARS}자를 넘음")
    with locked() as state:
        if room not in state["rooms"]:
            sys.exit(f"{room}: 등록되지 않은 방. 먼저 add")
        info = state["rooms"][room]
        show(room, catch_up(state, room))
        if info["status"] == "waiting":
            sys.exit(f"{room}: 아직 답을 기다리는 중 (기다리는 중 보낸 메시지는 버려진다)")
        if info["status"] in ("unknown", "sending"):
            sys.exit(f"{room}: 이전 전송 결과 불명. 카톡 화면을 확인하고 resolve")
        quota = info.get("quota")
        if quota and quota["used"] >= quota["limit"]:
            sys.exit(f"{room}: 질문 한도 {quota['used']}/{quota['limit']} 도달")
        op = "iv-" + hashlib.sha1(room.encode()).hexdigest()[:8] + f"-{info['sent'] + 1}-{int(time.time())}"
        info["pending"] = {"text": text, "op": op, "at": now(), "confirmed": False}
        info["status"] = "sending"
        time.sleep(random.uniform(*SEND_DELAY))
        # 네이티브 전송을 직접 부른다. 입력창에 쓰던 글·같은 이름 방·팝업이 있으면 누르기 전에 멈춘다.
        # 중복 방지와 전송 확인은 이 파일의 상태(pending, unknown)가 맡는다.
        try:
            result = ax().call("send", [room], text)
        except Exception as error:
            result = {"status": "outcome_unknown", "reason": type(error).__name__}
        if result.get("dispatchAttempted") is False:
            info["status"], info["pending"] = "idle", None
            log(room, "blocked", text, reason=result.get("reason"))
            sys.exit(f"{room}: 전송 안 됨 ({result.get('reason')}). 입력창에 쓰던 글이 있는지 확인")
        deadline = time.time() + VERIFY_SECONDS
        while True:
            show(room, catch_up(state, room))
            if info["pending"] is None or info["pending"].get("confirmed") or time.time() > deadline:
                break
            time.sleep(0.5)
        if info["status"] == "sending":
            info["status"] = "unknown"
            log(room, "unknown", text, op=op, reason=result.get("reason"))
            print(f"{room}: 전송 확인 안 됨. 다시 보내지 말고 카톡 화면 확인 후 resolve")
        else:
            print(room_line(room, info))


def cmd_wait(args):
    deadline = time.time() + args.timeout
    with locked() as state:
        targets = args.rooms or [n for n, i in state["rooms"].items() if i["status"] in ("waiting", "unknown")]
    if not targets:
        print("답을 기다리는 방이 없음")
        return
    tokens, last_full = {}, 0.0
    while True:
        listing = ax().rooms("")
        current = {item["name"]: (item.get("preview"), tuple(item.get("labels") or []))
                   for item in listing.get("items", []) if item["name"] in targets}
        periodic = time.time() - last_full > 10
        changed = [r for r in targets if periodic or current.get(r) != tokens.get(r)]
        tokens.update(current)
        if periodic:
            last_full = time.time()
        answered = []
        if changed:
            with locked() as state:
                for room in changed:
                    if room not in state["rooms"]:
                        continue
                    before = state["rooms"][room]["status"]
                    new = catch_up(state, room)
                    show(room, new)
                    if any(m["side"] == "left" for m in new) and (args.rooms or before in ("waiting", "unknown")):
                        answered.append(room)
                lines = {r: room_line(r, state["rooms"][r]) for r in targets if r in state["rooms"]}
        if answered:
            for room in answered:
                print("답 도착 → " + lines[room])
            return
        if time.time() > deadline:
            print(f"{args.timeout}초 동안 답 없음: " + ", ".join(targets))
            return
        time.sleep(1.0)


def cmd_resolve(args):
    with locked() as state:
        info = state["rooms"][args.room]
        if args.result == "sent":
            info["status"] = "waiting"
            info["sent"] += 1
        else:
            info["status"], info["pending"] = "idle", None
        log(args.room, "resolved", args.result)
        print(room_line(args.room, info))


def cmd_pause(args):
    LIVE.mkdir(parents=True, exist_ok=True)
    if args.command == "pause":
        PAUSED.touch()
    else:
        PAUSED.unlink(missing_ok=True)
    log("", args.command)
    print("전송 일시 정지" if paused() else "전송 재개")


def main():
    parser = argparse.ArgumentParser(description="카톡 인터뷰 도우미")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("chats"); p.add_argument("query", nargs="?"); p.set_defaults(fn=cmd_chats)
    p = sub.add_parser("add"); p.add_argument("rooms", nargs="+"); p.set_defaults(fn=cmd_add)
    p = sub.add_parser("remove"); p.add_argument("rooms", nargs="+"); p.set_defaults(fn=cmd_remove)
    p = sub.add_parser("status"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("read"); p.add_argument("room", nargs="?"); p.add_argument("--all", action="store_true")
    p.set_defaults(fn=cmd_read)
    p = sub.add_parser("ask"); p.add_argument("room"); p.add_argument("text"); p.set_defaults(fn=cmd_ask)
    p = sub.add_parser("wait"); p.add_argument("rooms", nargs="*"); p.add_argument("--timeout", type=int, default=90)
    p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("resolve"); p.add_argument("room"); p.add_argument("result", choices=["sent", "notsent"])
    p.set_defaults(fn=cmd_resolve)
    for name in ("pause", "resume"):
        sub.add_parser(name).set_defaults(fn=cmd_pause)
    args = parser.parse_args()
    if args.command == "read" and not (args.all or args.room):
        parser.error("read: 방 이름 또는 --all")
    args.fn(args)


if __name__ == "__main__":
    main()
