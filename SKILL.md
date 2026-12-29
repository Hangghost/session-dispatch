---
name: session-dispatch
description: >
  把工作交給另一個獨立的 agent session 做，再把結果收回來。三種規模：單棒交接（一份派工單、
  一個新 session、一個結果檔）、平行分段（各做各的檔案，最後合併）、完整 mission（多節點、
  有依賴、各自的 worktree 或跨 repo）。涵蓋派工單寫法、完成判定、進度彙總與收斂。
  Use when: 一個 session 同時做太多事而一直壓縮上下文、要把後半段工作（寫報告、做簡報、審查）
  交給乾淨的 session、要把一件大工作切成幾段平行做、討論結束後有 2 個以上可分開執行的下游
  任務、要把 worker 派到另一個 repo、或要對一批 subagent 發正式派工單。
---

# session-dispatch

把工作交給另一個 session，再把結果收回來。

**先選規模，只讀那一份。** 三份文件由輕到重，用不到的不要載入：派工的好處之一是讓每個
session 的上下文變小，先讀進一整套用不到的規則就抵消了。

| 你的情況 | 用哪一種 | 只讀這份 |
|---|---|---|
| 一段工作做完，後面一段想交給乾淨的 session | **最小模式** | `references/minimal-mode.md` |
| 同一段工作可以切成 2～4 份同時做，最後合併 | **平行模式** | 上一份，再加 `references/parallel-mode.md` |
| 節點之間有依賴、要改程式碼（各自的 worktree 與分支）、跨 repo、或節點更多 | **完整 mission** | `references/mission-workflow.md` |

拿不定就從最小模式開始。它的派工單和結果檔可以原樣帶進另外兩種。

## 先決定要不要派

以下情況留在原本的 session 做比較好：

- 後面那段需要前面的大部分脈絡。派工單會長到跟原本的上下文差不多，等於沒省。
- 工作很短。每個新 session 都要重新載入專案設定與規則。
- 只需要一個結論，中間過程不用看。這是 subagent 的用途。

## 三種規模共用的四條規則

1. **派工單寫成檔案。** 新 session 不知道你們談過什麼，只看得到派工單。寫它查不到的東西：
   已經確認的事實、排除過的做法、界線。它自己查得到的，給路徑就好。
2. **完成與否看結果檔，不看訊息。** worker 說「做完了」可能是真心的，檔案卻寫在別的地方。
3. **結果檔第一行是狀態**：`status: done` 或 `status: blocked`。只看檔案存不存在，會把停下來
   等決定的 worker 當成做完。
4. **收回來的結果要驗證。** 打開產出檔，至少抽查一個數字或一個主張，再往下用。

## 指令

`session_dispatch/` 只用 Python 標準函式庫（3.9 以上），Windows、macOS、Linux 都能跑。在本 repo
目錄內可直接執行；要在別的目錄用，先 `pip install <本 repo 路徑>`。

    python -m session_dispatch check <結果檔>...        # 檢查一或多份結果檔
    python -m session_dispatch progress <mission-id>    # 彙總一份 mission plan
    python -m session_dispatch lint <派工單>            # 檢查派工單有沒有漏段

`check` 與 `progress` 加 `--wait` 會等到不再是進行中才結束。退出碼：`0` 全部完成、`3` 還在進行、
`4` 需要處理（有人停下、訊號壞了、或有節點可以派出）。**只有 `3` 代表繼續等。**

沒裝 Python 也能用最小模式：打開結果檔看第一行就好。

## 其他文件

- `references/brief.minimal.md`、`references/brief.template.md`：派工單範本（單棒用、mission 用）
- `references/cross-repo.md`：worker 在另一個 repo 時的做法
- `references/incidents.md`、`references/decisions.md`：規則的實測來源、否決過的替代方案
- `SPEC.md`：規範條文
