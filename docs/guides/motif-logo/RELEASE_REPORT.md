# EP motif logo 完成紀錄

- 功能：bio_run_regulation / motif_logo，EP Web 與 CPU 已部署。
- 9 個參考motif／115位置來自 EP 已有 HOCOMOCO12_mouse.meme 與 JASPAR2024_vert.meme，依 two FIMO result tables 的精確 ID 選取；不是樣本重新估計，也不是新掃描。
- 數值驗證9項通過；隔離實際HTTP/身份/queue/default worker/analysis_run/artifacts共40項通過。正式queue驗收 analysis_id=25ff2ca8-2874-4f34-8cdb-fce37f241546，owner=qa_motif_logo_20261022，5個輸出及摘要登記。
- 圖片人工視覺檢查；網頁JS語法通過。未宣稱完整瀏覽器互動E2E。
- 說明書網頁/Markdown增至38項；第38項含三組圖例、資料下載及4頁中文PDF補充，四頁逐頁渲染檢查。下載HTTP200。網站ZIP同步更新。
- 新映像 motif-logo-web-20261022-r1 基於 tailnet-setup-20261022-r1；CPU motif-logo-cpu-20261022-r1 基於 cellchat-20261022-r3。部署使用既有4份compose加本工作目錄 compose.motif-logo.yml，未變更其他服務。
- 回復：用同一compose序列、最後覆蓋image回原Web/CPU tag，up --no-build --no-deps兩服務；保留新分析資料。baseline/保存更動前來源，manual-backup/保存說明書生成器與文字。
- 後續重建/重啟務必包含 compose.motif-logo.yml；此增量檔為目前運行版本配置。
