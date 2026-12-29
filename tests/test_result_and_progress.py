"""結果檔判定、證據等級、進度彙總與命令列的行為測試。

重點在會**安靜地判錯**的地方：停下被當成做完、上一輪的結果檔、壞掉的訊號看起來像還在做、
以及「等下去也不會有結果」的 mission 仍顯示進行中。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from session_dispatch import mission_plan as mp
from session_dispatch.__main__ import main
from session_dispatch.result_file import parse_result_status, read_result_status

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv(mp.HOME_ENV_VAR, str(tmp_path / "missions"))


def _node(nid: str, result: Path, **kw) -> mp.MissionNode:
    base = dict(
        id=nid,
        session_name=f"m1-{nid}",
        brief_path=f"{nid}.brief.md",
        result_file=str(result),
        base_ref="main",
        status="dispatched",
    )
    base.update(kw)
    return mp.MissionNode(**base)


def _mission(*nodes: mp.MissionNode) -> mp.Mission:
    return mp.Mission(mission_id="m1", created_at="2026-01-01T00:00:00", nodes=nodes)


# --------------------------------------------------------------------------- 結果檔


@pytest.mark.parametrize(
    "text, state",
    [
        ("status: done\n\n產出：a.pptx\n", "done"),
        ("STATUS:DONE", "done"),
        ("status：blocked\n要用哪個版型？\n", "blocked"),
        ("", "pending"),
        ("\n  \n", "pending"),
        ("做完了\n\nstatus: done\n", "unavailable"),
        ("\nstatus: done\n", "unavailable"),
        ("status: finished\n", "unavailable"),
        ("status: done, mostly\n", "unavailable"),
    ],
)
def test_only_the_first_line_decides(text, state):
    assert parse_result_status(text).state == state


def test_blocked_carries_the_question():
    assert parse_result_status("status: blocked\n\n要用哪個版型？\n").detail == "要用哪個版型？"


def test_summary_skips_headings():
    assert parse_result_status("status: blocked\n\n## 原因\n\n缺資料\n").detail == "缺資料"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp950"])
def test_result_file_encoding_does_not_change_the_verdict(tmp_path, encoding):
    """Windows PowerShell 5.1 的 `>` 寫出 UTF-16，記事本可能加 BOM。"""
    path = tmp_path / "r.md"
    path.write_bytes("status: done\r\n完成\r\n".encode(encoding))
    assert read_result_status(path).state == "done"


def test_missing_file_is_pending_but_unreadable_is_not(tmp_path):
    assert read_result_status(tmp_path / "nope.md").state == "pending"
    assert read_result_status(tmp_path).state == "unavailable"


# --------------------------------------------------------------------------- 節點


def test_result_file_replaces_done_signal(tmp_path):
    result = tmp_path / "a.md"
    node = _node("a", result)
    assert mp.evaluate_signal(node).state == "pending"
    result.write_text("status: blocked\n缺資料\n", encoding="utf-8")
    out = mp.evaluate_signal(node)
    assert (out.state, out.detail, out.is_done) == ("blocked", "缺資料", False)


def test_result_file_in_a_vanished_repo_is_unavailable(tmp_path):
    """repo 不見了，結果檔永遠不會出現——不能顯示成還在做。"""
    node = _node("a", tmp_path / "gone" / "a.md", workspace_repo=str(tmp_path / "gone"))
    assert mp.evaluate_signal(node).state == "unavailable"


def test_two_authorities_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="擇一"):
        _node("a", tmp_path / "a.md", done_signal="exit 0")


def test_relative_result_file_is_rejected():
    with pytest.raises(ValueError, match="絕對路徑"):
        _node("a", Path("handoff/a.md"))


def test_result_file_survives_roundtrip(tmp_path):
    mp.write_mission(_mission(_node("a", tmp_path / "a.md")))
    assert mp.read_mission("m1").node("a").result_file == str(tmp_path / "a.md")


def test_stale_result_is_exposed_before_dispatch(tmp_path):
    result = tmp_path / "a.md"
    node = _node("a", result, status="pending")
    assert mp.dispatch_plan(node, "m1").stale_result is False
    result.write_text("status: done\n", encoding="utf-8")
    assert mp.dispatch_plan(node, "m1").stale_result is True


# --------------------------------------------------------------------------- Windows


def test_missing_windows_commands_are_named(monkeypatch):
    monkeypatch.setattr(mp.shutil, "which", lambda w: w if w in ("git", r"C:\a b\py.exe") else None)
    find = mp._missing_windows_commands
    assert find("test -f x") == ["test"]
    assert find("git log --oneline b | grep -q m") == ["grep"]
    assert find("if exist x (exit 0) else (exit 1)") == []
    assert find(r'"C:\a b\py.exe" -c "a | b"') == []
    assert find('git log --grep "a|b" && exit 0') == []


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe 專屬")
def test_missing_command_is_unavailable_on_windows():
    node = mp.MissionNode(
        id="a", session_name="s", brief_path="b", base_ref="main",
        done_signal="git --version | no_such_command_xyz",
    )
    out = mp.evaluate_signal(node)
    assert out.state == "unavailable" and "no_such_command_xyz" in out.detail


# --------------------------------------------------------------------------- 證據等級


def _premise_findings(premise: str) -> list[str]:
    brief = (REPO_ROOT / "references" / "brief.template.md").read_text(encoding="utf-8")
    head, rest = brief.split("## 已查證的前提（不用重查）\n", 1)
    tail = rest[rest.index("## 線索") :]
    return mp.lint_brief(f"{head}## 已查證的前提（不用重查）\n\n{premise}\n\n{tail}")


@pytest.mark.parametrize(
    "item",
    [
        "- 檔案有三欄（驗：`head -1 a.csv` → `a,b,c`）",
        "- 逾時是 30 秒（`src/client.py:42`）",
        "- 對方下週會改介面 [轉述：週會]",
        "- 瓶頸在解析 [推論]",
        "1. 檔案有三欄\n   驗：`head -1 a.csv`",
        "本次沒有預查證的前提。",
        "---",
        "**重點**：以下皆無。",
    ],
)
def test_marked_premises_pass(item):
    assert _premise_findings(item) == []


@pytest.mark.parametrize("item", ["- 這個模組是執行緒安全的", "- 已實跑確認", "* 10:30 開始變慢"])
def test_unmarked_premises_are_reported(item):
    assert any("證據等級" in f for f in _premise_findings(item))


def test_each_unmarked_premise_is_reported_separately():
    found = _premise_findings("- 甲\n- 乙 [推論]\n- 丙")
    assert len(found) == 2


def test_minimal_template_passes_lint_verbatim():
    text = (REPO_ROOT / "references" / "brief.minimal.md").read_text(encoding="utf-8")
    assert mp.lint_brief(text) == []


# --------------------------------------------------------------------------- 彙總


@pytest.mark.parametrize(
    "states, expected",
    [
        (["done", "done"], "done"),
        (["done", "pending"], "pending"),
        (["blocked", "pending"], "attention"),
        (["unavailable", "pending"], "attention"),
        (["ready", "pending"], "attention"),
        (["waiting", "pending"], "pending"),
        (["waiting", "done"], "attention"),
        (["abandoned", "done"], "done"),
    ],
)
def test_summary_says_wait_only_when_waiting_helps(states, expected):
    assert mp.summarize_states(states) == expected


def test_progress_walks_a_dependency_chain(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    first = _node("a", a)
    second = _node("b", b, depends_on=("a",), status="pending")

    def states():
        got = mp.mission_progress(_mission(first, second))
        return got.state, [n.state for n in got.nodes]

    assert states() == ("pending", ["pending", "waiting"])
    a.write_text("status: blocked\n", encoding="utf-8")
    assert states() == ("attention", ["blocked", "waiting"])
    a.write_text("status: done\n", encoding="utf-8")
    assert states() == ("attention", ["done", "ready"])


def test_abandoned_parent_is_not_shown_as_in_progress(tmp_path):
    got = mp.mission_progress(
        _mission(
            _node("a", tmp_path / "a.md", status="abandoned"),
            _node("b", tmp_path / "b.md", depends_on=("a",), status="pending"),
        )
    )
    assert got.state == "attention"


# --------------------------------------------------------------------------- 命令列


def test_check_exit_codes(tmp_path, capsys):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("status: done\n", encoding="utf-8")
    assert main(["check", str(a)]) == 0
    assert main(["check", str(a), str(b)]) == 3
    b.write_text("status: blocked\n選哪個？\n", encoding="utf-8")
    assert main(["check", str(a), str(b)]) == 4
    assert "選哪個？" in capsys.readouterr().out


def test_check_wait_returns_when_the_file_appears(tmp_path):
    path = tmp_path / "a.md"

    def finish():
        time.sleep(0.2)
        path.write_text("status: done\n", encoding="utf-8")

    worker = threading.Thread(target=finish)
    worker.start()
    try:
        assert main(["check", "--wait", "--interval", "0.05", str(path)]) == 0
    finally:
        worker.join()


def test_progress_reports_missing_plan_as_attention(capsys):
    assert main(["progress", "nope", "--wait"]) == 4
    assert "讀不到 plan" in capsys.readouterr().out


def test_progress_json(tmp_path, capsys):
    mp.write_mission(_mission(_node("a", tmp_path / "a.md")))
    assert main(["progress", "m1", "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["items"][0]["state"] == "pending"


def test_lint_command(tmp_path):
    assert main(["lint", str(REPO_ROOT / "references" / "brief.minimal.md")]) == 0
    empty = tmp_path / "x.md"
    empty.write_text("做一下\n", encoding="utf-8")
    assert main(["lint", str(empty)]) == 4


def test_module_entry_survives_a_narrow_console(tmp_path):
    """主控台編碼印不出中文時，退出碼仍要正確，不能變成例外的 1。"""
    env = {**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"}
    got = subprocess.run(
        [sys.executable, "-m", "session_dispatch", "check", str(tmp_path / "none.md")],
        cwd=REPO_ROOT, env=env, capture_output=True,
    )
    assert got.returncode == 3, got.stderr


# --------------------------------------------------------------------------- 文件


def test_skill_entry_stays_small_and_points_at_real_files():
    """入口變大就失去分流的意義；指到不存在的檔案，照做的人會停在那裡。"""
    import re

    text = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 120
    for rel in set(re.findall(r"`((?:references/)[\w.-]+\.md|SPEC\.md)`", text)):
        assert (REPO_ROOT / rel).exists(), rel
