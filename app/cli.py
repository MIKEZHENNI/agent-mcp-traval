"""Standalone command-line clients using the same real Agent/MCP runtime."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys


def _parser(interactive: bool) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="行旅 · MCP 智能出行助手")
    parser.add_argument("--session-id", "--thread-id", dest="session_id", help="继续已有会话的 UUID")
    if not interactive:
        parser.add_argument("--review-id", help="修改或确认指定版本的待审大纲")
        parser.add_argument("message", nargs="?", default="你好，请简要介绍你能帮我做哪些出行安排。", help="本次出行问题")
        parser.add_argument("--json", action="store_true", help="输出包含工具调用与来源的 JSON")
    return parser


def _session(runtime, session_id: str | None) -> str:
    if session_id:
        return runtime.store.get_session(session_id)["id"]
    return runtime.store.create_session()["id"]


async def _single(args) -> None:
    from app.api import Runtime
    from app.config import Settings

    runtime = Runtime(Settings.from_env())
    try:
        await runtime.initialize()
        session_id = _session(runtime, args.session_id)
        result = await runtime.agent.chat(session_id, args.message.strip(), review_id=args.review_id)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(result["content"])
            print(f"\n会话：{session_id}")
    finally:
        await runtime.close()


def _show_review(runtime, session_id):
    session = runtime.store.get_session(session_id)
    if session["review_id"] and session["messages"]:
        print("\n" + session["messages"][-1]["data"]["content"])
    return session["review_id"]


async def _interactive(args) -> None:
    from app.api import Runtime
    from app.config import Settings
    from app.errors import public_error

    runtime = Runtime(Settings.from_env())
    try:
        await runtime.initialize()
        session_id = _session(runtime, args.session_id)
        print("行旅已就绪。输入问题；/new 新旅程，/sessions 会话列表，/use UUID 切换，/quit 退出。")
        print(f"当前会话：{session_id}")
        review_id = _show_review(runtime, session_id)
        while True:
            try:
                message = (await asyncio.to_thread(input, "\n你：")).strip()
            except EOFError:
                break
            if not message:
                continue
            if len(message) > 12000:
                print("问题不能超过 12000 个字符。", file=sys.stderr)
                continue
            if message.lower() in {"quit", "exit", "/quit", "/exit"}:
                break
            try:
                if message == "/new":
                    session_id = _session(runtime, None)
                    review_id = None
                    print(f"已开启旅程：{session_id}")
                elif message == "/sessions":
                    for session in runtime.store.list_sessions():
                        print(f"{'*' if session['id'] == session_id else ' '} {session['id']}  {session['title']}")
                elif message.startswith("/use "):
                    session_id = _session(runtime, message[5:].strip())
                    print(f"已切换旅程：{session_id}")
                    review_id = _show_review(runtime, session_id)
                elif message == "/help":
                    print("/new 新旅程；/sessions 列出会话；/use UUID 继续会话；/quit 退出。")
                else:
                    result = await runtime.agent.chat(session_id, message, review_id=review_id)
                    review_id = result["review_id"]
                    print(f"\n行旅：{result['content']}")
            except Exception as exc:
                print(f"未完成：{public_error(exc)['message']}", file=sys.stderr)
    finally:
        await runtime.close()


def _run(interactive: bool) -> int:
    args = _parser(interactive).parse_args()
    if not interactive and args.review_id and not args.session_id:
        _parser(False).error("--review-id 需要 --session-id")
    if not interactive and (not args.message.strip() or len(args.message.strip()) > 12000):
        _parser(interactive).error("问题须为 1 至 12000 个字符。")
    try:
        asyncio.run(_interactive(args) if interactive else _single(args))
        return 0
    except KeyboardInterrupt:
        print("\n已退出行旅。")
        return 0
    except Exception as exc:
        from app.errors import public_error
        print(f"未完成：{public_error(exc)['message']}", file=sys.stderr)
        return 1


def interactive_main() -> int:
    return _run(True)


def single_main() -> int:
    return _run(False)
