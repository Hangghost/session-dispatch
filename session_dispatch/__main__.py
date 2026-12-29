"""命令列入口：``python -m session_dispatch {check,progress,lint}``。

退出碼是給呼叫方判斷下一步用的，三種結果各一個，SHALL NOT 合併：

==  ==========================================================
0   全部完成（``lint`` 則是沒有 findings）
3   還在進行，繼續等
4   需要處理：有人停下來等決定、訊號壞了、或有節點可以派出
==  ==========================================================

2 是用法錯誤（argparse 的慣例），1 是未預期的例外。**只有 3 代表繼續等。**
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from session_dispatch.mission_plan import (
    MissionProgress,
    lint_brief,
    mission_path,
    mission_progress,
    read_mission,
    summarize_states,
)
from session_dispatch.result_file import read_result_status

EXIT_CODES = {"done": 0, "pending": 3, "attention": 4}

_LABELS = {
    "done": "完成",
    "pending": "進行中",
    "blocked": "停下，等決定",
    "unavailable": "無法判定",
    "abandoned": "已放棄",
    "ready": "可以派出",
    "waiting": "等前置節點",
}


def _emit(state: str, rows: list[tuple[str, str, str]], as_json: bool) -> None:
    if as_json:
        payload = {
            "state": state,
            "items": [{"id": i, "state": s, "detail": d} for i, s, d in rows],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    for ident, item_state, detail in rows:
        tail = f"  {detail}" if detail else ""
        print(f"[{item_state}] {ident}（{_LABELS[item_state]}）{tail}")
    print(f"state: {state}")


def _watch(
    evaluate: Callable[[], tuple[str, list[tuple[str, str, str]]]],
    wait: bool,
    interval: float,
    as_json: bool,
) -> int:
    """求值一次；``wait`` 時持續到不再是 pending 為止。

    刻意不設逾時：逾時之後只能放棄或問人，兩者都是把等待的成本丟回給使用者。
    """
    state, rows = evaluate()
    while wait and state == "pending":
        time.sleep(interval)
        state, rows = evaluate()
    _emit(state, rows, as_json)
    return EXIT_CODES[state]


def _check(args: argparse.Namespace) -> int:
    def evaluate() -> tuple[str, list[tuple[str, str, str]]]:
        rows = []
        for path in args.files:
            result = read_result_status(path)
            rows.append((path, result.state, result.detail))
        return summarize_states([s for _, s, _ in rows]), rows

    return _watch(evaluate, args.wait, args.interval, args.json)


def _progress(args: argparse.Namespace) -> int:
    def evaluate() -> tuple[str, list[tuple[str, str, str]]]:
        mission = read_mission(args.mission_id)
        if mission is None:
            where = mission_path(args.mission_id)
            return "attention", [
                (args.mission_id, "unavailable", f"讀不到 plan（不存在或格式錯誤）：{where}")
            ]
        progress: MissionProgress = mission_progress(mission)
        return progress.state, [(n.node_id, n.state, n.detail) for n in progress.nodes]

    return _watch(evaluate, args.wait, args.interval, args.json)


def _lint(args: argparse.Namespace) -> int:
    try:
        text = Path(args.brief).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"派工單讀不進來（需為 UTF-8）：{exc}", file=sys.stderr)
        return EXIT_CODES["attention"]
    findings = lint_brief(text)
    for finding in findings:
        print(f"- {finding}")
    if not findings:
        print("沒有結構性遺漏。這不代表內容正確，送出前仍要自己讀一次。")
    return EXIT_CODES["attention"] if findings else 0


def _positive(raw: str) -> float:
    value = float(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError("需大於 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m session_dispatch",
        description="退出碼：0 完成、3 還在進行、4 需要處理。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    watch = argparse.ArgumentParser(add_help=False)
    watch.add_argument("--wait", action="store_true", help="等到不再是進行中才結束")
    watch.add_argument("--interval", type=_positive, default=30, help="輪詢間隔秒數")
    watch.add_argument("--json", action="store_true", help="輸出 JSON")

    check = sub.add_parser("check", parents=[watch], help="檢查一或多份結果檔")
    check.add_argument("files", nargs="+")
    check.set_defaults(run=_check)

    progress = sub.add_parser("progress", parents=[watch], help="彙總一份 mission plan")
    progress.add_argument("mission_id")
    progress.set_defaults(run=_progress)

    lint = sub.add_parser("lint", help="檢查派工單有沒有漏段")
    lint.add_argument("brief")
    lint.set_defaults(run=_lint)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    # 主控台編碼不一定印得出中文（Windows 的 cp1252 等）。印不出的字以跳脫序列代替，
    # 不讓編碼錯誤變成退出碼 1。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
    args = build_parser().parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
