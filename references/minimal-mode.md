# 最小模式：一份派工單、一個新 session、一個結果檔

用在「前一段做完，後一段交給乾淨的 session」，例如：分析完資料，另開 session 寫報告或做簡報。
不需要 mission plan、worktree 或背景執行。

## 為什麼拆

- **上下文變小。** 前一段讀過的原始資料、試錯過程，後一段多半用不到，留著只會讓每次請求都帶上
  它們，也更快觸發壓縮。壓縮後細節變成摘要，常常又得重讀一次檔案。
- **快取撐得比較久。** 用 Claude 訂閱方案的額度時，主對話的 prompt cache 保留 1 小時，subagent
  預設 5 分鐘；用 API key 或超出方案額度時，兩者預設都是 5 分鐘
  （[官方說明](https://code.claude.com/docs/en/prompt-caching)）。後一段會反覆停下來等渲染或
  檢查時，差別才明顯。

**拆了不一定省。** 派工單若把前一段的內容整份搬過去，新 session 的上下文不會比較小。

## 步驟

以下把工作資料夾裡的 `handoff/` 當交接處，任務名用 `report` 示範。

### 1. 原本的 session 寫派工單

複製 `references/brief.minimal.md` 成 `handoff/report.brief.md` 並填好。最重要的三件事：

- **輸入只列必要的檔案**，並寫明「只讀這些」。大型原始資料先整理成小表格或摘要檔再列進來。
- **前提標出證據等級**，讓新 session 知道哪些可以直接用、哪些只是推測。
- **寫上限**：幾頁、最多改幾輪、什麼情況要停下來。沒有上限的「做到好」會一直改下去。

派出前確認 `handoff/report.result.md` **不存在**。上一輪留下的結果檔會讓新任務一開始就被判成
完成；有的話先改名留存。

有 Python 時可以檢查有沒有漏段：

    python -m session_dispatch lint handoff/report.brief.md

### 2. 開新 session

在同一個資料夾開一個新的終端機分頁：

    claude "Read handoff/report.brief.md and follow it exactly."

- 提示語只給檔案路徑，不要把派工單全文貼進命令列。多行文字和引號在不同 shell 下會被截斷或改寫。
- 第一次先用前景分頁，權限詢問跳出來時你看得到。跑順了再考慮背景執行。
- 要換模型或思考強度，在這個 session 換，不影響原本那個。
- Windows PowerShell 若因執行原則擋下 `claude`，改用 `claude.cmd`。

### 3. 新 session 做完，寫結果檔

派工單範本已經寫好這段要求。結果檔長這樣：

    status: done

    產出：handoff/report.pptx
    驗證：第 3、7 頁的數字已對回 handoff/summary.csv
    沒做：附錄（派工單沒有要求）
    需要你決定：無

遇到派工單沒涵蓋的決定時，第一行寫 `status: blocked`，下面寫卡在哪裡、有哪些選項。
**結果檔最後才寫**，產出都存好了再寫它。

### 4. 原本的 session 收回

    python -m session_dispatch check handoff/report.result.md

或直接看第一行。然後：

- `done`：打開產出檔抽查，再往下用。**只讀結果檔，不要把製作過程貼回來。**
- `blocked`：做決定，寫進派工單，把舊結果檔改名，請同一個 session 接著做。
- 第一行不是狀態行：打開來看，不要當成完成。

## 怎麼知道有沒有變好

拿同一件工作比較拆之前與之後，模型、思考強度、產出規模都維持一樣：

| 看什麼 | 怎麼看 |
|---|---|
| 壓縮次數 | 兩個 session 各壓縮幾次 |
| 上下文被什麼占滿 | 快滿時執行 `/context` |
| 用量 | 兩個 session 加總，不是只看新的那個 |
| 品質 | 產出有沒有少東西、數字對不對 |

用量沒降的常見原因：派工單帶太多背景、輸入檔太大、反覆渲染並讀回圖片。先改這三個，再考慮平行。
