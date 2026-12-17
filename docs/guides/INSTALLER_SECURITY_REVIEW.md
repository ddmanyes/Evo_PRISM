# 安裝助手退出與封裝安全檢查（2026-10-22）

範圍：EP 助手、核心設定器、本機網頁、Windows launcher、stdio bridge、runtime 封裝與依賴；不代表整個分析平台已做全面安全稽核。

## 已定位與修正

- 2026.10.22.5 關閉 Key 網頁後沒有關閉通知，背景程序繼續等待最多600秒，Windows 因正在使用 pythonw/runtime 而拒絕刪除來源資料夾。
- 2026.10.22.6 加入僅限同來源、隨機 capability 路徑的 pagehide 通知，約3–4秒後退出；重新整理／返回頁面可清除關閉狀態。每15秒心跳；通知遺失或瀏覽器崩潰時，90秒無心跳後退出。這些事件不傳 Key。
- 診斷／修復 launcher 不再無限 pause，最多等待15秒顯示結果；launcher 的工作目錄改為 TEMP，避免命令視窗持續占用解壓目錄。
- browser.open 失敗立即釋放 listener；取消與逾時正常結束，不再另開錯誤網頁。
- 已安裝 bridge 位於 LOCALAPPDATA/EvoPRISM/Setup/<version>，來源 ZIP／解壓資料夾可刪；執行中的正式 bridge 目錄不應刪除。舊程序不會自動更新或被新版終止。

## 安全驗證與限制

- 84項隔離回歸測試通過：包括關閉、失去心跳、瀏覽器啟動失敗、重新整理、跨來源拒絕、TLS／Key處理、重試與設定保留。
- 靜態檢查無安裝開機啟動、關閉防毒／防火牆、全系統憑證匯入、shell=True 或混淆啟動碼。
- Python／Node 下載限定官方來源並比對 runtime-lock 的 SHA256；依賴使用 npm lock 與 npm ci --ignore-scripts。2026-10-22 npm audit --omit=dev 回報0項已知漏洞。此結果不是防毒掃描或完整供應鏈保證。
- Windows EP 啟動腳本／Python 原始碼沒有 EP 發布者 Authenticode 簽章；第三方 runtime 的原廠簽章不涵蓋 EP 自有程式。macOS 是 ad-hoc 簽章，尚未公證。
- Windows Defender／SmartScreen／Smart App Control 原生檢查與刪除實機驗收仍待完成。不能宣稱不會警告或「防毒認證安全」。不關閉防護、不加入排除、不解除下載標記來繞過檢查。
- 沒有把私人安裝包上傳 VirusTotal／公開分析服務。

Microsoft 官方說明：https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation

學生可在 Windows 對完整解壓資料夾執行 Microsoft Defender 掃描，回報偵測名稱與警告畫面（勿包含Key）。SmartScreen 的未知發布者／信譽警告與 Defender 偵測到惡意程式需分別處理；仍需可信發布者簽署與原生驗收。
