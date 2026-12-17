# EP agent 安裝入口（2026-10-22）

目標：學生把 `/setup/agent` 交給本機 agent，由學生在本機隱藏輸入 Key，安裝器備份並合併選定客戶端，驗證身分及 MCP tools/list。

範圍：公開 Markdown、manifest、Python 3.11+ 標準庫安裝器；Claude Code、Claude Desktop、Codex、Antigravity IDE；無秘密結果與可回復備份。保留既有 MCP、角色與分析流程。

## 步驟與驗收

- [x] 讀取現行 onboarding、部署及客戶端格式，於 LocalWork 建立隔離候選。
- [x] 實作路由與學生本機 Key 輸入；禁止從 argv/env 收取 Key。
- [x] 備份、原子合併、重跑、設定衝突與回復保護。
- [x] 隔離測試：四種客戶端、HTTP/SSE MCP、錯誤 Key、回復與秘密輸出。
- [x] 僅更新 web 容器的可回滾映像；worker 不動，公開入口與舊服務 smoke。
- [x] Git 提交本次檔案，更新完成結果與限制。

## 完成判準

公開入口可讀、下載雜湊吻合、錯誤 Key 不修改設定、舊設定保持，測試通過。`configured_restart_required` 僅代表設定及伺服器驗證，學生重啟並在客戶端呼叫工具後才算載入完成。

## 待現場驗收

學生筆電的 Wi-Fi 隔離、Windows/Linux GUI 及各桌面客戶端真機載入；不得把隔離測試宣稱為跨平台實機驗證。LAN HTTP 沿用既有部署，不在本次變更網路權限或 TLS。

## 官方格式依據

- https://learn.chatgpt.com/docs/extend/mcp?surface=cli — Codex `url` / `http_headers`。
- https://code.claude.com/docs/en/mcp — Claude Code user-scope `.claude.json`。
- https://antigravity.google/docs/mcp — Antigravity `serverUrl` / `headers`。

## 完成紀錄

- 狀態：實作、部署與程式驗收完成；學生個別電腦載入驗收待第一次使用。
- 實作 commit：`31ca5b4fb887008c6809199a2ce78c4aca6f7b31`（既有 `backup/local-code-2026-07-24` 分支，未 push）。
- 正式入口：http://mac-studio.local:8000/setup/agent
- 部署映像：`evo_prism-evo-prism:agent-onboarding-20261022-r1`。
- 僅重建 web；CPU/GPU/sandbox workers、CellProfiler、SFTP、資料庫容器保持運作。
- 本機 37 項 installer 測試通過；正式映像隔離環境共 48 項通過（37 新增 + 11 既有 onboarding 回歸）；Ruff 通過。
- 真實 app 隔離驗證：公開路由無 secret、manifest 雜湊一致、無 Key/錯 Key 401、合成 owner Key 200、舊 regulation 頁 200。
- 正式環境 LAN mDNS 與 localhost：health、join、setup/agent、setup/manifest.json、setup/client.py、setup.sh、regulation 均 200；whoami 無 Key 為 401。
- 正式環境以現有 server credential 在容器內完成只讀 whoami + MCP initialize/tools/list（77 tools）；Key 未輸出、未保存到學生設定，未建立新帳號。
- installer SHA-256：`dff587cfc86d6bb435324df6da5d9246030f97f9836a23f8acc5c83550151166`。
- 路由 smoke 使用映像所附 TestClient 的 absolute URL，避免舊版 TestClient 在 middleware 下忽略覆寫 Host header；未放寬 host 檢查。
- 部署使用兩份 Compose，操作/回滾見 `docs/guides/AGENT_ONBOARDING.md`。
- 原始專案已有其他未提交變更；本次僅提交 onboarding 相關檔案與 web_app 的 router 註冊，未納入其他分析功能。

### 未宣稱完成的項目

- 學生筆電跨裝置 Wi-Fi 測試、Windows/Linux 隱藏輸入 GUI 及各客戶端實機重新載入。
- 依賴安裝可能需本機授權；無本機操作工具的雲端 agent 不支援自動設定。
- 沿用 LAN HTTP（雜湊不等於簽章）；本次未新增 TLS 或改網路 ACL。

## 後續調整：只輸入 Key 的簡易網頁（2026-10-22）

使用者要求移除學生端說明與過程。新增 `--web`，agent 在背景準備後開啟本機網頁，學生只輸入 Key 並按安裝；自動驗證、備份與合併，成功只提示重新開啟 agent。公開入口仍供 agent 讀取，瀏覽器本身不直接寫入本機設定。

- [x] 實作單一 Key 表單、背景安裝、錯誤重試與成功頁。
- [x] 限定 loopback、隨機路徑、Host/Origin/CSRF 檢查；禁止 request log、外部資源與 Key 回顯。
- [x] 正式映像回歸與部署 r2；本次提交包含計畫更新，Second Brain 同步記錄。

### 簡易網頁驗收結果

- 本機 45 項通過；正式 r2 映像 56 項通過（含 11 項既有回歸）；Ruff 通過。
- 實測 loopback HTTP 表單提交 → 設定寫入 → 成功頁 → listener 關閉；錯誤 Key 可重試，跨來源/偽造 CSRF/錯誤 Host 拒絕，重複提交不重複安裝。
- 學生畫面只有 EP、密碼欄與安裝按鈕；成功頁只有完成與重開 agent 提醒。背景準備指示留在 agent 文件，不向學生逐步轉述。
- 正式版本 `2026.10.22.2` / image `agent-onboarding-20261022-r2`；LAN/localhost 的 7 個公開及健康路由均 200，whoami 無 Key 仍 401。
- Installer SHA-256：`4dbd824961454b2c4e94cdcc3530ce5e2ceec1f5919d209991d32193f64090f4`。
- 網頁表單由本機安裝器提供；首次啟動仍需本機 agent，不能把普通遠端網頁宣稱成可直接寫入學生電腦。跨平台瀏覽器與學生筆電真機驗收仍未完成。


## 獨立助手封裝交付（2026-10-22）

- [x] macOS universal2 App、Windows x64 可攜套件，內含 runtime；下載解壓後只輸入 Key，自動設定已安裝 Claude／Codex。
- [x] 本機無秘密診斷、有限自動修復、多 client 失敗回復；不更動系統安全政策。
- [x] macOS arm64／Rosetta x86_64 與解壓後啟動、簽署檢查通過；Windows ZIP 結構驗證通過。
- [x] 合成 Key localhost MCP bridge initialize/tools/list 通過；正式 r3 映像隔離回歸 62 passed。唯一警告為測試依賴未載入 asyncio 外掛的既有設定項。
- [x] 提供 /install、雙平台下載與 manifest，版本 2026.10.22.3；僅更新 web overlay r3。
- [ ] Windows 實機開啟、學生跨機網路與 client 重啟後工具呼叫驗收。
- [ ] Developer ID/notarization；目前 macOS ad-hoc，首次開啟可能需要系統核准。

macOS ZIP SHA256：343d62cfa0c951f51792e95cb924f4eb423cd74960d4e54fa12cd4572ee159ba。
Windows ZIP SHA256：4abef9ede64c0236590925f5b9492962522aa83d536f3ce5648a235b7c7a1ea4。
建置來源與 manifest 提交 Git；大型 ZIP 保存在 LocalWork 封裝目錄及服務下載目錄，不納入 Git。

本階段讀取正式 owner token 的測試遭自動審核拒絕，未執行；改用合成 Key 與隔離 mock MCP 驗證，不將它宣稱為正式憑證或學生實機連線驗證。完成提交後將 commit 與下載入口追加至既有 SB 上線紀錄。


## 安全修正 2026.10.22.4（2026-10-22）

使用者確認無網域，接受內網 HTTPS＋助手內建 EP CA，第一次安裝包改經可信 USB／HTTPS 交付，不要求學生裝 Tailscale 或安裝系統 CA。

- [x] 核心安裝器拒絕 HTTP（包含 loopback），HTTPS 使用明確 CA；bridge 覆蓋 TLS 關閉環境變數，移除可注入 Node 的選項及 proxy 環境。
- [x] 所有 Claude Code／Desktop／Codex 改為受內建 CA 保護的 stdio bridge；保留其他 MCP 與備份／回復保護。
- [x] 收據移除 server user_id；診斷移除 identity；拒絕 runtime 外逸 symlink。
- [x] 正式 HTTPS 代理使用 18443（8443 啟動時占用，不更動原服務），建立私有 CA 與一年期 server 憑證，私鑰不打包、不提交。
- [x] 舊 /setup 與下載路由 410、舊 ZIP 靜態路徑 404。原本網頁與分析功能維持。
- [x] 本機及正式候選映像 59 項測試通過；合成 Key 的正確 CA MCP initialize/tools/list 通過，錯誤 CA 在傳送 Key 前拒絕；惡意 TLS 環境覆蓋驗證通過。
- [x] 新 macOS universal2／Windows x64 包；macOS arm64／Rosetta 啟動、簽章與 ZIP 檢查；Windows 結構驗證。
- [ ] Windows 原生實機、學生重啟 client 後真實工具呼叫。
- [ ] 管理員以可信渠道交付新包並遷移舊 HTTP client；舊 client 仍需個別更新，不能宣稱全站明文已消除。
- [ ] Developer ID/notarization 與 Windows 發布者簽署（本次使用受控初次交付）。

安全結論：新版助手已修正本次 S1/S2/S3；S2 依賴明確接受的可信初次分發流程，不把 HTTP checksum 當成發布者驗證。無正式 Key 測試／讀取；未驗證實際學生 client 載入。提交 hash 與最新包雜湊記錄於 SB 與 installer/release-manifest.json。

最終包：macOS SHA256 `d494f152defe5cb60ba7d515e7cd19859f036952db1d6055c986f87e597c9604`；Windows SHA256 `c4ebc616aa46d64cd5901fc53b34262247fab368557ca46ba6ec9485e9d22304`。

### 說明書同步（2026-10-22）

已將 AGENT_ONBOARDING.md 重整為新版唯一操作流程，移除會誤導使用者的舊安裝、封裝與回滾指令。線上中英結果說明書及其 template／generator／Markdown 同步改為可信交付、macOS／Windows 操作、Key 本機輸入、重啟驗證與舊版遷移，移除舊 HTTP 下載按鈕。未修改分析圖表、研究來源或結果內容。

## Tailscale 說明頁與共用 lcdda Key（2026-10-22）

- [x] 新私有入口 `https://mac-studio-1.tail4c5057.ts.net:8449/static/results-guide/index.html`，沿用原頁路徑；原 .local LAN 說明頁保留。
- [x] 只在 loopback 18449 服務的 gateway 經 Serve 8449 提供 HTTPS 說明書、兩平台下載與 MCP；未開啟 EP Funnel，原有 Serve 設定保持。
- [x] 助手 2026.10.22.5 使用 Tailscale HTTPS／公開 CA，接受 lcdda 的 lcd_ 格式；學生輸入原 Key。
- [x] 只讀 hash-only registry 同步：member→analyst、reader→viewer，須有 UUID；23 筆有效，6 筆撤銷／過期拒絕。排除來源 admin，不讀明文 Key、不改 DB、不發新 Key。
- [x] 每 60 秒刷新，180 秒過期拒絕；EP 本地撤銷與身分衝突拒絕，lookup 故障不回退。
- [x] 本機及映像 79 項回歸；實際 HTTPS 下載雜湊、未驗證請求 401、未開放路由 404、Serve/Funnel 對照通過。macOS arm64／Rosetta 檢查通過。
- [x] 中英說明頁、generator、Markdown、安裝指南與 manifest 更新。
- [ ] 學生外部裝置存取權、Windows 原生與 client 實際重啟工具呼叫待驗。未讀學生 Key，不宣稱逐人端到端驗收。

macOS SHA256：9ae360babf7c40f9e5414f9a7c62a33f43a540df4e563acec95c7ce4ee14113f。
Windows SHA256：6c8ee244531db462a9a51a1af379333151d0f3107917a3f93bc121444350bc53。

## 2026.10.22.6 退出與封裝檢查
- [x] 定位關頁後仍等待600秒與診斷無限pause，造成來源資料夾被占用。
- [x] 同來源關閉通知／重整寬限／90秒心跳逾時，取消不開錯誤頁；launcher離開來源工作目錄，診斷最多等15秒。
- [x] 84項回歸通過、Ruff通過、兩平台重新封裝；Windows runtime逐檔對官方archive、Node雜湊、ZIP CRC、macOS兩架構自檢／簽章通過。npm audit已知漏洞0。
- [x] 私有HTTPS下載包與說明版本同步，安全檢查報告新增。
- [ ] Windows真實關頁刪除、Defender掃描、SmartScreen信譽／發布者簽署；不宣稱防毒認證或實機全數通過。
