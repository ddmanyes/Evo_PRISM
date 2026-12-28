# EP 實驗室成員連線、排隊分析與資料匯入

這份流程讓實驗室同仁用個別 EP API key 查詢資料庫、提交分析，並用專用的 SFTP 收件容器（見 [SFTP_INTAKE.md](SFTP_INTAKE.md)）傳入已處理好的資料。不接受 FASTQ 前處理；影像檔（NDPI、TIFF）只保存，不在匯入時轉檔。

## 權限與執行模型

| 角色 | 即時查詢 | 排隊分析 | 自己的 staging | Key/高權限維運 |
|---|---:|---:|---:|---:|
| `viewer` | 是 | 否 | 否 | 否 |
| `analyst` | 是 | 是 | 驗證與提升 | 否 |
| `admin` | 是 | 是 | 全部 | 是 |

查詢工具不進佇列，直接回應。重量分析必須用 `bio_submit_analysis`；CPU 與 GPU worker 各自單件執行，不會佔住 MCP 請求。`requested_by` 來自通過驗證的 key，使用者參數無法冒名。

## 管理員：發行與撤銷 key

1. 先套用 schema v27（key/audit）與 v28（job queue）migration。容器 entrypoint 會用 `scripts/run_pending_migrations.py` 依版本處理；既有 v26 是 embedding migration，不得重用。
2. 用 admin 身分呼叫：

```json
{
  "tool": "bio_manage_api_key",
  "arguments": {
    "action": "issue",
    "user_id": "alice@example.org",
    "role": "analyst"
  }
}
```

3. `api_key` 只在這次回應顯示。用實驗室已核准的私密通道交給本人，不要放在 Git、Second Brain、email 群組或截圖。伺服器只儲存 SHA-256 hash 與顯示用 prefix。
4. 只查 metadata：

```json
{"tool":"bio_manage_api_key","arguments":{"action":"list","user_id":"alice@example.org"}}
```

5. 離職、遺失或洩漏時，立即用 list 顯示的 `key_prefix` 撤銷：

```json
{"tool":"bio_manage_api_key","arguments":{"action":"revoke","key_prefix":"epk_examplepref"}}
```

已撤銷 key 會立即失效，不會回退為舊的 owner token。`MCP_AUTH_TOKEN`/`MCP_AUTH_TOKENS` 只是管理員相容入口，不應分發給成員。

## 成員：連入與使用佇列

Tailscale/對外服務必須使用 `MCP_AUTH_REQUIRED=true`（Docker Compose 已強制）。MCP client 連至 `http://<tailscale-host>:8000/mcp`，HTTP header 帶：

```text
Authorization: Bearer epk_...
```

一般查詢（例如 `bio_history_lookup`、`bio_sample_list`）直接呼叫。分析請交給佇列：

```json
{
  "tool": "bio_submit_analysis",
  "arguments": {
    "tool_name": "bio_run_deg",
    "arguments": {"sample_id": "lab-sample-1"},
    "max_retries": 1
  }
}
```

保留回傳的 `job_id`，之後用：

```json
{"tool":"bio_job_status","arguments":{"job_id":"<job-id>"}}
{"tool":"bio_list_jobs","arguments":{"status":"queued","limit":20}}
{"tool":"bio_cancel_job","arguments":{"job_id":"<job-id>"}}
```

`analyst` 只看得到並只能取消自己的 job。已排隊的 job 會立即變成 `canceled`；執行中 job 是協作式取消，現有分析函式不保證在中間強制終止，但完成後不會以成功結案。

## 分析紀錄可見性

`viewer` 與 `analyst` 的 key 都採 own-only：只能列出、搜尋或直接開啟 `requested_by` 等於本人 `user_id` 的分析紀錄，以及由這些分析產生的 artifact、report、figure、L1 語意快取、impact／version compare 結果與 job。即使知道別人的 `analysis_id`、`artifact_id`、`figure_id` 或結果路徑，也只會收到與「不存在」相同的回應，不會透露目標是否存在。`admin` 可讀取所有人的紀錄。

樣本基本資料是實驗室共用資料，不按 owner 切割；一般成員仍可使用 sample registry、alias 與 L2/L3 readiness 查詢。查詢依舊是即時執行、不進佇列，但查詢結果會先套用上述可見性規則。

啟用任一 owner/member key 或 `MCP_AUTH_REQUIRED=true` 後，Tailscale 對外的 `/api/*` 紀錄端點與 `/results/*` 下載也必須帶相同的 Bearer key：

```bash
curl -H 'Authorization: Bearer epk_...' \
  'http://<tailscale-host>:8000/api/history?limit=20'
```

`/api/chat` 與 `/api/dashboard*` 僅限 admin。`/health`、`/api/backend` 與靜態入口頁可公開，但公開頁不等於可以匿名取得紀錄；用瀏覽器直接開啟 report URL 時若無法附加 Authorization header，請改用支援 Bearer header 的 MCP client 或 HTTP client 下載。

既有 L1 cache 在升級時必須由管理員執行一次（可重複執行）：

```bash
python scripts/29_migrate_l1_cache_owner.py
```

舊 cache row 會標為 `legacy:unattributed`，只供 admin 使用；舊的 `analysis_history` 若沒有 owner，同樣不會出現在一般成員結果中。這是刻意的 fail-closed 行為，不會猜測或自動重派舊紀錄的擁有者。

## 資料傳入：SFTP 收件容器

先呼叫 `bio_staging_info`：`sftp` 欄位會給你的 SFTP 帳號、主機與埠；管理員須先登記你的公鑰（見 [SFTP_INTAKE.md](SFTP_INTAKE.md)）。你登入後只看得到 `/upload`，那就是你自己的 staging 目錄。每次上傳建立獨立 `upload_id`：

```text
/upload/
└── <upload-id>/
    ├── MANIFEST.json
    └── <analysis-ready files>
```

允許的格式（都必須是已處理好的輸出）：

| `data_type` | `platform` | 至少需要 |
|---|---|---|
| `bulk_rnaseq` | `kallisto` | `abundance.tsv`（需有 `target_id`、`est_counts` 欄）或 `abundance.h5` |
| `bulk_rnaseq` | `salmon` | `quant.sf`（需有 `Name`、`NumReads` 欄） |
| `scrna` | `cellranger` | `filtered_feature_bc_matrix.h5` |
| `visium` | `10x_visium` | filtered matrix（`.h5` 或 `matrix.mtx.gz`）+ `tissue_positions*` |
| `visium_hd` | `10x_visium_hd` | filtered matrix（`.h5` 或 `matrix.mtx.gz`）+ `tissue_positions*` |
| `proteomics` | `maxquant` | `proteinGroups.txt`（需有 `Protein IDs` 欄） |
| `multiome` | `cellranger_arc` | `filtered_feature_bc_matrix.h5` + `atac_fragments.tsv.gz` |
| `atac` | `cellranger_atac` | `fragments.tsv.gz` + （`peaks.bed` 或 `filtered_peak_bc_matrix.h5`） |
| `imaging` | `ndpi` | 至少一個 `.ndpi` |
| `imaging` | `tiff` | 至少一個 `.tif`／`.tiff`／`.btf` |
| `imaging` | `ome_tiff` | 至少一個 `.ome.tif`／`.ome.tiff` |

匯入只保存檔案並登記樣本；`multiome`、`atac`、`imaging` 目前沒有對應的自動分析工具。

驗證除了 SHA-256，還會檢查檔案內容：`.h5` 必須是 HDF5、影像必須是 TIFF／BigTIFF、`.gz` 必須是 gzip、空檔案一律拒絕。若用 `matrix.mtx.gz`，同資料夾必須有 `barcodes.tsv.gz` 與 `features.tsv.gz`（或 `genes.tsv.gz`），且矩陣的欄數、列數必須與兩者的行數一致——barcodes 順序與矩陣對不上時不會有任何錯誤訊息，所以在這裡擋下。

Manifest 範例（每個實際檔案都必須列出）：

```json
{
  "manifest_version": 1,
  "sample_id": "lab-sample-1",
  "project": "crc",
  "data_type": "bulk_rnaseq",
  "platform": "kallisto",
  "species": "human",
  "tissue": "colon",
  "files": [
    {"path": "sample-a/abundance.tsv", "sha256": "<64 lowercase hex>"}
  ]
}
```

先傳數據，最後才傳 manifest，避免把半套資料當成完成包：

```bash
# 在放有 upload/ 資料夾的目錄執行；<帳號>、<主機>、<埠> 來自 bio_staging_info 的 sftp 欄位
sftp -i ~/.ssh/id_ed25519 -P <埠> <帳號>@<主機>
sftp> mkdir /upload/<upload-id>
sftp> put -r ./upload/sample-a /upload/<upload-id>/sample-a    # 先傳數據
sftp> put ./upload/MANIFEST.json /upload/<upload-id>/MANIFEST.json   # 最後才傳 manifest
```

**從 macOS 傳檔**：Finder 或 `cp` 會夾帶 `._*` 與 `.DS_Store`，驗證會直接拒絕整包。傳檔前先排除（`COPYFILE_DISABLE=1` 並清掉這些檔案）：

```bash
export COPYFILE_DISABLE=1
find ./upload \( -name '._*' -o -name '.DS_Store' \) -delete
```

SFTP 容器沒有 shell，**不支援 rsync**（rsync 需要遠端 shell）。EP API key 只用於 MCP；SFTP 只認 ed25519（或 ecdsa）公鑰，與 API key 互不相通。

### 容量限制

| 項目 | 預設 | 環境變數 |
|---|---|---|
| 單次上傳 | 100 GB | `STAGING_MAX_GB_PER_UPLOAD` |
| 每位成員 staging 累計 | 200 GB | `STAGING_MAX_GB_PER_ACTOR` |
| 全碟剩餘空間警戒線 | 100 GB | `STAGING_MIN_FREE_GB` |

超過前兩項時，驗證在計算 checksum 之前就會拒絕，並說明是哪一項超限。剩餘空間低於警戒線時，驗證仍可進行，但暫停 promotion。先用 `bio_staging_info` 查看自己的已用量、剩餘額度與各 `upload_id` 的狀態（`has_manifest=false` 表示還在傳輸或忘了最後傳 MANIFEST）。這些是軟限制，由 EP 在驗證與提升時檢查，不是檔案系統配額。

上傳完成後先做無寫入驗證，再明確提升：

```json
{"tool":"bio_validate_staged_upload","arguments":{"upload_id":"<upload-id>"}}
{"tool":"bio_promote_staged_upload","arguments":{"upload_id":"<upload-id>"}}
```

提升成功後，EP 會把每個檔案的大小與 SHA-256 記入 `lab_exchange/manifests/<sample_id>.json`（寫入失敗會整個回滾到 staging），並更新 `docs/registry_snapshot.md`。這份紀錄可用 `scripts/verify_raw_integrity.py <樣本目錄> --manifest <該檔>` 驗證資料是否被改動。提升只放進 L3；L2（`silver/`）轉換不會自動執行，需請管理員處理，回應裡的 `l2_ready=false` 就是在提醒這件事。

驗證會拒絕 checksum 不符、未列檔案、未知格式、`..` 路徑、symlink、AppleDouble、其他使用者的 staging 與重複 `sample_id`。提升時先完整重驗，再以同檔案系統 rename 移入 L3；registry 寫入失敗時會搬回 staging。

## 伺服器資料目錄與預先佈建

Docker 把主機 `./lab_exchange` 整個掛載到 `/data/bio_db/lab_exchange`，使 staging 與 promoted L3 位於同一 mount。管理員可先 dry-run：

```bash
python scripts/provision_staging_user.py --user-id alice@example.org
python scripts/provision_staging_user.py --user-id alice@example.org --apply
```

`provision_staging_user.py` 只建立 EP actor directory，不建立 SFTP 帳號；成員的 SFTP 帳號、公鑰與 chroot 由 `scripts/provision_sftp_user.py` 佈建（見 [SFTP_INTAKE.md](SFTP_INTAKE.md)）。OS 層的隔離由 SFTP 容器負責（每位成員只看得到自己的 `/upload`），EP 本身在 validation/promotion 層仍強制 actor ownership。

Compose 以共用 named volume 上的 application lock 序列化 DuckDB server/worker 連線，避免多進程同時開啟檔案。實驗室使用人數或同時分析量增加後，應切換 `ER_DB_BACKEND=postgres`，以 PostgreSQL 作為生產佇列metadata後端。Windows 的單機 DuckDB 模式沒有 POSIX inter-process lock，不可用於這種多worker部署。

## 紀錄與保存（使用規範）

使用 EP 即表示同意以下紀錄；這是使用條件，不另設選項。

- **記錄什麼**：每次 MCP 工具呼叫的工具名稱、經遮蔽的參數、結果摘要（前 1000 字，圖片不計）、結果狀態與耗時；沙盒與外部登記的程式碼；分析結果與錯誤訊息。
- **不記錄什麼**：API key 本身（簽發金鑰的回應不存）、內部推理、二進位附件。憑證遮蔽依欄位名稱與常見格式，**無法保證擋住貼在文字裡的任意機密**，請勿把密碼、金鑰貼進對話或參數。
- **誰能讀**：只有 admin（`bio_tool_call_log`，每次讀取都寫入稽核）。其他成員只看得到自己的分析紀錄。
- **用途**：稽核、除錯，以及改善 EP（例如找出常被重寫的分析並升格為正式工具）。不會自動用於模型訓練。
- **保存**：工具呼叫紀錄預設保存 180 天（約半年）（`TOOL_CALL_LOG_RETENTION_DAYS`），逾期由排程清除；分析紀錄與結果檔不在此清除範圍。
- **登記分析時要附程式碼**：找不到適用工具而自行撰寫腳本時，完成後用 `bio_register_external_analysis_result` 登記，並以 `code` 或 `code_paths` 附上程式碼；沒有程式碼可附就用 `code_reason` 說明。非 admin 必須提供其中之一。

## 復原與稽核

- Worker 中斷：job 保留在 `analysis_jobs`；lease 到期後可由同類 CPU/GPU worker 重新領取，最多重試 3 次。
- 卡住：用 `bio_job_status` 看 heartbeat/worker 狀態；管理員再檢查 `docker compose logs analysis-worker-cpu analysis-worker-gpu`。
- 取消：先用 `bio_cancel_job`；不直接改 DB。
- 失敗提升：資料應留在 staging。若遇到極端的 DB/檔案系統雙重失敗，管理員依 `access_audit_log`、sample registry 與目錄實態對帳後再人工修復。
- Audit 只寫 actor、role、tool、target、outcome 與簡短原因，不寫 API key、manifest 內容或分析參數。

本次實作不會自動建立真實成員、不搬移現有研究資料，也不自動重啟正式服務。
