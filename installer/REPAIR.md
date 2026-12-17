# EP 安裝助手：本機 agent 修復入口

學生授權安裝失敗排查時，執行助手的 `--diagnose`；讀取輸出的 JSON 或診斷檔，勿讀取 MCP 設定/備份內容、程序環境、瀏覽器 DOM 或輸入 Key 的畫面。

- macOS：`"<EP Setup.app>/Contents/MacOS/EP Setup" --diagnose`
- Windows：`"<解壓縮資料夾>\runtime\python.exe" "<解壓縮資料夾>\app\assistant.py" --diagnose`
- 診斷檔：macOS `~/Library/Application Support/EvoPRISM/Setup/diagnostics.json`；Windows `%LOCALAPPDATA%\EvoPRISM\Setup\diagnostics.json`。

診斷結果只含平台、client 與狀態，不含 Key。只有助手本身在內部讀取已保存的憑證來驗證連線。

對現有可解析設定可使用同一命令的 `--repair`：以既有 Key 驗證固定 EP 服務，再備份/合併 EP 項目；其他 MCP 保留。修復器不猜 Key、不改防火牆、不關閉防毒或作業系統安全保護。

- `NOT_CONFIGURED` / `KEY_INPUT_REQUIRED`：重新開啟助手，由學生在本機頁面輸入 Key。
- `HTTP_401`：請管理員更換或確認 Key，不要重複嘗試。
- `NETWORK_FAILED`：確認 Tailscale 已連線且具主機存取權，能 GET `https://mac-studio-1.tail4c5057.ts.net:8449/health`。由助手內建 CA 驗證；不要使用 curl -k、停用 TLS 驗證或安裝全系統 CA。此版本使用公開 CA；瀏覽器不應有憑證警告，若出現請停止並回報管理員。
- `CONFIG_INVALID` / `COMPLEX_TOML`：停止；不要擅自覆寫其他設定。可由助手 `ep_client_setup.py --rollback <receipt>` 處理沒有後續修改的備份。
- `NO_CLIENT`：先安裝並開啟 Claude/Codex，再重開助手。
- `RUNTIME_MISSING`：重新下載完整安裝包，不要只移動 Windows 的啟動檔；從完整新下載的助手重試。
- `REPAIRED_RESTART_REQUIRED`：請學生重啟 client，實際呼叫 `bio_sample_list` 成功後才回報完全修復。

不得保證網路隔離、無效 Key 或系統政策限制可以自動修復。不要輸出原始例外或設定內容。

所有 client 現在使用助手的 stdio TLS bridge。舊 HTTP 設定可由 --repair 讀取原 Key，在固定 HTTPS 端點驗證後遷移；未通過驗證時保留原設定。修復後需重開 client。新的安裝包只經可信 USB／HTTPS 管道交付。

版本 2026.10.22.6：先連上已獲准的 Tailscale。沿用學生既有 lcdda 個人 Key；只接受已登記且有效的成員，沒有自動升級管理員權限。管理員診斷若發現共用登記快照超過 180 秒，先修復同步服務，不要讓學生重複輸入或更換 Key。

關閉 Key 頁面會通知助手退出（約 3–4 秒）；瀏覽器異常結束或通知遺失時，約 90 秒沒有心跳後退出。診斷視窗最多等 15 秒後結束。刪除下載的 ZIP／解壓縮資料夾不影響已安裝於 LOCALAPPDATA 的 bridge；請勿刪除使用中的 EvoPRISM/Setup 執行環境。舊版已啟動的程序不會因下載新版而自動結束。
