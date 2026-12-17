# EP 安裝與 Tailscale 下載說明

版本 **2026.10.22.6**，更新日期 2026-10-22。

## 給學生的唯一入口

**https://mac-studio-1.tail4c5057.ts.net:8449/static/results-guide/index.html**

先開啟原本用於 lcdda 的 Tailscale，登入已獲准的帳號。學生可在實驗室或外網開啟此 HTTPS 說明頁，點選 Windows／macOS 下載按鈕。EP 入口使用私人 Tailscale Serve，沒有開啟 Funnel，不需公開 GitHub 或額外雲端硬碟。

舊網址 `http://mac-studio.local:8000/static/results-guide/index.html` 仍保留作區網說明頁，按鈕也指向上述安全入口；外網請改用 Tailscale 網址，`.local` 不作為外網連線位址。

## 學生安裝步驟

1. 先安裝並開啟 Claude Code、Claude Desktop 或 Codex，連上已獲准的 Tailscale。
2. 從 HTTPS 說明頁下載對應 ZIP，完整解壓。
3. macOS 開啟 `EP Setup.app`；Windows 開啟解壓資料夾內的 `EP Setup.cmd`，不要只移動啟動檔。
4. 在助手開啟的本機頁面輸入**原本 lcdda 個人 Key**，按「安裝」。一人一把、兩系統共用；不要貼進 agent 對話、命令列、截圖或回報中。
5. 重開 Claude／Codex，請 agent 呼叫 `bio_sample_list`。成功才代表 client 已載入 EP。

不需另裝 Python、Node.js 或系統 CA。助手只設定已安裝 client，不替學生安裝 Claude／Codex。本機設定與備份可能含 Key，不能交給 agent 或其他人。

## 共用 Key 的權限規則

- 既有 lcdda registry 中有穩定 UUID 的 `member` 對應 EP `analyst`，`reader` 對應 `viewer`；不自動授予 admin。
- 不讀取、重發或輪替學生明文 Key；本機同步器只讀來源資料庫的 SHA-256、UUID、角色及撤銷／到期狀態，寫入 EP 容器的 0600 快照。
- 本次有效映射 23 筆；6 筆撤銷／過期登記保持拒絕。沒有 UUID 的記錄不自動匯入，管理員需先核實身分。這些是登記筆數，不代表已完成每位學生實機安裝。
- 每 60 秒刷新快照；超過 180 秒或快照損壞即拒絕，不回退成 owner。來源到期時間由 EP 每次請求重新檢查；撤銷最多等待下一次成功同步，失敗時最遲由快照逾時拒絕。
- EP 本地撤銷優先；同雜湊若遇到不同身分對應，拒絕而不自動合併。未知 Key 不會自動註冊。

## 舊版遷移與排錯

舊設定不會自動升級。從新頁下載助手並重新輸入原 Key，或授權本機 agent 按隨附 `AGENT-REPAIR.md` 執行 `--diagnose`／`--repair`，讀取無秘密狀態即可。修復先驗證已存 Key 再備份合併，不要提供設定檔、備份或程序環境給 agent。

連不上先確認 Tailscale 與主機存取權。HTTPS 應正常驗證；有憑證警告時停止並找管理員，不用 `curl -k` 或停用安全保護。Key 被拒絕時檢查登記、撤銷／到期、UUID 與同步器狀態，不要求學生自行換第二把 Key。

macOS 仍 ad-hoc 簽署、未公證，首次開啟可能需要系統核准；Windows 原生實機驗收尚待完成。安裝器不能保證自動修復網路政策、系統阻擋或損壞設定。

## 管理員部署與維護

新增私有 Serve：`tailscale serve --bg --https=8449 http://127.0.0.1:18449`。不得改成 Funnel，也不要 reset 既有 Serve 配置。

Gateway 只綁 `127.0.0.1:18449`，只提供說明書、指定的兩個 ZIP、manifest、health、whoami 與 MCP。管理 API 不經此 gateway 開放。既有 lcdda 及其他 Serve 入口保持原設定。

```sh
docker compose -f docker-compose.yml -f docker-compose.agent-onboarding.yml -f docker-compose.onboarding-security.yml -f docker-compose.tailnet-setup.yml up -d --no-build --no-deps evo-prism ep-tailnet
```

web 映像 `evo_prism-evo-prism:tailnet-setup-20261022-r1` 保留原安全版本；analysis workers 不變。新的 host 同步服務為 `com.user.ep-lcdda-registry`，來源在 `scripts/sync_lcdda_ep_registry.py`，部署 plist 在 `deploy/`。服務只讀 lcdda，不修改兩邊資料庫。

套件與日誌工作目錄：`/Users/lab_center/LocalWork/Codex/ep-tailscale-setup-20261022/`。ZIP 在 `packages/downloads/`，雜湊版本控管副本為 `installer/release-manifest.json`；不要將 ZIP／快照／任何 Key 加進 Git。

同步器在 web 重建後會於下一輪重新寫入快照；需要立即恢復時執行 `python scripts/sync_lcdda_ep_registry.py --once`。失敗只輸出固定錯誤狀態，不將資料庫回應寫入日誌。停止開放時關閉該 Serve 埠並停止 gateway；不要回滾到明文下載。

本版改用公開 CA 信任包驗證 Tailscale HTTPS。舊版 18443 私有 CA 服務保留供既有使用者過渡，未自動移除；舊 HTTP bootstrap／ZIP 下載仍停用。

## 驗收與限制

本機與候選映像 79 項隔離測試通過，涵蓋 lcdda 格式、權限、撤銷、到期、身分衝突、registry 故障與舊設定保留。正式 HTTPS 頁面與雙平台下載雜湊通過；無 Key 401、未知下載與管理路由 404，確認 EP Funnel 關閉且既有 Serve 路由不變。

尚需學生端驗證：外部裝置的 Tailscale ACL／分享授權、Windows 原生開啟、重啟 Claude／Codex 後工具呼叫。沒有讀取或使用真實學生 Key 做端到端登入。

關閉Key頁後助手約3–4秒退出，通知遺失時約90秒無心跳後退出。診斷視窗最多等15秒；下載資料夾可刪除，請保留LOCALAPPDATA內已安裝的bridge。Windows發布者簽署及Defender/SmartScreen原生驗收待完成，詳見 INSTALLER_SECURITY_REVIEW.md。
