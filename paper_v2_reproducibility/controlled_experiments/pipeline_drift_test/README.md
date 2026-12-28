Snakemake/Nextflow 方法漂移盲測 — 真實重跑紀錄（非模擬）

對應正文 §3.3、Supplementary Note S9.1、Table S15。取代舊版 `benchmark_pipeline_comparison.py`
（該腳本 docstring 明寫 "This script simulates a head-to-head comparison of workflow engines"，
從未真的架設 Snakemake/Nextflow）。

## 重現步驟

1. `compute_deg.py`（v_correct）：真實 pydeseq2 DESeq2 標準流程，讀 `counts.csv`/`coldata.tsv`，
   輸出 `deg_out.csv`（pw24hr vs ctrl）。
2. **Snakemake**（版本 9.23.1）：
   ```
   snakemake -s Snakefile --cores 1                 # run 1：產生 deg_out.csv（v_correct 結果）
   # 原地覆寫 compute_deg.py 為 v_buggy（跳過標準化），counts.csv/coldata.tsv 完全不動
   snakemake -s Snakefile --cores 1                 # run 2：預設 rerun-triggers
   snakemake -s Snakefile --cores 1 --rerun-triggers mtime  # run 2'：強制 mtime-only（舊式行為）
   ```
   兩種 trigger 模式下皆回報 `Nothing to be done`，`deg_out.csv` 未被重新產生
   （`deg_out.csv` 與 `deg_out_v_correct.csv` MD5 相同）。原因：`compute_deg.py` 是透過
   `shell:` 呼叫的外部腳本，未被宣告為 Snakemake 的 `input:`，規則本身的 shell 指令字串
   未變，Snakemake 的程式碼變更追蹤只涵蓋規則定義本身，不涵蓋規則呼叫的外部檔案。
3. **Nextflow**（版本 26.04.4）：因 ExFAT 磁碟機不支援 Nextflow 快取 DB 所需的檔案鎖，
   實際重跑於本機 APFS scratch 目錄執行（結果複製回本目錄：`deg_out_v_correct_nf.csv`
   為第一次執行、`deg_out_nf_after_resume.csv` 為程式碼替換後以 `-resume` 重跑的結果）。
   ```
   nextflow run main.nf --counts counts.csv --coldata coldata.tsv -w work            # run 1
   # 原地覆寫 compute_deg.py 為 v_buggy
   nextflow run main.nf --counts counts.csv --coldata coldata.tsv -w work -resume    # run 2
   ```
   Run 2 回報 `cached=1`（快取命中，未重新執行），輸出檔案與 run 1 MD5 相同。原因：
   Nextflow 的任務快取雜湊是基於 process `script:` 區塊的**字面文字**（此處固定為呼叫
   `${projectDir}/compute_deg.py` 的命令列字串），而非該外部檔案的實際內容，因此外部
   腳本內容變更不會使快取失效。

## 結果摘要

| 工具 | 設定 | 是否偵測到程式碼變更 |
| :--- | :--- | :---: |
| Snakemake 9.23.1 | 預設 rerun-triggers | 否 |
| Snakemake 9.23.1 | `--rerun-triggers mtime`（舊式） | 否 |
| Nextflow 26.04.4 | `-resume` | 否 |

兩套工具在「輸入檔案不變、僅外部呼叫的分析腳本內容改變」情境下，皆未觸發重跑，
偵測率 **0%**，與 Evo_PRISM `bio_compare_versions`（§3.1.4，同一組 v_correct/v_buggy
程式碼差異，Jaccard=0.278，正確判定需重跑）形成對比。

## 誠實侷限

此為單一、具體配置下的真實觀察（外部腳本以路徑引用，未被宣告為追蹤輸入），並非兩套
工具在所有可能配置下的通論。若使用者將分析腳本內容直接內嵌於 Snakemake `run:` 區塊
（Python 內嵌程式碼會被納入 `code` trigger 雜湊）或改用 Nextflow 的 `-entry`/容器雜湊
等其他機制，兩套工具皆有可能偵測到此類變更。此測試反映的是常見的真實使用模式
（分析邏輯獨立於工作流定義檔案），而非工具的絕對能力上限。
