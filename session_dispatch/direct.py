"""直接派出 — 把派工單交給背景 session，等它做完，再收回來。

English summary: launches one background Claude Code session per brief, tracks them in a
small state file next to the briefs, and tells the caller when something needs attention.

agent 負責判斷（切幾份、派工單寫什麼、結果對不對）；本模組負責每次都要做對的機械步驟：
漏段的派工單不派、上一輪的結果檔不留、名稱不撞、檔案寫在派出方找得到的地方、worker 停下來
等權限時要講出來。

狀態檔 ``.dispatch.json`` 放在派工單旁邊，只由派出方寫。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Optional

from session_dispatch.live_sessions import (
    _resolve_claude_bin,
    enumerate_background_sessions,
)
from session_dispatch.mission_plan import NodeProgress, lint_brief, main_checkout_root
from session_dispatch.result_file import read_result_status

STATE_NAME = ".dispatch.json"
SETTINGS_NAME = ".dispatch-settings.json"
BRIEF_SUFFIX = ".brief.md"

#: 剛派出時名冊可能還沒更新，這段時間內不把「查不到」當成出事。
_GRACE_SECONDS = 20
_LAUNCH_TIMEOUT_SECONDS = 90
_ID_RE = re.compile(r"backgrounded\s+\S+\s+([0-9a-f]{6,})")


class DispatchError(Exception):
    """派不出去；訊息即給人看的原因與下一步。"""


@dataclass(frozen=True)
class Dispatched:
    """一個已派出的任務。路徑皆為絕對路徑。"""

    task: str
    name: str
    id: str
    session_id: str
    brief: str
    result: str
    cwd: str
    model: str = ""
    permission_mode: str = ""
    worktree: bool = False
    sent_at: float = 0.0


# --------------------------------------------------------------------------- 狀態檔


def load_state(folder: Path) -> list[Dispatched]:
    path = folder / STATE_NAME
    if not path.exists():
        return []
    try:
        return [Dispatched(**item) for item in json.loads(path.read_text(encoding="utf-8"))]
    except (ValueError, TypeError) as exc:
        raise DispatchError(f"狀態檔讀不懂：{path}（{exc}）") from exc


def save_state(folder: Path, items: list[Dispatched]) -> None:
    path = folder / STATE_NAME
    tmp = folder / (STATE_NAME + ".tmp")
    tmp.write_text(
        json.dumps([asdict(i) for i in items], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


# --------------------------------------------------------------------------- 派出


def _claude(args: list[str], cwd: str) -> tuple[int, str]:
    binary = _resolve_claude_bin()
    if binary is None:
        raise DispatchError("找不到 claude 指令")
    # 輸出寫到檔案而不是管線：第一次派出時 claude 會啟動常駐的背景服務，它若繼承了管線，
    # 這裡就會一直等到服務結束。
    with tempfile.TemporaryFile() as out:
        try:
            got = subprocess.run(
                [binary, *args],
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=_LAUNCH_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DispatchError(f"claude 執行失敗：{exc}") from exc
        out.seek(0)
        return got.returncode, out.read().decode("utf-8", errors="replace").strip()


def _unfilled(text: str) -> list[str]:
    """派工單裡還沒填的範本空格。只認範本原文裡有的，不把內文的角括號當成沒填。"""
    template = Path(__file__).resolve().parents[1] / "references" / "brief.task.md"
    if not template.exists():
        return []
    blanks = set(re.findall(r"<[^<>\n]+>", template.read_text(encoding="utf-8")))
    return sorted(b for b in blanks if b in text)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()


def _worker_root(name: str, cwd: Path, worktree: bool) -> Path:
    """worker 的工作目錄；派工單裡的相對路徑以它為準。"""
    return main_checkout_root(cwd) / ".claude" / "worktrees" / name if worktree else cwd


def _plan(brief: Path, cwd: Path, worktree: bool, taken: set[str]) -> Dispatched:
    """檢查一份派工單能不能派，並推導名稱與結果檔位置。不啟動任何東西。"""
    brief = brief.expanduser().resolve()
    if not brief.name.endswith(BRIEF_SUFFIX):
        raise DispatchError(f"派工單檔名要以 {BRIEF_SUFFIX} 結尾：{brief.name}")
    task = brief.name[: -len(BRIEF_SUFFIX)]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", task):
        raise DispatchError(f"任務名只能用英數、連字號與底線：{task!r}")
    try:
        text = brief.read_text(encoding="utf-8-sig")
        inside = brief.relative_to(cwd)
    except FileNotFoundError as exc:
        raise DispatchError(f"找不到派工單：{brief}") from exc
    except UnicodeDecodeError as exc:
        raise DispatchError(f"派工單不是 UTF-8：{brief}") from exc
    except ValueError as exc:
        raise DispatchError(f"派工單要放在目前資料夾底下：{brief}") from exc
    findings = lint_brief(text)
    if findings:
        raise DispatchError(f"{task} 的派工單有漏：\n" + "\n".join(f"  - {f}" for f in findings))

    blanks = _unfilled(text)
    if blanks:
        raise DispatchError(f"{task} 的派工單還有範本空格沒填：{'、'.join(blanks[:5])}")

    base = _slug(f"{cwd.name}-{task}") or task
    name, n = base, 2
    while name.casefold() in taken:
        name, n = f"{base}-{n}", n + 1
    taken.add(name.casefold())

    result = _worker_root(name, cwd, worktree) / inside.parent / f"{task}.result.md"
    if result.exists():
        raise DispatchError(
            f"{task} 的結果檔已經存在：{result}\n"
            "  那是上一輪的結果，會讓新任務一派出就被當成完成。先把它改名。"
        )
    if result.name not in text:
        raise DispatchError(f"{task} 的派工單沒有寫到結果檔 {result.name}，worker 不會知道要寫它")
    return Dispatched(
        task=task, name=name, id="", session_id="", brief=str(brief),
        result=str(result), cwd=str(cwd), worktree=worktree,
    )


def _check_worktree_base(cwd: Path) -> None:
    got = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=str(cwd),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if got.returncode != 0:
        raise DispatchError("--worktree 只能在 git repo 裡用")
    if Path(got.stdout.strip()).resolve() != cwd:
        raise DispatchError(f"--worktree 要從 repo 根目錄派出：{got.stdout.strip()}")


def _session_args(item: Dispatched, folder: Path) -> list[str]:
    args: list[str] = []
    if item.worktree:
        # 派工單留在派出方的工作目錄，worker 要有讀取權。
        args += ["--add-dir", str(folder)]
    else:
        # 背景 session 在 git repo 裡預設會先搬進自己的 worktree 才寫檔，產出因此落在派出方
        # 看不到的地方。只對這個 session 關掉，不改使用者的設定。
        settings = folder / SETTINGS_NAME
        settings.write_text('{"worktree": {"bgIsolation": "none"}}\n', encoding="utf-8")
        args += ["--settings", str(settings)]
    if item.model:
        args += ["--model", item.model]
    if item.permission_mode:
        args += ["--permission-mode", item.permission_mode]
    return args


def _launch(item: Dispatched, args: list[str]) -> Dispatched:
    code, out = _claude(args, item.cwd)
    if "not trusted" in out:
        raise DispatchError(
            f"這個資料夾還沒被信任，背景 session 開不起來：{item.cwd}\n"
            "  請使用者自己在這個資料夾執行一次 claude，接受信任詢問後離開，再重派。"
        )
    match = _ID_RE.search(out)
    if code != 0 or match is None:
        raise DispatchError(f"{item.task} 沒有派出（退出碼 {code}）：{out[-400:]}")
    short = match.group(1)
    entry = (enumerate_background_sessions() or {}).get(short, {})
    return replace(
        item, id=short, session_id=str(entry.get("sessionId") or item.session_id),
        sent_at=time.time(),
    )


def plan_send(briefs: list[Path], cwd: Path, *, worktree: bool = False, model: str = "",
              permission_mode: str = "") -> list[Dispatched]:
    """檢查全部派工單。**有一份不合格就整批不派**，避免派出一半才發現。"""
    cwd = cwd.resolve()
    if worktree:
        _check_worktree_base(cwd)
    folders = {b.expanduser().resolve().parent for b in briefs}
    if len(folders) != 1:
        raise DispatchError("同一批的派工單要放在同一個資料夾")
    open_tasks = {i.task for i in load_state(folders.pop())}
    roster = enumerate_background_sessions() or {}
    taken = {str(e.get("name") or "").casefold() for e in roster.values()}
    items = []
    for brief in briefs:
        item = _plan(brief, cwd, worktree, taken)
        if item.task in open_tasks:
            raise DispatchError(f"{item.task} 已經派出、還沒收尾；先 close 它或換一個任務名")
        open_tasks.add(item.task)
        items.append(replace(item, model=model, permission_mode=permission_mode))
    return items


def send(items: list[Dispatched]) -> list[Dispatched]:
    """逐一啟動。每成功一個就寫進狀態檔，中途失敗時已派出的仍追得到。"""
    done = []
    for item in items:
        folder = Path(item.brief).parent
        args = _session_args(item, folder)
        if item.worktree:
            args += ["--worktree", item.name]
            prompt = (
                f"Read {Path(item.brief).as_posix()} and follow it exactly. Relative paths in it "
                "are relative to your current directory, which is your own git worktree."
            )
        else:
            brief = Path(item.brief).relative_to(item.cwd).as_posix()
            prompt = f"Read {brief} and follow it exactly."
        launched = _launch(item, ["--bg", *args, "--name", item.name, prompt])
        save_state(folder, [*load_state(folder), launched])
        done.append(launched)
    return done


# --------------------------------------------------------------------------- 追蹤


def evaluate(item: Dispatched, roster: Optional[dict]) -> NodeProgress:
    """一個任務現在怎麼了。結果檔優先；還沒有結果檔時才看 session 狀態。"""
    result = read_result_status(item.result)
    if result.state != "pending":
        detail = result.detail
        if result.state == "blocked":
            detail = f"{detail}（看 {item.result}）"
        return NodeProgress(item.task, result.state, detail)
    if roster is None:
        return NodeProgress(item.task, "pending", "查不到 session 狀態，只能等結果檔")

    entry = roster.get(item.id)
    state = str((entry or {}).get("state") or "")
    if state == "blocked":
        what = {"permission prompt": "等權限核准", "input needed": "在問問題"}.get(
            str(entry.get("waitingFor") or ""), str(entry.get("waitingFor") or "在等你")
        )
        return NodeProgress(item.task, "blocked", f"{what}：執行 claude attach {item.id}")
    if time.time() - item.sent_at < _GRACE_SECONDS or state == "working":
        return NodeProgress(item.task, "pending", "")
    # session 已經停手卻沒有結果檔。再讀一次，避開「剛好在兩次讀取之間寫完」。
    result = read_result_status(item.result)
    if result.state != "pending":
        return NodeProgress(item.task, result.state, result.detail)
    why = {"done": "session 結束了", "failed": "session 出錯", "stopped": "session 被停掉"}.get(
        state, "名冊上找不到這個 session"
    )
    return NodeProgress(
        item.task, "unavailable", f"{why}，但沒有結果檔 {item.result}；看 claude logs {item.id}"
    )


def evaluate_items(items: list[Dispatched]) -> list[NodeProgress]:
    roster = enumerate_background_sessions()
    return [evaluate(i, roster) for i in items]


def select(folder: Path, tasks: list[str]) -> list[Dispatched]:
    items = load_state(folder)
    if not items:
        raise DispatchError(f"{folder} 沒有派出中的任務")
    if not tasks:
        return items
    unknown = set(tasks) - {i.task for i in items}
    if unknown:
        raise DispatchError(f"沒有派出過：{', '.join(sorted(unknown))}")
    return [i for i in items if i.task in tasks]


# --------------------------------------------------------------------------- 續做與收尾


def resume(folder: Path, task: str) -> tuple[Dispatched, Optional[Path]]:
    """停下的任務做完決定後，讓同一個 session 帶著原本的對話接著做。

    決定要先寫進派工單。舊結果檔改名留存，否則會立刻又被判成停下。
    """
    item = select(folder, [task])[0]
    if not item.session_id:
        raise DispatchError(f"沒有記到 {task} 的 session id，請用 claude attach {item.id} 直接回答")
    result, archived = Path(item.result), None
    if result.exists():
        n = 1
        while (archived := result.with_name(f"{task}.result.{n}.md")).exists():
            n += 1
        result.rename(archived)
    _claude(["stop", item.id], item.cwd)
    where = str(_worker_root(item.name, Path(item.cwd), item.worktree))
    prompt = (
        f"The brief {Path(item.brief).as_posix()} has been updated with a decision. Read it again, "
        "continue the task, and write a new result file when you finish."
    )
    # 不帶其他旗標：Claude Code 會接回同一個 session 並沿用它原本的設定；帶了旗標反而會另開
    # 一份複本，把舊的那個留在清單上。
    launched = _launch(replace(item, cwd=where), ["--resume", item.session_id, "--bg", prompt])
    launched = replace(launched, cwd=item.cwd)
    save_state(folder, [launched if i.task == task else i for i in load_state(folder)])
    return launched, archived


def _bring_result_back(item: Dispatched) -> Dispatched:
    """把 worktree 裡的結果檔搬回派工單旁邊。

    留在裡面的話，那個 worktree 永遠有未提交的檔案，收不掉；直接刪又會丟掉回報。
    """
    source = Path(item.result)
    folder = Path(item.brief).parent
    if not item.worktree or not source.exists() or source.parent == folder:
        return item
    target = folder / source.name
    if target.exists():
        raise DispatchError(f"要搬回結果檔，但 {target} 已經存在；先把它改名")
    shutil.move(str(source), str(target))
    moved = replace(item, result=str(target))
    save_state(folder, [moved if i.task == item.task else i for i in load_state(folder)])
    return moved


def close(folder: Path, items: list[Dispatched], force: bool = False) -> tuple[bool, list[str]]:
    """停掉 session 並從清單移除，回 (是否全部收掉, 給人看的訊息)。

    沒做完的要 ``force``。不刪任何產出；worktree 裡還有沒提交或沒推送的東西時，Claude Code 會
    拒絕移除，這裡照實轉述，不替使用者決定要不要丟掉。
    """
    unfinished = [i.task for i in items if not read_result_status(i.result).is_done]
    if unfinished and not force:
        raise DispatchError(f"還沒完成：{', '.join(unfinished)}；確定要放棄就加 --force")
    clean, lines = True, []
    for item in items:
        item = _bring_result_back(item)
        _claude(["stop", item.id], item.cwd)
        code, out = _claude(["rm", item.id], item.cwd)
        if code != 0:
            clean = False
            lines.append(f"{item.task} 還沒收掉：\n{out}")
            continue
        lines.append(f"{item.task} 已收尾")
        save_state(folder, [i for i in load_state(folder) if i.task != item.task])
    if not load_state(folder):
        for name in (STATE_NAME, SETTINGS_NAME):
            (folder / name).unlink(missing_ok=True)
    return clean, lines
