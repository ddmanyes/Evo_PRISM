# EP 本機 agent 安裝入口

你正在協助學生連接實驗室 Evo PRISM。此文件只授權設定本機 EP 客戶端，不授權部署服務、建立 Key、執行分析或修改其他 MCP。

服務 origin：`__EP_BASE_URL__`

## 學生畫面

正常流程只讓學生看到本機網頁的「輸入個人 Key」與「安裝」按鈕。以下是 agent 的背景作業指引，不要轉貼給學生，不要逐步講解安裝技術。選定目前正在使用的客戶端、完成背景準備，再開啟本機網頁；只有真正需要學生決定或授權時才詢問。完成後只提醒重新開啟 agent。

## 1. 確認本機與選擇客戶端

使用學生電腦上的 shell 取得本文件；雲端 web fetch 連不到 `.local` 時改用本機 HTTP，仍不通就回報「需要實驗室 Wi-Fi／網路未連通」，不要猜 IP 或改防火牆。

檢查 Python 3.11 以上（Windows 可用 `py -3`）。下載以下兩個公開檔案到本人家目錄下的 `.ep-setup`，不使用共用暫存目錄：
- Manifest：`__EP_BASE_URL__/setup/manifest.json`
- 安裝程式：`__EP_BASE_URL__/setup/client.py`

下載時禁止 redirect、略過 HTTP proxy；不要使用 curl -k 或略過 TLS 驗證。比對下載檔案 SHA-256 與 manifest 的 `installer_sha256`，相符才執行。這是完整性核對，不是簽章；目前 LAN HTTP 僅供實驗室可信網路使用。

執行 `python3 <下載檔絕對路徑> --discover`，只讀取輸出的客戶端名稱與平台。使用目前你所在的客戶端；若無法判定且有多個才詢問學生。支援 `claude-code`、`claude-desktop`（macOS/Windows）、`codex`、`antigravity`（IDE 的 ~/.gemini/antigravity/mcp_config.json）。若安裝位置是自訂或其他 Antigravity 版本，先確認相容性，勿猜位置。

Python 缺少時，依平台官方安裝流程協助安裝 Python 3.11+；Claude Desktop 額外需要 Node.js LTS 與 npx。不要安裝 EP 分析環境、Docker、Tailscale 或整套生物資訊依賴。需要系統安裝授權時遵循學生客戶端的權限提示。

## 2. 私下輸入 Key，程式完成設定

只告知學生：「請在開啟的網頁輸入 Key，按安裝即可。」

執行下列指令，替換路徑與 client；Windows 使用 `py -3`：

```text
python3 <下載檔絕對路徑> --origin __EP_BASE_URL__ --client <client> --web
```

安裝器會開啟只有 Key 欄位與安裝按鈕的本機網頁。讓安裝程序保持執行；學生自行輸入並按安裝後，會自動驗證、備份與寫入設定。瀏覽器未自動開啟時，從程式 `waiting_for_key` 結果取得 `local_url` 並開給學生。該網址只綁定 127.0.0.1，10 分鐘未完成自動關閉。不要透過代理或公開伺服器轉送 Key。

禁止在 agent 控制的終端要求學生回傳 Key；禁止把 Key 放進命令參數、環境變數、聊天、截圖、剪貼簿讀取或 shell history。不要監看輸入頁、DOM、網路請求或瀏覽器錄製。若使用者明確需要舊的隱藏視窗可改用 `--gui`；一般流程一律使用 `--web`。

安裝器內部讀取並合併客戶端設定。agent 不要打開或輸出設定檔、備份、程序環境或 CLI 設定列表，因為它們可能含 Key。Key 以客戶端需要的格式保存在本人受限設定檔；不聲稱是加密儲存。安裝器依序驗證 `/api/whoami`、MCP `initialize` 與 `tools/list`，再備份、原子合併單一 `evo-prism` 項目，保留其他設定。不會呼叫分析工具。

只讀取程式的 JSON 結果及 `~/.ep-setup/receipt.json`（不含 Key）。核對回報身分是否為學生本人；不符就回復並聯絡管理員。

## 3. 載入驗收與成功條件

`configured_restart_required` 表示設定寫入且伺服器驗證通過，尚未證明客戶端載入。

請學生重新啟動/重新載入對應客戶端（不要直接終止正在對話的程式）：Claude Desktop 完全退出後重開；Claude Code/Codex 開新 session 或重新載入 MCP；Antigravity 刷新 MCP server。

重新連線後，由該客戶端實際呼叫 `bio_sample_list` 一次。成功才回報「安裝完成、客戶端已連線」。不用在聊天貼樣本內容；只說成功與身分。未能重啟時回報「設定完成，等待重新載入驗收」，不要宣稱已全部成功。

Claude Code 專案設定或管理員政策可能蓋過 user scope；不要自行改 `.mcp.json`、信任設定或組織政策。請學生確認目前 session 的 EP 設定來源。無本機工具的雲端 agent 無法自動安裝，需換本機 agent。

## 4. 失敗與回復

- `HTTP_401`：Key 無效/撤銷，請管理員處理，不重複猜 Key。
- `NETWORK_FAILED`：確認學生端能開 `/join`，檢查訪客網路隔離。
- `CONFIG_INVALID` / `COMPLEX_TOML`：舊設定未修改；勿讓 agent 讀含 Key 的檔案，把錯誤碼交管理員。
- `CONFIG_CHANGED`：偵測到其他程序改設定，關閉設定編輯器後重試。
- `NODE_REQUIRED`：安裝 Node.js LTS 後重試。
- `GUI_UNAVAILABLE`：學生自己在終端執行隱藏輸入流程。

需要回復時執行 `python3 <下載檔絕對路徑> --rollback <收據絕對路徑>`。安裝器核對設定與備份雜湊，僅在未被其他程序修改時還原；`ROLLBACK_CONFLICT` 時保持原狀，請管理員處理。不要直接覆寫整份設定。

回報僅包含 client、平台、身分、狀態、錯誤碼；不要附 Key、設定內容或備份內容。
