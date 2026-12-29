"""結果檔 — worker 做完後留下的一個檔案，第一行說明它是「做完」還是「停下」。

English summary: a worker writes one result file whose first line is
``status: done`` or ``status: blocked``. This module reads that line without going
through a shell, so the same completion check works on Windows, macOS and Linux.

## 為什麼第一行要寫狀態

「檔案存在」分不出兩件事：做完了，以及遇到問題停下來等決定。兩者都會留下一份回報。
只看檔案存不存在，停下來的 worker 會被當成做完，下游就拿著半成品開工。

## 為什麼不經 shell

``test -f``、``grep -q`` 在 Windows 的 ``cmd.exe`` 多半不存在，而 ``cmd.exe`` 對「找不到
指令」回的退出碼是 1，跟「檢查為否」同形。一條永遠不會成立的訊號因此看起來像還在做。
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Union

#: 第一行可用的狀態值。刻意只有兩個：做完了，或停下來等決定。
RESULT_STATUSES = ("done", "blocked")

_STATUS_LINE = re.compile(r"^status\s*[:：]\s*(\S+)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class ResultStatus:
    """讀一份結果檔的結論。

    `state` 四態各有不同的下一步，SHALL NOT 互相合併：

    - ``done``：第一行是 ``status: done``。
    - ``blocked``：第一行是 ``status: blocked``，worker 停下來等決定。
    - ``pending``：檔案還不存在，或還是空的（可能正在寫）。
    - ``unavailable``：檔案有內容，但第一行不是認得的狀態行，或讀不進來。這時工作可能做完
      也可能沒有，要由人打開來看，不能猜。
    """

    state: str
    detail: str = ""

    @property
    def is_done(self) -> bool:
        return self.state == "done"


def _decode(raw: bytes) -> str:
    """依 BOM 選編碼。Windows PowerShell 5.1 的 ``>`` 預設寫出 UTF-16。

    無法解碼的位元組以替代字元帶過：狀態行是純 ASCII，內文編碼不該影響狀態判定。
    """
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def parse_result_status(text: str) -> ResultStatus:
    """解析結果檔文字。**只認第一行**，純函式。

    不往下找，是因為內文可能引述另一份結果檔的 ``status:``；往下找會把引述當成結論。
    """
    if not text.strip():
        return ResultStatus("pending", "結果檔是空的，可能還在寫")
    lines = text.splitlines()
    match = _STATUS_LINE.match(lines[0].strip())
    if match is None:
        return ResultStatus(
            "unavailable",
            "結果檔第一行不是狀態行（應為 `status: done` 或 `status: blocked`）："
            f"{lines[0].strip()[:60]!r}",
        )
    value = match.group(1).lower()
    if value not in RESULT_STATUSES:
        return ResultStatus(
            "unavailable", f"不認得的狀態 {value!r}（合法值：{', '.join(RESULT_STATUSES)}）"
        )
    # 摘要跳過標題行：worker 常先寫一行「## 阻擋原因」，顯示它等於沒顯示。
    body = [ln.strip() for ln in lines[1:] if ln.strip()]
    summary = next((ln for ln in body if not ln.startswith("#")), "")
    return ResultStatus(value, summary)


def read_result_status(path: Union[str, Path]) -> ResultStatus:
    """讀取並判定一份結果檔。never raise。"""
    target = Path(path).expanduser()
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return ResultStatus("pending", "結果檔還不存在")
    except OSError as exc:
        return ResultStatus("unavailable", f"結果檔讀不進來：{exc}")
    return parse_result_status(_decode(raw))
