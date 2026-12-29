"""直接派出的行為測試。以假的 `claude` 執行檔代替真的，所以三個平台都能跑。

重點是手動做會默默出錯的地方：派出一半才發現不合格、產出落在別處、卡在權限詢問卻顯示進行中、
上一輪的結果檔、以及收尾時丟掉還沒保存的工作。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from session_dispatch import direct
from session_dispatch.__main__ import main

REPO_ROOT = Path(__file__).resolve().parents[1]

FAKE = r'''
import json, os, pathlib, sys
db = pathlib.Path(os.environ["FAKE_CLAUDE_DB"])
data = json.loads(db.read_text()) if db.exists() else {"calls": [], "sessions": {}}
args = sys.argv[1:]
data["calls"].append({"args": args, "cwd": os.getcwd()})
out, code = "", 0
if args[0] == "agents":
    out = json.dumps(list(data["sessions"].values()))
elif args[0] in ("stop", "rm"):
    if args[0] == "rm" and data.get("refuse_rm"):
        out, code = "kept - 1 unpushed commit", 1
    elif args[0] == "rm":
        data["sessions"].pop(args[1], None)
elif data.get("untrusted"):
    out, code = "Workspace not trusted. Run `claude` once.", 1
elif "--resume" in args:
    sid = args[args.index("--resume") + 1]
    out = "backgrounded \u00b7 %s \u00b7 x" % sid[:8]
else:
    sid = "%08x" % (0xabc000 + len(data["calls"]))
    name = args[args.index("--name") + 1]
    data["sessions"][sid] = {"id": sid, "sessionId": sid + "-full", "name": name, "state": "working"}
    out = "backgrounded \u00b7 %s \u00b7 %s" % (sid, name)
db.write_text(json.dumps(data))
sys.stdout.buffer.write((out + "\n").encode("utf-8"))
sys.exit(code)
'''


class Fake:
    def __init__(self, db: Path):
        self.db = db

    @property
    def data(self) -> dict:
        return json.loads(self.db.read_text()) if self.db.exists() else {"calls": [], "sessions": {}}

    def set(self, **kw) -> None:
        self.db.write_text(json.dumps({**self.data, **kw}))

    def session(self, **kw) -> None:
        sessions = self.data["sessions"]
        for entry in sessions.values():
            entry.update(kw)
        self.set(sessions=sessions)

    def launches(self) -> list[dict]:
        return [c for c in self.data["calls"] if "--bg" in c["args"]]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE, encoding="utf-8")
    if os.name == "nt":
        binary = tmp_path / "claude.cmd"
        binary.write_text(f'@"{sys.executable}" "{script}" %*\n')
    else:
        binary = tmp_path / "claude"
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        binary.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(binary))
    monkeypatch.setenv("FAKE_CLAUDE_DB", str(tmp_path / "db.json"))
    monkeypatch.setattr(direct, "_GRACE_SECONDS", 0)
    return Fake(tmp_path / "db.json")


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "my project"
    (folder / "handoff").mkdir(parents=True)
    monkeypatch.chdir(folder)
    return folder


def brief(project: Path, task: str = "report") -> str:
    text = (REPO_ROOT / "references" / "brief.task.md").read_text(encoding="utf-8")
    text = re.sub(r"<[^<>\n]+>", "x", text.replace("<任務名>", task))
    path = project / "handoff" / f"{task}.brief.md"
    path.write_text(text, encoding="utf-8")
    return f"handoff/{task}.brief.md"


def finish(project: Path, task: str = "report", status: str = "done") -> Path:
    path = project / "handoff" / f"{task}.result.md"
    path.write_text(f"status: {status}\n\n說明\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- 派出


def test_send_launches_and_remembers(fake, project):
    assert main(["send", brief(project), brief(project, "slides"), "--model", "m"]) == 0
    first, second = fake.launches()
    assert first["args"][-1] == "Read handoff/report.brief.md and follow it exactly."
    assert Path(first["cwd"]).resolve() == project.resolve()
    assert "--model" in first["args"] and "--worktree" not in first["args"]
    assert [i.task for i in direct.load_state(project / "handoff")] == ["report", "slides"]


def test_isolation_is_turned_off_for_that_session_only(fake, project):
    """不關掉的話，worker 會先搬進自己的 worktree，產出落在派出方找不到的地方。"""
    main(["send", brief(project)])
    args = fake.launches()[0]["args"]
    settings = json.loads(Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8"))
    assert settings == {"worktree": {"bgIsolation": "none"}}
    assert not (project / ".claude").exists()


def test_permission_mode_is_never_chosen_for_the_user(fake, project):
    main(["send", brief(project)])
    assert "--permission-mode" not in fake.launches()[0]["args"]


def test_one_bad_brief_stops_the_whole_batch(fake, project, capsys):
    good, bad = brief(project), brief(project, "slides")
    path = project / bad
    path.write_text(path.read_text(encoding="utf-8").replace("## 邊界", "## 其他"), encoding="utf-8")
    assert main(["send", good, bad]) == 4
    assert "邊界" in capsys.readouterr().err
    assert fake.launches() == []


def test_unfilled_template_is_refused(fake, project, capsys):
    template = (REPO_ROOT / "references" / "brief.task.md").read_text(encoding="utf-8")
    (project / "handoff" / "report.brief.md").write_text(
        template.replace("<任務名>", "report"), encoding="utf-8"
    )
    assert main(["send", "handoff/report.brief.md"]) == 4
    assert "沒填" in capsys.readouterr().err
    assert fake.launches() == []


def test_stale_result_is_refused(fake, project, capsys):
    path = brief(project)
    finish(project)
    assert main(["send", path]) == 4
    assert "已經存在" in capsys.readouterr().err
    assert fake.launches() == []


def test_open_task_cannot_be_sent_twice(fake, project):
    path = brief(project)
    assert main(["send", path]) == 0
    assert main(["send", path]) == 4
    assert len(fake.launches()) == 1


def test_brief_that_never_mentions_its_result_file_is_refused(fake, project):
    path = project / brief(project)
    path.write_text(path.read_text(encoding="utf-8").replace("report.result.md", "other.md"), encoding="utf-8")
    assert main(["send", str(path)]) == 4


def test_name_collision_gets_a_suffix(fake, project):
    fake.set(sessions={"1": {"id": "1", "name": "My-Project-Report", "state": "working"}})
    main(["send", brief(project)])
    assert direct.load_state(project / "handoff")[0].name == "my-project-report-2"


def test_dry_run_starts_nothing(fake, project):
    assert main(["send", brief(project), "--dry-run"]) == 0
    assert fake.launches() == []
    assert not (project / "handoff" / direct.STATE_NAME).exists()


def test_untrusted_folder_asks_the_user(fake, project, capsys):
    fake.set(untrusted=True)
    assert main(["send", brief(project)]) == 4
    assert "使用者" in capsys.readouterr().err
    assert direct.load_state(project / "handoff") == []


# --------------------------------------------------------------------------- 等待


@pytest.mark.parametrize(
    "session, state, words",
    [
        ({"state": "working"}, "pending", ""),
        ({"state": "blocked", "waitingFor": "permission prompt"}, "blocked", "claude attach"),
        ({"state": "blocked", "waitingFor": "input needed"}, "blocked", "claude attach"),
        ({"state": "done"}, "unavailable", "沒有結果檔"),
        ({"state": "failed"}, "unavailable", "出錯"),
    ],
)
def test_session_state_is_used_until_there_is_a_result(fake, project, session, state, words):
    main(["send", brief(project)])
    fake.session(**session)
    row = direct.evaluate_items(direct.load_state(project / "handoff"))[0]
    assert row.state == state and words in row.detail


def test_result_file_outranks_session_state(fake, project):
    main(["send", brief(project)])
    fake.session(state="working")
    finish(project)
    assert main(["wait"]) == 0


def test_vanished_session_is_not_shown_as_working(fake, project):
    main(["send", brief(project)])
    fake.set(sessions={})
    assert main(["wait"]) == 4


def test_unknown_roster_is_not_read_as_vanished(fake, project, monkeypatch):
    main(["send", brief(project)])
    monkeypatch.setattr(direct, "enumerate_background_sessions", lambda: None)
    assert main(["status"]) == 3


def test_wait_can_skip_the_blocked_one(fake, project):
    main(["send", brief(project), brief(project, "slides")])
    finish(project, "report", "blocked")
    finish(project, "slides")
    assert main(["wait"]) == 4
    assert main(["wait", "slides"]) == 0


# --------------------------------------------------------------------------- 續做與收尾


def test_resume_continues_the_same_session(fake, project):
    """帶其他旗標時 Claude Code 會另開複本，舊的那個就留在清單上。"""
    main(["send", brief(project)])
    before = direct.load_state(project / "handoff")[0]
    finish(project, status="blocked")
    assert main(["resume", "report"]) == 0
    args = fake.launches()[-1]["args"]
    assert args[:3] == ["--resume", before.session_id, "--bg"] and len(args) == 4
    assert direct.load_state(project / "handoff")[0].id == before.id
    assert (project / "handoff" / "report.result.1.md").exists()
    assert main(["status"]) == 3


def test_close_refuses_unfinished_work(fake, project):
    main(["send", brief(project)])
    assert main(["close"]) == 4
    assert fake.data["sessions"]
    assert main(["close", "--force"]) == 0
    assert not fake.data["sessions"]


def test_close_keeps_outputs_and_removes_only_its_own_files(fake, project):
    main(["send", brief(project)])
    finish(project)
    assert main(["close"]) == 0
    assert sorted(p.name for p in (project / "handoff").iterdir()) == ["report.brief.md", "report.result.md"]


def test_close_reports_a_refused_worktree(fake, project, capsys):
    main(["send", brief(project)])
    finish(project)
    fake.set(refuse_rm=True)
    assert main(["close"]) == 4
    assert "unpushed" in capsys.readouterr().out
    assert len(direct.load_state(project / "handoff")) == 1


# --------------------------------------------------------------------------- worktree


@pytest.fixture
def repo(project):
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    return project


def test_worktree_result_is_expected_inside_the_worktree(fake, repo):
    assert main(["send", brief(repo), "--worktree"]) == 0
    item = direct.load_state(repo / "handoff")[0]
    args = fake.launches()[0]["args"]
    assert args[args.index("--worktree") + 1] == item.name
    assert "--settings" not in args and "--add-dir" in args
    expected = repo / ".claude" / "worktrees" / item.name / "handoff" / "report.result.md"
    assert Path(item.result).resolve() == expected.resolve()


def test_close_brings_the_result_out_of_the_worktree(fake, repo):
    """結果檔留在裡面，worktree 就永遠有未提交的檔案，收不掉。"""
    main(["send", brief(repo), "--worktree"])
    inside = Path(direct.load_state(repo / "handoff")[0].result)
    inside.parent.mkdir(parents=True)
    inside.write_text("status: done\n", encoding="utf-8")
    assert main(["close"]) == 0
    assert not inside.exists()
    assert (repo / "handoff" / "report.result.md").exists()


def test_worktree_needs_the_repo_root(fake, repo, monkeypatch):
    sub = repo / "sub"
    (sub / "handoff").mkdir(parents=True)
    path = brief(sub)
    monkeypatch.chdir(sub)
    assert main(["send", path, "--worktree"]) == 4
    assert fake.launches() == []


# --------------------------------------------------------------------------- 入口


def test_entry_runs_from_any_folder_without_installing(project):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    got = subprocess.run(
        [sys.executable, str(REPO_ROOT / "dispatch.py"), "status"],
        cwd=project, env=env, capture_output=True,
    )
    assert got.returncode == 4, got.stderr


def test_skill_only_names_commands_that_exist():
    text = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    used = set(re.findall(r"dispatch\.py (\w+)", text))
    assert used == {"send", "wait", "resume", "check", "close"}
