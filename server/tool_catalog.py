"""Tool Catalog —— MCP 與 Web UI 兩端 tool schema/dispatch 的單一真相來源。

2026-07-24 架構審查後建立（候選 1+3）：`server/bio_memory_server.py`（MCP 端）與
`server/agent.py`（Web UI 端）原本各自手刻 tool schema 與 dispatch，已經漂移
（Web UI 只有 21/44 個工具、descriptions 內容也各自不同）。本模組把 description、
JSON Schema、handler 對應關係收斂成一份，兩端都從這裡生成，不再各自維護。

每個工具恰好用兩種呼叫方式之一：
- **delegate**（`module`+`func`）：業務邏輯在獨立的 sync 函式（`agent*.py`），MCP 端用
  `asyncio.to_thread(fn, args)` 呼叫，Web UI 端直接同步呼叫，兩端共用同一份實作。
- **mcp_handler**：業務邏輯內嵌在 `bio_memory_server.py` 的 async handler 裡（無獨立
  sync 函式可 import）。Web UI 端用 `asyncio.run(handler(args))` 橋接既有 async handler，
  不搬動任何邏輯、不重複實作（sp-brainstorming 決策 7-A）。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from server.identity import Role


@dataclass(frozen=True)
class ToolSpec:
    description: str
    json_schema: dict
    dangerous: bool = False
    rate_limited: bool = False
    module: Optional[str] = None
    func: Optional[str] = None
    mcp_handler: Optional[str] = None
    required_role: Role = Role.VIEWER
    queueable: bool = False
    resource_class: str = "cpu"

    def __post_init__(self) -> None:
        has_delegate = self.module is not None and self.func is not None
        has_mcp_handler = self.mcp_handler is not None
        if has_delegate == has_mcp_handler:
            raise ValueError(
                "ToolSpec 必須恰好指定 (module+func) 或 mcp_handler 其中一種呼叫方式"
            )
        if self.dangerous and self.queueable:
            raise ValueError("Dangerous tools must never be queueable")


TOOL_CATALOG: dict[str, "ToolSpec"] = {
    'bio_decision_status': ToolSpec(
        description='查詢已上線 EP 決策入口、規則模式、已選模型 identity 與自己的技術記錄數。native_model_enabled=false 代表尚未啟動模型推論。',
        json_schema={'type': 'object', 'additionalProperties': False, 'properties': {}, 'required': []},
        module="server.decision_advisor", func='status',
    ),
    'bio_decision_assess': ToolSpec(
        description='開始分析或重用前，根據目前使用者可讀的 EP 完成歷史取得有來源 hash 的決策建議與下一個查證工具；缺少 producer/version/parent 時不宣稱可重用。只讀 metadata，不執行分析；shadow 模式會由本機 Clef 評分並保存比較，規則仍為主要建議。decision_id 可交給 bio_decision_feedback 記錄採用結果。',
        json_schema={'type': 'object', 'additionalProperties': False, 'properties': {'sample_id': {'type': 'string', 'minLength': 1, 'maxLength': 128}, 'analysis_type': {'type': 'string', 'minLength': 1, 'maxLength': 128}, 'goal': {'type': 'string', 'maxLength': 2048}, 'task_id': {'type': 'string', 'maxLength': 128}, 'artifact_kind': {'type': 'string', 'enum': ['excel', 'figure', 'text', 'code_selection']}, 'task_mode': {'type': 'string', 'enum': ['retrieve', 'create', 'modify']}, 'output_format': {'type': 'string', 'enum': ['xlsx', 'svg', 'png', 'pdf', 'md', 'txt', 'json']}}, 'required': ['sample_id', 'analysis_type']},
        module="server.decision_advisor", func='assess',
    ),
    'bio_decision_feedback': ToolSpec(
        description='記錄自己一筆 decision_id 的實際採用與驗收結果。receipt_ref 僅保存 hash；不視為獨立 gold，不自動授予訓練權，同筆結果不可覆寫。',
        json_schema={'type': 'object', 'additionalProperties': False, 'properties': {'decision_id': {'type': 'string', 'maxLength': 128}, 'adoption': {'type': 'string', 'enum': ['ADOPTED', 'REJECTED', 'MODIFIED', 'NEEDS_EVIDENCE']}, 'acceptance': {'type': ['boolean', 'null']}, 'receipt_ref': {'type': 'string', 'maxLength': 512}}, 'required': ['decision_id', 'adoption', 'receipt_ref']},
        module="server.decision_advisor", func='feedback',
    ),
    'bio_decision_control': ToolSpec(
        description='Admin 決策入口控制：off 停用建議、rules 啟用規則建議、select 登記替換模型 identity。expected_revision 必須符合目前版本。模型替換需新 epoch／新任務；登記本身不載入或推論模型。',
        json_schema={'type': 'object', 'additionalProperties': False, 'properties': {'action': {'type': 'string', 'enum': ['off', 'rules', 'shadow', 'select']}, 'expected_revision': {'type': 'integer', 'minimum': 0}, 'selection': {'type': 'object', 'additionalProperties': False, 'properties': {'epoch': {'type': 'string', 'maxLength': 128}, 'identity': {'type': 'object', 'additionalProperties': False, 'properties': {'model': {'type': 'string', 'maxLength': 128}, 'revision': {'type': 'string', 'maxLength': 128}, 'checkpoint': {'type': 'string', 'maxLength': 128}, 'template': {'type': 'string', 'maxLength': 128}, 'runtime': {'type': 'string', 'maxLength': 128}, 'adapter_version': {'type': 'string', 'maxLength': 128}}, 'required': ['model', 'revision', 'checkpoint', 'template', 'runtime', 'adapter_version']}}, 'required': ['epoch', 'identity']}}, 'required': ['action', 'expected_revision']},
        module="server.decision_advisor", func='control',
        required_role=Role.ADMIN,
    ),
    "bio_get_analysis_workflow": ToolSpec(
        description=(
            "取得 Evo-PRISM 主要分析流程圖與輸出檔案指南。"
            "使用者詢問 EP 能做哪些分析、分析順序、會產生哪些資料檔／圖檔，"
            "或要求顯示流程圖時使用。domain 可選 overview、bulk、spatial、"
            "single_cell、mcseg；method 可選 15 個核心分析工具並回傳該方法的獨立流程圖。"
            "language 可選 zh-Hant 或 en；英文版需指定 method。指定 method 時優先於 domain。"
            "回傳文字說明、可由 bio_get_figure 取回的流程圖片，"
            "以及 EP 主機真實結果圖檔連結。唯讀、不需 embedding server；"
            "指南只連結、不複製研究圖檔。"
        ),
        json_schema={
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "enum": ["overview", "bulk", "spatial", "single_cell", "mcseg"],
                    "default": "overview",
                    "description": "要查看的流程領域；省略時回傳總覽。",
                },
                "method": {
                    "type": "string",
                    "enum": [
                        "bio_run_bulk_eda",
                        "bio_run_deg",
                        "bio_run_heatmaps",
                        "bio_run_enrichment",
                        "bio_run_spatial_eda",
                        "bio_compute_spatial_nn_distance",
                        "bio_run_sc_clustering",
                        "bio_get_marker_genes",
                        "bio_run_celltypist",
                        "bio_run_geneset_score",
                        "bio_run_mcseg_roi",
                        "bio_run_mcseg_fullslide",
                        "bio_run_mcseg_merge",
                        "bio_run_mcseg_qc",
                        "bio_compute_crc_metrics",
                    ],
                    "description": "要查看的個別分析方法；指定時優先於 domain。",
                },
                "language": {
                    "type": "string",
                    "enum": ["zh-Hant", "en"],
                    "default": "zh-Hant",
                    "description": "圖文語言；en 目前需搭配 method 使用。",
                },
            },
            "required": [],
        },
        module="analysis.workflow_guide",
        func="get_analysis_workflow",
    ),
    "bio_manage_api_key": ToolSpec(
        description=(
            "Admin-only API key lifecycle: issue returns a new plaintext key exactly once; "
            "list never returns hashes or secrets; revoke uses the displayed prefix."
        ),
        json_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["issue", "list", "revoke"]},
                "user_id": {"type": "string"},
                "role": {"type": "string", "enum": ["viewer", "analyst", "admin"]},
                "key_prefix": {"type": "string"},
            },
            "required": ["action"],
        },
        mcp_handler="_handle_bio_manage_api_key",
        required_role=Role.ADMIN,
    ),
    "bio_tool_call_log": ToolSpec(
        description=(
            "Admin-only: read the tool call log (who called which tool, redacted arguments, "
            "short result preview, outcome, duration). Filter by user_id and tool_name; "
            "limit is capped at 200. Reading is itself audited."
        ),
        json_schema={
            "type": "object",
            "properties": {
                "user_id": {"type": "string"},
                "tool_name": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
            },
            "required": [],
        },
        mcp_handler="_handle_bio_tool_call_log",
        required_role=Role.ADMIN,
    ),
    "bio_staging_info": ToolSpec(
        description="Return the authenticated analyst's staging directory and manifest workflow.",
        json_schema={"type": "object", "properties": {}, "required": []},
        mcp_handler="_handle_bio_staging_info",
        required_role=Role.ANALYST,
    ),
    "bio_validate_staged_upload": ToolSpec(
        description=(
            "Validate an owned SFTP/rsync staging upload without moving it: manifest, SHA-256, "
            "layout, path safety, symlinks, ownership and duplicate sample checks."
        ),
        json_schema={
            "type": "object",
            "properties": {"upload_id": {"type": "string"}},
            "required": ["upload_id"],
        },
        mcp_handler="_handle_bio_validate_staged_upload",
        required_role=Role.ANALYST,
    ),
    "bio_promote_staged_upload": ToolSpec(
        description=(
            "Revalidate an owned upload, atomically move it into immutable L3 intake, and register "
            "the sample. No FASTQ preprocessing or NDPI conversion is performed."
        ),
        json_schema={
            "type": "object",
            "properties": {"upload_id": {"type": "string"}},
            "required": ["upload_id"],
        },
        mcp_handler="_handle_bio_promote_staged_upload",
        required_role=Role.ANALYST,
    ),
    "bio_submit_sandbox": ToolSpec(
        description="提交成員 Python 程式碼至主機 CPU 沙盒佇列；僅分析員以上，資源與資料路徑由伺服器決定。",
        json_schema={"type": "object", "additionalProperties": False, "properties": {
            "code": {"type": "string", "minLength": 1, "maxLength": 262144},
            "description": {"type": "string", "minLength": 1, "maxLength": 2048},
            "sample_id": {"type": "string", "minLength": 1, "maxLength": 128},
        }, "required": ["code", "description", "sample_id"]},
        mcp_handler="_handle_bio_submit_sandbox", required_role=Role.ANALYST,
    ),
    "bio_run_sandbox": ToolSpec(
        description="佇列內部的成員沙盒執行入口；請使用 bio_submit_sandbox。",
        json_schema={"type": "object", "properties": {
            "code": {"type": "string"}, "description": {"type": "string"},
            "sample_id": {"type": "string"},
        }, "required": ["code", "description", "sample_id"]},
        module="sandbox.service", func="execute_queued", required_role=Role.ANALYST,
        queueable=True, resource_class="sandbox",
    ),
    "bio_submit_analysis": ToolSpec(
        description=(
            "將重量分析工具送入耐久佇列。查詢工具不可排隊；"
            "requested_by 一律由通過驗證的身分覆寫。"
        ),
        json_schema={
            "type": "object",
            "properties": {
                "tool_name": {"type": "string", "description": "要執行的 queueable 工具名稱。"},
                "arguments": {"type": "object", "description": "傳給目標工具的參數。"},
                "priority": {
                    "type": "integer",
                    "description": "優先度；只有 admin 可設定，其他角色固定為 0。",
                    "default": 0,
                },
                "max_retries": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 3,
                    "default": 1,
                },
            },
            "required": ["tool_name", "arguments"],
        },
        mcp_handler="_handle_bio_submit_analysis",
        required_role=Role.ANALYST,
    ),
    "bio_job_status": ToolSpec(
        description="查詢自己的分析佇列工作狀態；admin 可查詢所有人。",
        json_schema={
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
        mcp_handler="_handle_bio_job_status",
        required_role=Role.ANALYST,
    ),
    "bio_list_jobs": ToolSpec(
        description="列出自己的分析佇列工作；admin 可列出所有人。",
        json_schema={
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "limit": {"type": "integer", "default": 100, "minimum": 1, "maximum": 500},
            },
            "required": [],
        },
        mcp_handler="_handle_bio_list_jobs",
        required_role=Role.ANALYST,
    ),
    "bio_cancel_job": ToolSpec(
        description="取消自己排隊中的工作，或對執行中工作發出協作式取消請求。",
        json_schema={
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
        mcp_handler="_handle_bio_cancel_job",
        required_role=Role.ANALYST,
    ),
    "bio_artifact_search": ToolSpec(
        description="搜尋 ENGRAM 分析產出（圖、CSV、報告）— RRF hybrid（exact subtype + HNSW cosine）。"
                "回傳 artifact 列表含 score、file_path、artifact_subtype、analysis_id；不含檔案內容。"
                "需要 embedding server 在線（port 8081）；artifact_subtype 提供時走 Layer 1 + Layer 2 融合。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "自然語言查詢，例如「腫瘤微環境細胞密度圖」。",
                            },
                            "n": {
                                "type": "integer",
                                "description": "回傳筆數上限（預設 5）。",
                                "default": 5,
                            },
                            "threshold": {
                                "type": "number",
                                "description": "RRF 分數門檻（預設 0.01；範圍約 0.008–0.033）。",
                                "default": 0.01,
                            },
                            "artifact_subtype": {
                                "type": "string",
                                "description": "限定 subtype（Layer 1 exact match），例如 gene_spatial_map | qc_stats。",
                            },
                            "sample_id": {
                                "type": "string",
                                "description": "限定樣本 ID（可選，透過 JOIN analysis_history 過濾）。",
                            },
                        },
                        "required": ["query"],
                    },
        rate_limited=True,
        mcp_handler="_handle_bio_artifact_search",
    ),
    "bio_artifact_summary": ToolSpec(
        description="回傳指定樣本的 ENGRAM artifact 概覽（0 token，純 SQL）。"
                "顯示總執行次數、總 artifact 數、各 subtype 分佈、最新一次執行資訊。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，例如 crc_official_v4。",
                            },
                        },
                        "required": ["sample_id"],
                    },
        mcp_handler="_handle_bio_artifact_summary",
    ),
    "bio_cascade_impact": ToolSpec(
        description="從某個分析出發，找出所有依賴它的下游分析（artifact lineage 反向走訪）。"
                "補充 bio_impact：bio_impact 回答「哪些分析用了舊工具」，"
                "bio_cascade_impact 回答「哪些下游分析依賴這個分析的產物、需要連帶重跑」。"
                "走訪 artifact_relations（derived_from 邊），深度上限 20 防環。"
                "典型場景：bulk_eda 重跑後，找出依賴它的 bulk_deg 與 bulk_enrichment。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "analysis_id": {
                                "type": "string",
                                "description": "起始分析的 UUID，例如 bio_history_check / bio_history_lookup 查到的 analysis_id。",
                            },
                        },
                        "required": ["analysis_id"],
                    },
        mcp_handler="_handle_bio_cascade_impact",
    ),
    "bio_check_l2_sufficiency": ToolSpec(
        description="確認樣本的 L2 Parquet 是否已就緒（l2_ready = true）。"
                "在執行 bio_run_spatial_eda 之前必須先呼叫；l2_ready=false 時回傳需要執行的轉換命令。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，例如 crc_official_v4。",
                            },
                        },
                        "required": ["sample_id"],
                    },
        module="server.agent_spatial",
        func="_exec_bio_check_l2_sufficiency",
    ),
    "bio_compare_versions": ToolSpec(
        description="跨版本分析結果比對。工具從 vA 升到 vB 後，自動並排比較兩版的分析結果，"
                "回答「哪些樣本的結果真的改變了、需要重跑？」。"
                "補充 bio_impact（影響面）的量化依據：Jaccard/Spearman/Procrustes + verdict 決策表。"
                "Layer 0 顯示 source_hash 與 change_reason；"
                "Layer 1 找可比較分析對（含去重防笛卡兒積）；"
                "Layer 2 依 analysis_type 比對（DEG Jaccard/Spearman、enrichment Jaccard、EDA QC/PCA）；"
                "Layer 3 輸出 Agent 可直接使用的探索建議。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "tool_name": {
                                "type": "string",
                                "description": "要比對的工具名稱，例如 bio_run_deg。",
                            },
                            "version_a": {
                                "type": "string",
                                "description": "舊版本號，例如 1.0.0。",
                            },
                            "version_b": {
                                "type": "string",
                                "description": "新版本號，例如 1.1.0。",
                            },
                            "sample_id": {
                                "type": "string",
                                "description": "指定樣本 ID；不填則比對所有有記錄的樣本。",
                            },
                            "analysis_type": {
                                "type": "string",
                                "description": "進一步篩選 analysis_type（如 bulk_deg）；不填則不限。",
                            },
                        },
                        "required": ["tool_name", "version_a", "version_b"],
                    },
        mcp_handler="_handle_bio_compare_versions",
    ),
    "bio_compute_crc_metrics": ToolSpec(
        description="計算 MCseg 分割品質指標（CRC RNA metrics）：\n"
                "  FTC  — Tissue Capture Fraction（in-tissue bins 落在遮罩內的比例）\n"
                "  UMI Density — 中位 UMI/µm²（按細胞遮罩面積正規化）\n"
                "  NED  — Neighbor Expression Divergence（Hellinger）邊界銳利度\n"
                "  C1   — 譜系互斥共表達率（生物不可能基因對）\n"
                "  ENACT Precision — 可選，需提供 gt_centroids_csv\n\n"
                "輸入：bio_run_mcseg_roi 已執行完畢的 ROI 目錄\n"
                "（segmentation_masks.npy + cellpose_cells.h5ad + crop_meta.json）。\n"
                "結果寫入 analysis_history(crc_metrics) 並輸出 Markdown 報告。\n"
                "耗時約 1–5 分鐘（CPU only，不需 GPU）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，需已登記於 sample_registry。",
                            },
                            "roi_name": {
                                "type": "string",
                                "description": "ROI 名稱，對應 bio_run_mcseg_roi 使用的 roi_name。",
                            },
                            "roi_dir": {
                                "type": "string",
                                "description": "ROI 輸出目錄的絕對路徑。省略則自動推算 MCSEG_RESULTS_ROOT/<sample_id>/roi/<roi_name>。",
                            },
                            "roi_x": {
                                "type": "integer",
                                "description": "ROI 左上角 X (virtual_fullres px)。省略則從 crop_meta.json 讀取。",
                            },
                            "roi_y": {
                                "type": "integer",
                                "description": "ROI 左上角 Y (virtual_fullres px)。",
                            },
                            "roi_w": {
                                "type": "integer",
                                "description": "ROI 寬度 (virtual_fullres px)，預設 1500。",
                                "default": 1500,
                            },
                            "roi_h": {
                                "type": "integer",
                                "description": "ROI 高度 (virtual_fullres px)，預設 1500。",
                                "default": 1500,
                            },
                            "tp_parquet_path": {
                                "type": "string",
                                "description": "tissue_positions.parquet 路徑。省略則從 sample_registry.l3_path 自動解析。",
                            },
                            "impossible_pairs": {
                                "type": "array",
                                "description": "譜系互斥基因對清單，格式 [[geneA, geneB], ...]。省略則使用 CRC 預設（EPCAM/CD3E 等 4 對）。",
                                "items": {"type": "array", "items": {"type": "string"}},
                            },
                            "enact_gt_csv": {
                                "type": "string",
                                "description": "ENACT 專家標注質心 CSV 路徑（x_centroid, y_centroid 欄位）。提供則額外計算 GT Precision。",
                            },
                            "n_hvgs": {
                                "type": "integer",
                                "description": "NED 計算用的 HVG 數目，預設 1000。",
                                "default": 1000,
                            },
                            "requested_by": {
                                "type": "string",
                                "default": "mcp_client",
                            },
                        },
                        "required": ["sample_id", "roi_name"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_compute_crc_metrics",
    ),
    "bio_compute_spatial_nn_distance": ToolSpec(
        description="任意兩群細胞的空間最近鄰距離（cKDTree），適用任何有 obsm['spatial'] "
                "的 AnnData h5ad。source_filter/target_filter 各自指定 obs 欄位+值來"
                "篩出兩群細胞。**強烈建議**在 h5ad 橫跨多個 capture area/切片時指定 "
                "group_by（例如 sample），否則會算出跨切片、沒有物理意義的距離。\n"
                "耗時數秒（CPU only，cKDTree）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID，需已登記於 sample_registry。"},
                            "h5ad_path": {"type": "string", "description": "輸入 AnnData 絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "source_filter": {
                                "type": "object",
                                "description": "來源細胞篩選，例如 {\"obs_column\": \"cell_type\", \"values\": [\"Fibroblast (Saa3+)\"]}。",
                                "properties": {
                                    "obs_column": {"type": "string"},
                                    "values": {"type": "array", "items": {"type": "string"}},
                                },
                                "required": ["obs_column", "values"],
                            },
                            "target_filter": {
                                "type": "object",
                                "description": "目標細胞篩選，格式同 source_filter。",
                                "properties": {
                                    "obs_column": {"type": "string"},
                                    "values": {"type": "array", "items": {"type": "string"}},
                                },
                                "required": ["obs_column", "values"],
                            },
                            "out_dir": {"type": "string", "description": "輸出目錄絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "group_by": {"type": "string", "description": "強烈建議：依此 obs 欄位分組獨立計算距離（例如 sample）。"},
                            "spatial_key": {"type": "string", "default": "spatial", "description": "adata.obsm 裡座標欄位名稱。"},
                            "distance_scale": {
                                "type": "number", "default": 1.0,
                                "description": "距離換算係數（obsm['spatial'] 常常是像素，不是物理單位）。例如像素→µm 比例，可從 adata.obs 的 centroid_x_um / centroid_x_px 中位數算出。",
                            },
                            "distance_unit": {"type": "string", "description": "distance_scale 換算後的單位標籤（例如 \"µm\"），純粹顯示用。"},
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "h5ad_path", "source_filter", "target_filter", "out_dir"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_compute_spatial_nn_distance",
    ),
    "bio_compute_neighborhood_enrichment": ToolSpec(
        description="Squidpy 鄰域富集（permutation z-score）：先依明確指定的 graph 規格建空間鄰域圖，"
                "再對 obs 的類別欄位算 cluster×cluster 的 zscore 與 count。輸出長表、鄰域圖摘要、"
                "熱圖與完整 provenance（squidpy 版本、seed、n_perms、類別順序、各類細胞數、"
                "孤立細胞數、輸入內容 SHA256）。\n"
                "⚠️ z-score 不是 p-value（未做多重比較校正），鄰近富集也不是細胞通訊或因果證據。\n"
                "**h5ad 橫跨多個 capture area／切片時必須指定 library_key**，否則會建出跨切片、"
                "沒有物理意義的邊——實測康育 VisiumHD 兩個 capture area 共用同一個座標系，"
                "不宣告 library 時 6000 細胞就產生 424 條跨切片邊。工具會強制要求明確宣告並"
                "驗證跨 library 邊為 0。graph 沒有預設值（鄰域定義直接決定結果）。\n"
                "耗時依細胞數與 n_perms 而定（CPU only）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID，需已登記於 sample_registry。"},
                            "h5ad_path": {"type": "string", "description": "輸入 AnnData 絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "cluster_key": {"type": "string", "description": "obs 的類別欄位（例如 cell_type／leiden）。不可有缺值，未標註細胞會被拒絕而非靜默丟棄。"},
                            "out_dir": {"type": "string", "description": "輸出目錄絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "graph": {
                                "type": "object",
                                "description": "鄰域圖規格，無預設值。{\"mode\":\"knn\",\"n_neighs\":6}、{\"mode\":\"radius\",\"radius\":30}（單位同 obsm[spatial_key]）或 {\"mode\":\"delaunay\"}。",
                                "properties": {
                                    "mode": {"type": "string", "enum": ["knn", "radius", "delaunay"]},
                                    "n_neighs": {"type": "integer", "minimum": 1},
                                    "radius": {"type": "number", "exclusiveMinimum": 0},
                                },
                                "required": ["mode"],
                            },
                            "library_key": {"type": "string", "description": "分隔 capture area／切片的 obs 欄位（例如 sample）。邊只建在同一 library 內。"},
                            "single_library_confirmed": {"type": "boolean", "default": False, "description": "確認此檔只含單一 library 時才傳 true；未指定 library_key 又未確認會被拒絕。"},
                            "n_perms": {"type": "integer", "default": 1000, "minimum": 1, "description": "permutation 次數。"},
                            "seed": {"type": "integer", "default": 0, "description": "固定 seed 以便重現；squidpy 1.8.4 起改用 rng，數值不跨版本重現。"},
                            "spatial_key": {"type": "string", "default": "spatial", "description": "adata.obsm 裡座標欄位名稱。"},
                            "coordinate_unit": {"type": "string", "description": "座標單位標籤（例如 \"pixel\"／\"µm\"）；只記錄不換算。mcseg h5ad 通常是像素。"},
                            "cell_filter": {
                                "type": "object",
                                "description": "可選的細胞子集，例如 {\"obs_column\":\"sample\",\"values\":[\"S1\"]}。",
                                "properties": {
                                    "obs_column": {"type": "string"},
                                    "values": {"type": "array", "items": {"type": "string"}},
                                },
                                "required": ["obs_column", "values"],
                            },
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "h5ad_path", "cluster_key", "out_dir", "graph"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_compute_neighborhood_enrichment",
    ),
    "bio_convert_ndpi_to_tiff": ToolSpec(
        description="將 Hamamatsu .ndpi 全片掃描影像轉換為 tile 化、金字塔結構的 BigTIFF，"
                "供 bio_run_mcseg_fullslide / bio_run_mcseg_roi / Loupe Browser 讀取。\n"
                "優先使用 libvips（快、低記憶體）；系統無 libvips 時降級用專案內建的 "
                "Bio-Formats bfconvert。輸出預設與輸入同資料夾、同檔名換副檔名，"
                "維持既有 L3 原地轉檔慣例，下游工具不需另外指定路徑。\n"
                "耗時視檔案大小而定（GB 級 NDPI 約數分鐘）。結果寫入 "
                "analysis_history(image_format_conversion)，並更新 sample_registry.notes。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，需已登記於 sample_registry。",
                            },
                            "input_ndpi": {
                                "type": "string",
                                "description": "輸入 .ndpi 檔案的絕對路徑。",
                            },
                            "output_tiff": {
                                "type": "string",
                                "description": "輸出 .tiff 路徑（省略則沿用輸入路徑、換副檔名為 .tiff）。",
                            },
                            "compression": {
                                "type": "string",
                                "description": "壓縮格式：jpeg / lzw / deflate / none（預設 jpeg）。",
                                "default": "jpeg",
                            },
                            "quality": {
                                "type": "integer",
                                "description": "JPEG 壓縮品質 1-100（預設 85，僅 compression=jpeg 時生效）。",
                                "default": 85,
                            },
                            "tile_size": {
                                "type": "integer",
                                "description": "Tile 瓦片大小 px（預設 256）。",
                                "default": 256,
                            },
                        },
                        "required": ["sample_id", "input_ndpi"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_convert_ndpi_to_tiff",
    ),
    "bio_execute_code": ToolSpec(
        description="沙盒執行動態生成的 Python 程式碼（用於非標準分析）。"
                "只允許白名單 import（duckdb 除外，pandas/numpy/scipy/anndata/scanpy 等）。"
                "禁止 os.system, subprocess, open(), eval, exec, glob.glob 等危險操作。"
                "timeout 預設 60 秒，最大 300 秒；rate-limited。"
                "⚠️ 高權限工具：預設**不對外暴露**。必須設定 env `MCP_ENABLE_DANGEROUS_TOOLS=true` 才會出現在 tools/list；"
                "同時建議搭配 `MCP_AUTH_TOKEN` 與 `MCP_BIND_HOST=127.0.0.1`。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "code": {
                                "type": "string",
                                "description": "要執行的 Python 程式碼。",
                            },
                            "description": {
                                "type": "string",
                                "description": "此程式碼的分析目的（用於 analysis_history 記錄）。",
                            },
                            "timeout": {
                                "type": "integer",
                                "description": "執行超時秒數（預設 60，最大 300）。",
                                "default": 60,
                            },
                        },
                        "required": ["code", "description"],
                    },
        dangerous=True,
        rate_limited=True,
        module="server.agent_history",
        func="_exec_bio_execute_code",
    ),
    "bio_export_loupe": ToolSpec(
        description="匯出 MCseg ROI 分割結果為 Loupe Browser 格式。"
                "必定產出：cells.geojson（細胞多邊形 + 標注）+ cell_metadata.csv。"
                "若已安裝 loupepy + 10x loupe_converter 則額外產出 .cloupe 檔案。"
                "需先完成 bio_run_mcseg_roi。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID"},
                            "roi_name": {"type": "string", "description": "ROI 名稱"},
                            "pixel_size_um": {
                                "type": "number",
                                "description": "像素物理尺寸（µm/px，預設 0.2737）",
                            },
                            "roi_dir": {"type": "string", "description": "ROI 目錄（省略則自動解析）"},
                        },
                        "required": ["sample_id", "roi_name"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_export_loupe",
    ),
    "bio_failure_summary": ToolSpec(
        description="PM1 診斷彙整工具（EvolveMem Phase 13）。\n"
                "聚合 analysis_history.failure_diagnosis 欄位，統計各失敗類型的數量分佈，\n"
                "供 Agent 自我診斷並引導 HELIX 重構決策。\n"
                "failure type: cache_miss_semantic | wrong_tool_version | insufficient_context | "
                "L3_not_ready | hallucination | success\n"
                "可選擇按 sample_id、analysis_type 或時間範圍過濾。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "限定特定樣本，留空則統計所有樣本。",
                            },
                            "analysis_type": {
                                "type": "string",
                                "description": "限定分析類型（如 bulk_eda / eda_report / bulk_deg），留空則全部。",
                            },
                            "since_days": {
                                "type": "integer",
                                "description": "只計算最近 N 天的記錄，預設 30。",
                                "default": 30,
                            },
                            "top_n": {
                                "type": "integer",
                                "description": "回傳最頻繁失敗的前 N 個 detail 樣本，預設 5。",
                                "default": 5,
                            },
                        },
                        "required": [],
                    },
        mcp_handler="_handle_bio_failure_summary",
    ),
    "bio_crop_figure_roi": ToolSpec(
        description="對超過 inline 上限的大圖切【原生解析度】ROI。"
                "把整張縮小交付沒有用——客戶端會把長邊降到約 1568 px，"
                "1 px 的標註細線（細胞輪廓等）會整條消失，看起來只剩底圖。"
                "用法兩步：先 mode='overview' 取導航總覽（疊標號格線，並列出標註墨水最密的格），"
                "再 mode='tile' + tile_label（如 C4）取該格原生影像判讀；"
                "mode='auto' 則直接給墨水最密的那格。"
                "本工具只看像素、不懂解剖學——要依生物身分選 ROI 請用產圖層的對應腳本。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "artifact_id": {
                                "type": "string",
                                "description": "目標圖的 artifact UUID（由 bio_artifact_search 或 bio_deliver_results 取得）。",
                            },
                            "mode": {
                                "type": "string",
                                "enum": ["overview", "tile", "auto"],
                                "default": "overview",
                                "description": "overview=導航總覽；tile=取指定格；auto=取墨水最密的格。",
                            },
                            "tile_label": {
                                "type": "string",
                                "description": "mode='tile' 時指定格號，例如 C4（欄用字母、列用數字）。",
                            },
                            "tile": {
                                "type": "integer",
                                "default": 1568,
                                "description": "格子邊長（原圖像素）。預設 1568 對齊客戶端長邊上限，該格幾乎 1:1 呈現。",
                            },
                            "top_n": {
                                "type": "integer",
                                "default": 5,
                                "description": "overview 模式列出幾個墨水最密的格（預設 5）。",
                            },
                        },
                        "required": ["artifact_id"],
                    },
        mcp_handler="_handle_bio_crop_figure_roi",
    ),
    "bio_find_figure": ToolSpec(
        description="依 sample_id / tool_name / alt 關鍵字查已索引的 figure_id。"
                "0 token，純 SQL（不打 embedding server）。要看某張圖前先呼叫這個工具拿 "
                "figure_id，再用 bio_get_figure 索取——不要為了找一張圖重新盤點或重讀整份報告全文 "
                "（bio_sample_list → bio_history_lookup → bio_artifact_summary → bio_read_report 那一串）。"
                "只涵蓋已經產生過、走過 MCP 文字出口的圖；查無結果代表尚未產生過該圖，或已超過 "
                "TTL（14 天）被清理。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "限定特定樣本，留空則不限。",
                            },
                            "tool_name": {
                                "type": "string",
                                "description": "限定產生該圖的工具名稱（如 bio_run_spatial_eda），留空則不限。",
                            },
                            "query": {
                                "type": "string",
                                "description": "在圖片 alt 文字中做子字串比對（大小寫不敏感），留空則不限。",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "回傳筆數上限（預設 20）。",
                                "default": 20,
                            },
                        },
                        "required": [],
                    },
        mcp_handler="_handle_bio_find_figure",
    ),
    "bio_find_tool": ToolSpec(
        description="語意搜尋既有可重用的分析函數（tool discovery）。"
                "寫 bio_execute_code 前務必先呼叫：描述分析意圖，回傳最相關的既有函數 "
                "+ 簽名 + import 方式。命中就 import 重用，勿從零重寫。"
                "本地 embedding + HNSW，0 LLM token；全 miss 才需自行撰寫。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "要做的分析意圖（自然語言）。",
                            },
                            "n": {
                                "type": "integer",
                                "description": "回傳候選數上限（預設 5）。",
                                "default": 5,
                            },
                        },
                        "required": ["query"],
                    },
        rate_limited=True,
        module="server.agent_history",
        func="_exec_bio_find_tool",
    ),
    "bio_get_artifact": ToolSpec(
        description="取得單一分析數據檔，回傳 metadata + artifact:// ResourceLink + 文字檔預覽。"
                "server_local_path 只供主機診斷，不可當作遠端附件交付成功。"
                "用於：使用者想下載/取得分析產出的 csv/parquet/報告等數據檔。"
                "artifact_id 由 bio_artifact_search 取得。"
                "（支援 resources 的 client 可改用 resources/read artifact://<id> 直接取回內容。）",
        json_schema={
                        "type": "object",
                        "properties": {
                            "artifact_id": {
                                "type": "string",
                                "description": "artifact 的 UUID（來自 bio_artifact_search）。",
                            },
                            "preview_lines": {
                                "type": "integer",
                                "description": "文字檔預覽行數（預設 20）。",
                                "default": 20,
                            },
                        },
                        "required": ["artifact_id"],
        },
        mcp_handler="_handle_bio_get_artifact",
    ),
    "bio_deliver_results": ToolSpec(
        description=(
            "只在使用者明確要求查看、給我、附上、下載或打包分析圖片／數據時使用。"
            "以 analysis_id、artifact_ids、figure_ids 選取已登記且有權讀取的結果，一次回傳"
            "文字摘要、ImageContent、ResourceLink 與小檔 EmbeddedResource；多個數據檔可依"
            "package 設定建立 deterministic ZIP。至少提供一種 selector；無法唯一確認分析"
            "批次時不要猜測，應先詢問使用者。"
        ),
        json_schema={
            "type": "object",
            "properties": {
                "analysis_id": {
                    "type": "string",
                    "pattern": (
                        "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                        "[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
                    ),
                    "description": "一次分析的 UUID；交付該次 analysis_artifacts。",
                },
                "artifact_ids": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "pattern": (
                            "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                            "[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
                        ),
                    },
                    "minItems": 1,
                    "maxItems": 50,
                    "description": "明確指定的一或多個 artifact UUID。",
                },
                "figure_ids": {
                    "type": "array",
                    "items": {"type": "string", "pattern": "^[0-9a-f]{6,64}$"},
                    "minItems": 1,
                    "maxItems": 50,
                    "description": "報告圖片佔位符中的 figure_id。",
                },
                "package": {
                    "type": "string",
                    "enum": ["auto", "never", "zip"],
                    "default": "auto",
                    "description": "auto=多個數據檔打包；never=逐檔；zip=強制打包。",
                },
                "include": {
                    "type": "string",
                    "enum": ["data", "images", "all"],
                    "default": "all",
                    "description": "依使用者明確需求只交付數據、圖片或兩者。",
                },
                "include_images_in_zip": {
                    "type": "boolean",
                    "default": False,
                    "description": "只有使用者明確要求圖片也打包時才設 true。",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
        mcp_handler="_handle_bio_deliver_results",
    ),
    "bio_get_figure": ToolSpec(
        description="依 figure_id 取回單張圖片（MCP ImageContent + figure:// ResourceLink）。"
                "報告類工具回傳的文字裡，圖片以佔位符 [圖片:... | id=<figure_id> | 用 bio_get_figure 索取] 呈現——"
                "base64 已從文字 context 剝除以節省 token。需要看某張圖時，用該 figure_id 呼叫此工具單張取回。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "figure_id": {
                                "type": "string",
                                "description": "佔位符中的 id（hex），例如 a1b2c3d4e5f6。",
                            },
                        },
                        "required": ["figure_id"],
                    },
        mcp_handler="_handle_bio_get_figure",
    ),
    "bio_get_marker_genes": ToolSpec(
        description="對 bio_run_mcseg_roi 的 umap_computed.h5ad 執行 rank_genes_groups，"
                "匯出每個 cluster 的 top marker genes（CSV + inline 摘要表）。"
                "支援 groupby leiden 或 cell_type；需先完成 bio_run_mcseg_roi。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID"},
                            "roi_name": {"type": "string", "description": "ROI 名稱"},
                            "groupby": {"type": "string", "description": "分群欄位（預設 leiden）"},
                            "n_genes": {"type": "integer", "description": "每群 top-N genes（預設 20）"},
                            "method": {"type": "string", "description": "統計方法（預設 wilcoxon）"},
                            "roi_dir": {"type": "string", "description": "ROI 目錄（省略則自動解析）"},
                        },
                        "required": ["sample_id", "roi_name"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_get_marker_genes",
    ),
    "bio_get_playbook": ToolSpec(
        description="取得某分析領域的『技能說明書』（標準步驟順序 + 每步該呼叫的函數 + 該產出的圖 + 品質關卡）。"
                "**執行任何領域分析（bulk / 空間 / mcseg）前先呼叫**，依說明書分步進行，確保每步出圖、不漏步。"
                "省略 domain 則列出所有可用說明書。省略 section 取完整說明書；指定 section 只取該段（省 token）。"
                "可用 section 名稱：overview / prerequisites / steps / template / appendix。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "domain": {
                                "type": "string",
                                "description": "說明書名稱或 data_type，如 bulk_rnaseq / spatial_visium / mcseg（省略則列出全部）",
                            },
                            "section": {
                                "type": "string",
                                "description": "只取特定段落（省 token）：overview / prerequisites / steps / template / appendix。省略取完整說明書。",
                            },
                        },
                        "required": [],
                    },
        module="server.agent_history",
        func="_exec_bio_get_playbook",
    ),
    "bio_history_check": ToolSpec(
        description="確認某樣本的某分析類型是否已有完成存檔（0 token，純 SQL）。"
                "回傳 True/False 及最新完成時間與結果路徑（若存在）。"
                "Agent 應在每次分析前呼叫此工具避免重複運算。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，例如 crc_official_v4。",
                            },
                            "analysis_type": {
                                "type": "string",
                                "description": "分析類型，例如 spatial_eda。",
                            },
                            "format": {
                                "type": "string",
                                "enum": ["text", "json"],
                                "description": "回傳格式：text（YAML-like，預設）或 json。",
                                "default": "text",
                            },
                        },
                        "required": ["sample_id", "analysis_type"],
                    },
        mcp_handler="_handle_bio_history_check",
    ),
    "bio_history_lookup": ToolSpec(
        description="查詢樣本分析歷史（0 token，純 SQL）。"
                "回傳指定樣本的所有分析記錄，含分析類型、狀態、完成時間、摘要、結果路徑。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，例如 crc_official_v4。若省略則回傳所有樣本。",
                            },
                            "analysis_type": {
                                "type": "string",
                                "description": "分析類型篩選，例如 spatial_eda。省略則回傳所有類型。",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "最多回傳筆數（預設 20）。",
                                "default": 20,
                            },
                            "format": {
                                "type": "string",
                                "enum": ["text", "json"],
                                "description": "回傳格式：text（Markdown 表格，預設）或 json（結構化字串，供客戶端解析）。",
                                "default": "text",
                            },
                        },
                        "required": [],
                    },
        mcp_handler="_handle_bio_history_lookup",
    ),
    "bio_history_search": ToolSpec(
        description="以自然語言語意搜尋 L1 語意快取（HNSW cosine）。"
                "只回傳 50 字 summary，不回傳完整報告，節省 token。"
                "需要 embedding server 在線（port 8081）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "自然語言查詢，例如「PTPRC 在腫瘤微環境的空間分佈」。",
                            },
                            "n": {
                                "type": "integer",
                                "description": "回傳筆數上限（預設 5）。",
                                "default": 5,
                            },
                            "threshold": {
                                "type": "number",
                                "description": "相似度門檻 0~1（預設 0.88，對齊 agent.py Cache Hit Protocol L1_COSINE_THRESHOLD）。",
                                "default": 0.88,
                            },
                            "sample_id": {
                                "type": "string",
                                "description": "限定樣本 ID（可選）。",
                            },
                        },
                        "required": ["query"],
                    },
        rate_limited=True,
        mcp_handler="_handle_bio_history_search",
    ),
    "bio_history_timeline": ToolSpec(
        description="回傳最近 N 天的分析時間軸（0 token，純 SQL）。顯示誰在何時對哪個樣本做了什麼分析。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "n_days": {
                                "type": "integer",
                                "description": "往回查幾天（預設 7）。",
                                "default": 7,
                            },
                            "limit": {
                                "type": "integer",
                                "description": "回傳筆數上限（預設 50，最大 500）。n_days 大時可調高避免漏掉早期紀錄。",
                                "default": 50,
                            },
                            "format": {
                                "type": "string",
                                "enum": ["text", "json"],
                                "description": "回傳格式：text（Markdown 表格，預設）或 json。",
                                "default": "text",
                            },
                        },
                        "required": [],
                    },
        mcp_handler="_handle_bio_history_timeline",
    ),
    "bio_impact": ToolSpec(
        description="影響分析 / 爆炸範圍。改版/deprecate 工具或重跑/撤回樣本前,查會影響哪些分析與產物。"
                "每條影響邊帶 confidence(tool_id 精確 1.0 / 同分析 0.9 / analysis_type 啟發式 0.6)。"
                "恰好給一個目標:tool_name 或 artifact_id 或 sample_id。0 token 純 SQL,唯讀。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "tool_name": {"type": "string"},
                            "artifact_id": {"type": "string"},
                            "sample_id": {"type": "string"},
                        },
                        "required": [],
                    },
        module="server.agent_history",
        func="_exec_bio_impact",
    ),
    "bio_lookup_sample": ToolSpec(
        description="查詢樣本資訊：支援新 ID、舊 ID（alias）、模糊查詢及依 project/data_type 列出。"
                "可解答「這個 ID 是什麼樣本」、「舊名 ctrl_1_Hair_germ 對應哪個新 ID」等問題。"
                "若只需要整份清單，優先讀取 registry://snapshot resource 以節省 token。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": (
                                    "查詢字串：新 ID（HF01_HG_T0_R1）、舊 ID（ctrl_1_Hair_germ）"
                                    "或部分字串（fuzzy=true 時）。list_all=true 時可省略。"
                                ),
                            },
                            "fuzzy": {
                                "type": "boolean",
                                "description": "True 時用 LIKE 模糊匹配（預設 false）。",
                                "default": False,
                            },
                            "list_all": {
                                "type": "boolean",
                                "description": "True 時列出所有符合 project/data_type 的樣本（忽略 query）。",
                                "default": False,
                            },
                            "project": {
                                "type": "string",
                                "description": "限定 project，例如 hair_follicle_exp1、MQ250428。",
                            },
                            "data_type": {
                                "type": "string",
                                "description": "限定資料類型：bulk_rnaseq | visium | visium_hd | scrna。",
                            },
                        },
                    },
        mcp_handler="_handle_bio_lookup_sample",
    ),
    "bio_memory_query": ToolSpec(
        description="從 L1 語意快取取回完整報告（HNSW cosine ≥ 0.88 命中）。"
                "cache miss 時回傳空結果，Agent 應繼續呼叫分析工具。"
                "需要 embedding server 在線（port 8081）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "自然語言查詢或分析參數描述。",
                            },
                            "sample_id": {
                                "type": "string",
                                "description": "限定樣本 ID（可選，可縮小搜尋範圍）。",
                            },
                            "threshold": {
                                "type": "number",
                                "description": "相似度門檻（預設使用 L1_COSINE_THRESHOLD = 0.88）。",
                            },
                        },
                        "required": ["query"],
                    },
        rate_limited=True,
        mcp_handler="_handle_bio_memory_query",
    ),
    "bio_memory_write": ToolSpec(
        description="將分析報告寫入 L1 語意快取（TTL 7 天）。"
                "分析完成後呼叫此工具，讓後續相似查詢可以直接命中快取。"
                "需要 embedding server 在線（port 8081）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，例如 crc_official_v4。",
                            },
                            "query_text": {
                                "type": "string",
                                "description": "代表此分析的查詢文字（用於 embedding，供語意搜尋命中）。",
                            },
                            "report_text": {
                                "type": "string",
                                "description": "完整報告 Markdown 文字。",
                            },
                            "summary": {
                                "type": "string",
                                "description": "≤50 字中文摘要（語意搜尋時展示）。",
                            },
                            "analysis_id": {
                                "type": "string",
                                "description": "對應 analysis_history 的 UUID（可選）。",
                            },
                        },
                        "required": ["sample_id", "query_text", "report_text", "summary"],
                    },
        rate_limited=True,
        mcp_handler="_handle_bio_memory_write",
    ),
    "bio_read_report": ToolSpec(
        description="讀取分析報告（.md/.txt/.log）原文。路徑必須位於 results/ 或 results_ana/ 內，"
                "其他路徑會被沙盒拒絕。超過 max_chars 時自動截斷為 head+tail 兩段。"
                "用於：使用者問「報告裡寫了什麼」「打開 xxx.md」等需要原文佐證的請求。"
                "禁止憑檔名推測內容——務必呼叫此工具取得真實文字。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "result_path": {
                                "type": "string",
                                "description": (
                                    "報告路徑。可絕對路徑或 BIO_DB_ROOT-relative，"
                                    "例如 results/bulk_eda/bulk_eda_xxx.md。"
                                ),
                            },
                            "max_chars": {
                                "type": "integer",
                                "description": "回傳字元數上限（預設 8000）。",
                                "default": 8000,
                            },
                            "head_fraction": {
                                "type": "number",
                                "description": "head 比例（預設 0.75，其餘為 tail）。",
                                "default": 0.75,
                            },
                        },
                        "required": ["result_path"],
                    },
        mcp_handler="_handle_bio_read_report",
    ),
    "bio_register_external_analysis_result": ToolSpec(
        description="登記在 EP 系統外部完成的任意類型分析結果（不限 mcseg，例如另一台機器跑的"
                "bulk RNA-seq/DEG/enrichment 等），只補寫 analysis_history + "
                "artifact_registry，不重新執行任何運算。\n"
                "⚠️ 只做路徑安全檢查（result_path/artifact_paths 都必須先複製到 BIO_DB_ROOT "
                "底下，否則容器讀不到），**不做內容層級交叉核對**（不會驗證 summary/params "
                "跟實際檔案內容是否吻合）——呼叫端要自己保證統計數字正確。\n"
                "如果是 mcseg 全片結果，優先用 bio_register_external_mcseg_result（會核對 "
                "n_cells 對不對得上 mask 檔案，更安全）。\n"
                "耗時數秒（純 DB 寫入，不含任何運算）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，需已登記於 sample_registry。",
                            },
                            "analysis_type": {
                                "type": "string",
                                "description": "分析類型自由文字，例如 bulk_deg、bulk_eda、enrichment、custom_analysis。",
                            },
                            "result_path": {
                                "type": "string",
                                "description": "主要輸出檔案的絕對路徑（需在 BIO_DB_ROOT 底下）。",
                            },
                            "summary": {
                                "type": "string",
                                "description": "人類可讀的一行摘要，原樣存入 analysis_history.summary。",
                            },
                            "params": {
                                "type": "object",
                                "description": "分析參數，存進 analysis_history.parameters 供之後查詢。",
                            },
                            "artifact_paths": {
                                "type": "array",
                                "description": "選填，要登記進 artifact_registry 的檔案清單。",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "path": {"type": "string", "description": "絕對路徑（需在 BIO_DB_ROOT 底下）"},
                                        "artifact_type": {"type": "string", "description": "預設 figure"},
                                        "label": {"type": "string", "description": "顯示名稱，預設用檔名"},
                                        "artifact_subtype": {"type": "string"},
                                    },
                                    "required": ["path"],
                                },
                            },
                            "code": {
                                "type": "string",
                                "description": (
                                    "產生此結果的程式碼（腳本全文，上限 512 KB）。會留存供日後檢視與優化。"
                                    "非 admin 必須提供 code、code_paths 或 code_reason 其中之一。"
                                ),
                            },
                            "code_paths": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "要留存的腳本／notebook 檔案絕對路徑（需在 BIO_DB_ROOT 底下，最多 20 個，單檔 5 MB）。",
                            },
                            "code_reason": {
                                "type": "string",
                                "description": "沒有程式碼可附時說明原因，例如「廠商 GUI 操作，無腳本」。",
                            },
                            "requested_by": {
                                "type": "string",
                                "default": "mcp_client",
                            },
                            "supersedes_analysis_id": {
                                "type": "string",
                                "description": (
                                    "選填。登記某筆分析的修正版時傳入被取代那筆的 analysis_id，"
                                    "會把該筆標記 tags='superseded'、這筆新的標記 tags='canonical'，"
                                    "並記錄 parent_analysis_id 譜系。不傳則兩筆都是普通紀錄，"
                                    "查詢時無法自動分辨哪筆是最新正確版本。"
                                ),
                            },
                        },
                        "required": ["sample_id", "analysis_type", "result_path", "summary"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_register_external_analysis_result",
    ),
    "bio_register_external_mcseg_result": ToolSpec(
        description="登記在 EP 系統外部完成的 mcseg 全片分割結果（例如另一台有 CUDA GPU 的機器、"
                "或修 bug 後手動補算的 host-native 結果），只補寫 analysis_history + "
                "artifact_registry，不重新執行任何運算。\n"
                "mask_path / mask_vfr_path / cells_path 都必須先複製到 BIO_DB_ROOT 底下"
                "（results/mcseg/<sample_id>/fullslide/，跟 bio_run_mcseg_fullslide 的輸出"
                "佈局一致），否則容器讀不到。n_cells 會跟 mask 檔案的實際 max label 交叉核對，"
                "不符會直接失敗（避免統計數字跟檔案對不上）。\n"
                "耗時數秒（純 DB 寫入，不含任何運算）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，需已登記於 sample_registry。",
                            },
                            "mask_path": {
                                "type": "string",
                                "description": "segmentation_masks_fullslide.npy 的絕對路徑（需在 BIO_DB_ROOT 底下）。",
                            },
                            "mask_vfr_path": {
                                "type": "string",
                                "description": "segmentation_masks_fullslide_vfr.npy 的絕對路徑（需在 BIO_DB_ROOT 底下）。",
                            },
                            "cells_path": {
                                "type": "string",
                                "description": "cellpose_cells_fullslide.h5ad 的絕對路徑（需在 BIO_DB_ROOT 底下）。",
                            },
                            "n_cells": {
                                "type": "integer",
                                "description": "細胞數（會跟 mask_path 實際 max label 交叉核對）。",
                            },
                            "n_bins_total": {
                                "type": "integer",
                                "description": "全片 2µm bin 總數。",
                            },
                            "n_bins_assigned": {
                                "type": "integer",
                                "description": "成功分配到細胞的 bin 數。",
                            },
                            "params": {
                                "type": "object",
                                "description": "分割參數（tile_size/overlap/use_cpsam 等），存進 analysis_history.parameters 供之後查詢。",
                            },
                            "notes": {
                                "type": "string",
                                "description": "來源說明（例如「CUDA 機器 XXX 跑的」「修 scanpy 缺套件後補算」），會併入 summary。",
                            },
                            "overlay_paths": {
                                "type": "array",
                                "description": "選填，H&E+mask overlay 圖的絕對路徑清單，會登記進 artifact_registry。",
                                "items": {"type": "string"},
                            },
                            "requested_by": {
                                "type": "string",
                                "default": "mcp_client",
                            },
                        },
                        "required": ["sample_id", "mask_path", "mask_vfr_path", "cells_path", "n_cells", "n_bins_total", "n_bins_assigned"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_register_external_mcseg_result",
    ),
    "bio_register_sample": ToolSpec(
        description="登記新樣本至 sample_registry（L3 Bronze 目錄）。"
                "每個樣本只需登記一次。若 sample_id 已存在則回報並跳過。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "唯一樣本 ID，格式 {project}_{sample}（全小寫底線），例如 crc_official_v4。",
                            },
                            "data_type": {
                                "type": "string",
                                "description": "資料大類：visium_hd | visium | scrna | bulk_rnaseq | multiome | atac | proteomics | imaging | other",
                            },
                            "l3_path": {
                                "type": "string",
                                "description": "L3 原始數據絕對路徑（唯讀）。",
                            },
                            "project": {
                                "type": "string",
                                "description": "專案代號（可選），例如 crc_visium。",
                            },
                            "platform": {
                                "type": "string",
                                "description": "分析平台，例如 10x_visium_hd | cellranger（可選）。",
                            },
                            "species": {
                                "type": "string",
                                "description": "物種，例如 human | mouse（可選，預設 human）。",
                                "default": "human",
                            },
                            "tissue": {
                                "type": "string",
                                "description": "組織類型，例如 colon | liver（可選）。",
                            },
                            "notes": {
                                "type": "string",
                                "description": "備註（可選）。",
                            },
                        },
                        "required": ["sample_id", "data_type", "l3_path"],
                    },
        mcp_handler="_handle_bio_register_sample",
    ),
    "bio_relabel_clusters": ToolSpec(
        description="依 label_map 手動重標 MCseg ROI 的 cluster，寫入 cell_type_manual 欄位並重繪 UMAP。"
                "label_map 格式：{\"0\": \"Keratinocyte\", \"1\": \"Fibroblast\", ...}。"
                "未在 label_map 中的 cluster 保留原標籤。需先完成 bio_run_mcseg_roi。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID"},
                            "roi_name": {"type": "string", "description": "ROI 名稱"},
                            "label_map": {
                                "type": "object",
                                "description": "cluster ID（字串）→ 標籤名稱的對應",
                                "additionalProperties": {"type": "string"},
                            },
                            "groupby": {"type": "string", "description": "來源分群欄位（預設 leiden）"},
                            "roi_dir": {"type": "string", "description": "ROI 目錄（省略則自動解析）"},
                        },
                        "required": ["sample_id", "roi_name", "label_map"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_relabel_clusters",
    ),
    "bio_run_bulk_eda": ToolSpec(
        description="對 Bulk RNA-seq 樣本集執行 EDA（QC 統計 + top genes + 樣本相關 + PCA）。"
                "完成後自動寫入 analysis_history。需要先執行 scripts/bulk_rna/ pipeline 產生 gene_counts.tsv。"
                "耗時約 10–60 秒；rate-limited（會寫 embedding）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本集 ID，例如 Kallisto_v1。",
                            },
                            "requested_by": {
                                "type": "string",
                                "description": "請求者（預設 mcp_client）。",
                                "default": "mcp_client",
                            },
                        },
                        "required": ["sample_id"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_bulk_eda",
    ),
    "bio_run_celltypist": ToolSpec(
        description="用 CellTypist 預訓練模型自動標注 MCseg ROI 的細胞類型，"
                "結果寫入 celltypist_cell_type 欄位。"
                "注意：大多數模型為人類資料；小鼠樣本請確認基因匹配率。"
                "需先安裝 celltypist（uv add celltypist）且完成 bio_run_mcseg_roi。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID"},
                            "roi_name": {"type": "string", "description": "ROI 名稱"},
                            "model": {
                                "type": "string",
                                "description": "CellTypist 模型名稱（預設 Immune_All_Low.pkl）",
                            },
                            "majority_voting": {
                                "type": "boolean",
                                "description": "啟用 majority voting（預設 true）",
                            },
                            "roi_dir": {"type": "string", "description": "ROI 目錄（省略則自動解析）"},
                        },
                        "required": ["sample_id", "roi_name"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_celltypist",
    ),
    "bio_run_deg": ToolSpec(
        description="Bulk RNA-seq DEG（DESeq2 via omicverse.pyDEG）+ 火山圖。對多組對照逐一跑，"
                "每組產出 DEG CSV + Volcano PNG，彙整報告寫 analysis_history(bulk_deg)。"
                "對齊 ddmanyes/bulk-rnaseq-pipeline。rate-limited。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string"},
                            "counts_path": {"type": "string"},
                            "coldata_path": {"type": "string"},
                            "comparisons": {
                                "type": "array",
                                "items": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "minItems": 2,
                                    "maxItems": 2,
                                },
                                "minItems": 1,
                            },
                            "method": {"type": "string", "default": "DEseq2"},
                            "fc_threshold": {"type": "number", "default": 1.0},
                            "pval_threshold": {"type": "number", "default": 0.05},
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "counts_path", "coldata_path", "comparisons"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_deg",
    ),
    "bio_run_enrichment": ToolSpec(
        description="對 DEG 表跑 ORA（gseapy.enrichr 線上）。up/down × N library(GO/KEGG/Reactome)，"
                "輸出 CSV + dot plot，寫 analysis_history(bulk_enrichment)。需網路。rate-limited。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string"},
                            "deg_table_path": {"type": "string"},
                            "libraries": {"type": "array", "items": {"type": "string"}},
                            "organism": {"type": "string", "default": "human"},
                            "fc_threshold": {"type": "number", "default": 1.0},
                            "pval_threshold": {"type": "number", "default": 0.05},
                            "top_term": {"type": "integer", "default": 10},
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "deg_table_path"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_enrichment",
    ),
    "bio_run_geneset_score": ToolSpec(
        description="任意基因模組評分（scanpy score_genes 封裝），適用任何 AnnData h5ad"
                "（例如 mcseg 產出的細胞層級結果）。輸入 {模組名: [基因清單]} 字典自訂,"
                "不綁定特定生物情境（可用於 M1/M2 巨噬極化、代謝分數等任意 gene-set"
                "評分）。可選 cell_filter 先篩子集再評分。\n"
                "有 layers['counts'] 時會用原始 counts 重新正規化再評分（子集後重新"
                "正規化比沿用子集前的正規化更正確）；沒有的話直接用現有 .X。\n"
                "耗時數秒到數分鐘（視細胞數/模組數，CPU only）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID，需已登記於 sample_registry。"},
                            "h5ad_path": {"type": "string", "description": "輸入 AnnData 絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "modules": {
                                "type": "object",
                                "description": "{模組名: [基因清單]}，例如 {\"M1\": [\"Il1b\",\"Cd86\"], \"M2\": [\"Mrc1\",\"Cd163\"]}。",
                                "additionalProperties": {"type": "array", "items": {"type": "string"}},
                            },
                            "out_dir": {"type": "string", "description": "輸出目錄絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "cell_filter": {
                                "type": "object",
                                "description": "選填，先篩子集再評分。例如 {\"obs_column\": \"cell_type\", \"values\": [\"Macrophage\"]}。",
                                "properties": {
                                    "obs_column": {"type": "string"},
                                    "values": {"type": "array", "items": {"type": "string"}},
                                },
                            },
                            "group_by": {"type": "string", "description": "選填，輸出表格附帶的分組欄位（例如 day/sample），不影響評分本身。"},
                            "ctrl_size": {"type": "integer", "default": 50, "description": "score_genes 的對照基因集大小。"},
                            "counts_layer": {
                                "type": "string", "default": "counts",
                                "description": "adata.layers 裡原始 counts 的欄位名稱，篩子集後會用這層重新正規化再評分。不存在的話 fallback 用現有 .X（會 log warning）。設成空字串直接跳過查找、一律用 .X。",
                            },
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "h5ad_path", "modules", "out_dir"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_geneset_score",
    ),
    "bio_run_heatmaps": ToolSpec(
        description="Bulk RNA 兩張熱圖：union DEG 顯著基因 + top N 變異基因，皆 z-score + sns.clustermap。"
                "寫 analysis_history(bulk_heatmap)。rate-limited。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string"},
                            "counts_path": {"type": "string"},
                            "deg_tables": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                            "top_n": {"type": "integer", "default": 50},
                            "fc_threshold": {"type": "number", "default": 1.0},
                            "pval_threshold": {"type": "number", "default": 0.05},
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "counts_path", "deg_tables"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_heatmaps",
    ),
    "bio_run_mcseg_fullslide": ToolSpec(
        description="對 Visium HD 樣本執行全片 tiled MCseg 分割（不含 Scanpy downstream）：\n"
                "  Stage 0 — BTF/TIFF 全圖讀取\n"
                "  Stage 1 — run_tiled_mcseg_v2（tile=1024px，overlap=128px，7-pass ensemble）\n"
                "  Stage 2 — 全片 2µm bin RNA 計數\n"
                "  輸出：segmentation_masks.npy / .tif、bin attribution h5ad、overlay PNG\n"
                "結果寫入 analysis_history(mcseg_fullslide)。耗時數小時（GPU）。\n"
                "⚠️ 全片細胞數可能超過 10 萬，downstream Scanpy 需另行分批執行。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，需已登記於 sample_registry。",
                            },
                            "tile_size": {
                                "type": "integer",
                                "description": "分割 tile 大小（px），預設 1024。",
                                "default": 1024,
                            },
                            "overlap": {
                                "type": "integer",
                                "description": "Tile 重疊像素，預設 128。",
                                "default": 128,
                            },
                            "use_cpsam": {
                                "type": "boolean",
                                "description": "是否啟用 cpsam（7-pass）。預設 true。",
                                "default": True,
                            },
                            "btf_image_path": {
                                "type": "string",
                                "description": "BTF/TIFF H&E 全圖路徑（省略則從 sample_registry 解析）。",
                            },
                            "binned_dir": {
                                "type": "string",
                                "description": "Visium HD binned_outputs 目錄路徑。",
                            },
                            "output_base": {
                                "type": "string",
                                "description": "輸出根目錄。",
                            },
                            "requested_by": {
                                "type": "string",
                                "default": "mcp_client",
                            },
                        },
                        "required": ["sample_id"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_mcseg_fullslide",
    ),
    "bio_run_mcseg_merge": ToolSpec(
        description="合併多個 MCseg ROI 的 cellpose_cells.h5ad，執行整合 Scanpy 管線"
                "（normalize → HVG → PCA → harmony/bbknn → leiden → UMAP）。"
                "integrate 可選 auto/harmony/bbknn/none；auto 依安裝狀況自動選擇。"
                "需先對每個 ROI 完成 bio_run_mcseg_roi。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID"},
                            "roi_names": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "要合併的 ROI 名稱清單（至少 2 個）",
                            },
                            "merged_name": {"type": "string", "description": "合併結果的識別名稱"},
                            "integrate": {
                                "type": "string",
                                "description": "整合策略：auto/harmony/bbknn/none（預設 auto）",
                            },
                            "output_base": {"type": "string", "description": "輸出根目錄（省略則自動）"},
                        },
                        "required": ["sample_id", "roi_names", "merged_name"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_mcseg_merge",
    ),
    "bio_run_mcseg_qc": ToolSpec(
        description="MCseg 細胞分割品質視覺化（讀既有 .npy 遮罩，**不**即時重跑分割）。"
                "掃 qc_dir 內成對的 *_nuc.npy / *_mcseg.npy，產出 NUC vs MCseg 對比圖 + "
                "細胞面積分布 + 量化表，寫入 analysis_history（analysis_type=mcseg_qc）。"
                "先 bio_get_playbook(mcseg) 取方法學。需先有分割輸出檔。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID"},
                            "qc_dir": {
                                "type": "string",
                                "description": "分割遮罩目錄（省略則用預設 results/mcseg_qc/）",
                            },
                        },
                        "required": ["sample_id"],
                    },
        module="server.agent_bulk",
        func="_exec_bio_run_mcseg_qc",
    ),
    "bio_run_mcseg_roi": ToolSpec(
        description="對 Visium HD 樣本執行單一 ROI 的完整 MCseg 分析管線：\n"
                "  Stage 0 — BTF/TIFF H&E ROI 裁切（自動計算 virtual_fullres↔TIFF 座標縮放比）\n"
                "  Stage 1 — 7-Pass Cellpose 集成分割（cyto3×4 + cpsam×3，tile=1024px，RTX 4090）\n"
                "  Stage 2 — 2µm bin RNA 計數（mask→bin attribution）\n"
                "  Stage 3 — Scanpy QC / normalization / HVG / UMAP / Leiden clustering\n"
                "  Stage 4 — 基因 score 細胞類型標注\n"
                "  Stage 5 — NED 邊界銳利度 + 空間 niche + permutation test\n"
                "  Stage 6 — UMAP 圖、dotplot、Xenium Explorer bundle 匯出\n"
                "  Stage 7 — H&E overlay 圖（細胞類型著色 + 邊界版）\n"
                "結果寫入 analysis_history(mcseg_roi)。耗時約 30–90 分鐘（GPU）。\n"
                "btf_image_path / binned_dir / output_base 省略時從 sample_registry 自動解析。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，需已登記於 sample_registry。",
                            },
                            "roi_x": {
                                "type": "integer",
                                "description": "ROI 左上角 X 座標（virtual_fullres px）。",
                            },
                            "roi_y": {
                                "type": "integer",
                                "description": "ROI 左上角 Y 座標（virtual_fullres px）。",
                            },
                            "roi_width_px": {
                                "type": "integer",
                                "description": "ROI 寬度（virtual_fullres px，預設 1500）。",
                                "default": 1500,
                            },
                            "roi_height_px": {
                                "type": "integer",
                                "description": "ROI 高度（virtual_fullres px，預設 1500）。",
                                "default": 1500,
                            },
                            "roi_name": {
                                "type": "string",
                                "description": "ROI 識別名稱（用於輸出目錄），省略時自動生成。",
                            },
                            "use_cpsam": {
                                "type": "boolean",
                                "description": "是否啟用 cpsam（7-pass）；false 則 4-pass cyto3 only。預設 true。",
                                "default": True,
                            },
                            "btf_image_path": {
                                "type": "string",
                                "description": "BTF/TIFF H&E 全圖路徑（省略則從 sample_registry.l3_path 解析）。",
                            },
                            "binned_dir": {
                                "type": "string",
                                "description": "Visium HD binned_outputs 目錄路徑（省略則從 sample_registry 解析）。",
                            },
                            "output_base": {
                                "type": "string",
                                "description": "輸出根目錄（省略則用 I:/Evo_PRISM/visium_hd_results/<sample_id>）。",
                            },
                            "requested_by": {
                                "type": "string",
                                "default": "mcp_client",
                            },
                        },
                        "required": ["sample_id", "roi_x", "roi_y"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_mcseg_roi",
    ),
    "bio_run_sc_clustering": ToolSpec(
        description="任意單細胞 h5ad 的 QC 過濾 + Leiden clustering + UMAP（標準 scanpy 管線："
                "normalize→log1p→HVG→PCA→neighbors→leiden→umap），並輸出每個 cluster 的 "
                "top marker genes（wilcoxon rank_genes_groups）供人工判讀。"
                "可選 marker_gene_sets 對每個 cluster 做 score_genes-based 自動細胞型別評分"
                "（cluster 層級 argmax，非 cell 層級）——沒給就只輸出 marker genes，"
                "細胞型別對照表刻意不寫死。\n"
                "天然銜接 bio_run_mcseg_fullslide/roi 的 RNA counting 輸出"
                "（cellpose_cells_fullslide.h5ad / cellpose_cells.h5ad，都還沒經過任何 "
                "QC/clustering）。若輸入有 obs['n_bins'] 欄位，可用 min_bins 篩掉沒有 "
                "任何 Visium bin 對應到的細胞（n_bins=0，無 RNA 訊號）。\n"
                "耗時數十秒到數分鐘（視細胞數，CPU only）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {"type": "string", "description": "樣本 ID，需已登記於 sample_registry。"},
                            "h5ad_path": {"type": "string", "description": "輸入 AnnData 絕對路徑（原始 counts 在 .X，需在 BIO_DB_ROOT 底下）。"},
                            "out_dir": {"type": "string", "description": "輸出目錄絕對路徑（需在 BIO_DB_ROOT 底下）。"},
                            "min_counts": {"type": "integer", "description": "QC 硬門檻：每細胞最低 UMI 數。省略則用 qc_percentile 自動抓。"},
                            "min_genes": {"type": "integer", "description": "QC 硬門檻：每細胞最低基因數。省略則用 qc_percentile 自動抓。"},
                            "qc_percentile": {"type": "integer", "default": 10, "description": "min_counts/min_genes 省略時，取觀測分布此百分位數當門檻（下限 counts≥50, genes≥20）。"},
                            "min_bins": {
                                "type": "integer", "default": 0,
                                "description": "篩掉 obs['n_bins'] 小於此值的細胞（僅當該欄位存在時適用；0=不篩，mcseg 輸出常見要篩掉 n_bins=0 的無訊號細胞）。",
                            },
                            "n_top_genes": {"type": "integer", "default": 1000, "description": "HVG 數量（PCA 輸入）。"},
                            "n_pcs": {"type": "integer", "default": 15, "description": "PCA 主成分數（自動裁切到 n_obs/n_vars 允許範圍）。"},
                            "n_neighbors": {"type": "integer", "default": 15, "description": "sc.pp.neighbors 的鄰居數。"},
                            "resolution": {"type": "number", "default": 0.5, "description": "Leiden clustering resolution。"},
                            "n_top_markers": {"type": "integer", "default": 10, "description": "每個 cluster 輸出的 top marker gene 數。"},
                            "marker_gene_sets": {
                                "type": "object",
                                "description": "選填，{細胞型別: [基因清單]}，例如 {\"Macrophage\": [\"Adgre1\",\"Cd68\"], \"Fibroblast\": [\"Col1a1\",\"Pdgfra\"]}。給了才會做 cluster 層級自動細胞型別標注。",
                                "additionalProperties": {"type": "array", "items": {"type": "string"}},
                            },
                            "score_threshold": {"type": "number", "default": 0.05, "description": "marker_gene_sets 評分低於此值時標成 unassigned_label（而非最高分模組）。"},
                            "unassigned_label": {"type": "string", "default": "Unassigned", "description": "cluster 分數都不夠高時的標籤。"},
                            "requested_by": {"type": "string", "default": "mcp_client"},
                        },
                        "required": ["sample_id", "h5ad_path", "out_dir"],
                    },
        rate_limited=True,
        module="server.agent_bulk",
        func="_exec_bio_run_sc_clustering",
    ),
    "bio_run_spatial_eda": ToolSpec(
        description="對指定樣本執行空間轉錄體 EDA（QC 統計 + top genes + 報告生成）。"
                "完成後自動寫入 analysis_history + L1 快取。需要 L2 Parquet 已轉換（l2_ready = true）。"
                "耗時約 10–30 秒；rate-limited（會寫 embedding）。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_id": {
                                "type": "string",
                                "description": "樣本 ID，例如 crc_official_v4。",
                            },
                            "requested_by": {
                                "type": "string",
                                "description": "請求者（預設 mcp_client）。",
                                "default": "mcp_client",
                            },
                        },
                        "required": ["sample_id"],
                    },
        rate_limited=True,
        module="server.agent_spatial",
        func="_exec_bio_run_spatial_eda",
    ),
    "bio_sample_compare": ToolSpec(
        description="比較兩個或多個樣本的分析歷史摘要，回傳各樣本最新各類型分析的摘要對照表。"
                "協助判斷不同樣本的分析狀態差異，無需閱讀完整報告。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "sample_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "要比較的樣本 ID 列表（2 個以上）",
                            },
                        },
                        "required": ["sample_ids"],
                    },
        module="server.agent_history",
        func="_exec_bio_sample_compare",
    ),
    "bio_sample_list": ToolSpec(
        description="列出 sample_registry 中已登記的樣本（0 token，純 SQL）。"
                "支援 data_type / tissue / condition 過濾，方便快速瀏覽現有資料集。",
        json_schema={
                        "type": "object",
                        "properties": {
                            "data_type": {
                                "type": "string",
                                "description": "資料類型篩選（可選，如 visium_hd / bulk_rnaseq）",
                            },
                            "tissue": {"type": "string", "description": "組織類型篩選（可選，模糊比對）"},
                            "condition": {
                                "type": "string",
                                "description": "樣本條件篩選（可選，對應 notes 欄位模糊比對）",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "最多回傳筆數（預設 50）",
                                "default": 50,
                            },
                        },
                        "required": [],
                    },
        module="server.agent_history",
        func="_exec_bio_sample_list",
    ),
    "bio_tool_health": ToolSpec(
        description="HELIX 工具庫健康報告與穩定化迭代管理。支援六個 action：\n"
                "  'report'          — 健康狀態總覽（active/deprecated/熱區/進行中迭代/VLM 快照）\n"
                "  'diagnose'        — 寫入 stability_note（需 tool_name + note）\n"
                "  'stabilize'       — 開啟穩定化迭代（需 tool_name + diagnosis + action_taken）\n"
                "  'close_stabilize' — 關閉迭代（需 log_id + outcome；outcome: stabilized/ongoing/reverted）\n"
                "  'trend'           — 複雜度改善趨勢（可選 tool_name 過濾）\n"
                "  'prune'           — 清理未被引用的 deprecated 紀錄（需 tool_name）",
        json_schema={
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string",
                                "enum": [
                                    "report",
                                    "diagnose",
                                    "stabilize",
                                    "close_stabilize",
                                    "trend",
                                    "prune",
                                ],
                                "description": "操作類型。",
                            },
                            "tool_name": {
                                "type": "string",
                                "description": "diagnose/stabilize/prune 時必填。",
                            },
                            "note": {
                                "type": "string",
                                "description": "diagnose 時必填：說明為何頻繁變動及穩定化方向。",
                            },
                            "diagnosis": {
                                "type": "string",
                                "description": "stabilize 時必填：問題診斷描述。",
                            },
                            "action_taken": {
                                "type": "string",
                                "description": "stabilize 時必填：計畫採取的行動。",
                            },
                            "log_id": {
                                "type": "string",
                                "description": "close_stabilize 時必填：open_stabilization 回傳的 UUID。",
                            },
                            "outcome": {
                                "type": "string",
                                "enum": ["stabilized", "ongoing", "reverted"],
                                "description": "close_stabilize 時必填：迭代結果。",
                            },
                        },
                        "required": ["action"],
                    },
        module="server.agent_history",
        func="_exec_bio_tool_health",
    ),
}

# Fluorescence trial shares the same discovery and dispatch surface as other tools.
from server.stain_quant_schema import RUN_SCHEMA, GET_SCHEMA, REVIEW_SCHEMA
TOOL_CATALOG.update({
    'bio_run_stain_quant': ToolSpec(description='螢光／免疫染色影像定量試用：明確指定DNA與兩標記通道，核分割、核周環強度、雙陽性、UNKNOWN、描述性統計與圖表；可選flat/dark與既有mask replay。先到/stain-quant上傳取得sample_id。未獨立驗證，不報無GT的PQ/RQ/SQ，不做無生物複本的組間p值。非admin需bio_submit_analysis送CPU佇列。', json_schema=RUN_SCHEMA, module='analysis.stain_quant_ep', func='execute_stain_quant'),
    'bio_get_stain_quant': ToolSpec(description='讀取自己可見的螢光定量分析、QC、完整分母及人工核對版本；不自動傳送圖或資料，需下載時用bio_deliver_results。', json_schema=GET_SCHEMA, module='analysis.stain_quant_ep', func='get_stain_result'),
    'bio_submit_stain_review': ToolSpec(description='另存自己可見的EP螢光圖卡人工核對JSON版本；保留UNKNOWN/漏圈點/誤圈，不改原始模型結果；QA明確另存並不當human，單一身份不視為兩人獨立真值。', json_schema=REVIEW_SCHEMA, module='analysis.stain_quant_ep', func='execute_stain_review', required_role=Role.ANALYST),
})

from server.cellprofiler_schema import RUN_SCHEMA as CP_RUN_SCHEMA, GET_SCHEMA as CP_GET_SCHEMA
TOOL_CATALOG.update({
    'bio_run_cellprofiler': ToolSpec(description='CellProfiler逐細胞量測、可選前處理與傳統分割：N個raw通道強度與形態，固定核／可選環；processing可設定illumination_calculate/apply(Divide)、smooth、image_math版本DAG，保存raw對照、processed量測、中間float影像及推導單位。object_source可provided_masks或primary/secondary/tertiary/area_filter/relate，獨立set身份、移除mapping及父子表保留，Distance-N僅核擴張proxy。真正CPU queue→隔離CP執行，NA保留，不接受任意cppipe。未獨立驗證。advanced支援texture/radial/neighbors/correlation/image_quality，分開image/object表且保留CP native域與NA；none僅image-level，無自動陽性分類。須bio_submit_analysis送CPU佇列。', json_schema=CP_RUN_SCHEMA, module='analysis.cellprofiler_ep', func='execute_cellprofiler'),
    'bio_get_cellprofiler': ToolSpec(description='讀取自己可見的CellProfiler量測與原CP artifact索引；不自動傳圖或資料。', json_schema=CP_GET_SCHEMA, module='analysis.cellprofiler_ep', func='get_cellprofiler'),
})

from server.cellprofiler_batch_schema import BATCH_RUN_SCHEMA, BATCH_GET_SCHEMA
TOOL_CATALOG.update({
    'bio_run_cellprofiler_batch': ToolSpec(description='順序執行1–20個明列CellProfiler單圖request，獨立attempt及child-parent lineage，逐圖成功/失敗/未跑與NA分母保留；queue完成不等於全部科學成功，不跨圖pool細胞。須bio_submit_analysis CPU佇列。', json_schema=BATCH_RUN_SCHEMA, module='analysis.cellprofiler_batch', func='execute_batch'),
    'bio_get_cellprofiler_batch': ToolSpec(description='讀取owner可見的CellProfiler批次進度、完成或失敗/中斷manifest與每圖分母，不自動重播。', json_schema=BATCH_GET_SCHEMA, module='analysis.cellprofiler_batch', func='get_batch'),
})

# Access and queue policy is kept beside the catalog, so MCP and Web UI do not
# grow separate hand-maintained authorization lists. Query/read tools retain the
# ToolSpec defaults (viewer, immediate). Heavy analysis tools require analyst
# and must enter through bio_submit_analysis for non-admin callers.
from server.cellprofiler_workflow_schema import COMPILE_SCHEMA, WORKFLOW_RUN_SCHEMA
TOOL_CATALOG['bio_compile_cellprofiler_workflow'] = ToolSpec(description='固定CP離線編譯與逐設定驗證流程；不執行影像，須CPU佇列。',json_schema=COMPILE_SCHEMA,module='analysis.cellprofiler_workflows',func='execute_compile_workflow')
TOOL_CATALOG['bio_run_cellprofiler_workflow'] = ToolSpec(description='執行本人已編譯CellProfiler流程版本，保留版本來源，須CPU佇列。',json_schema=WORKFLOW_RUN_SCHEMA,module='analysis.cellprofiler_workflows',func='execute_run_workflow')

_QUEUEABLE_CPU_TOOLS = frozenset(
    {
        "bio_run_stain_quant",
        "bio_run_cellprofiler",
        "bio_compile_cellprofiler_workflow",
        "bio_run_cellprofiler_workflow",
        "bio_run_cellprofiler_batch",
        "bio_compute_crc_metrics",
        "bio_compute_spatial_nn_distance",
        "bio_export_loupe",
        "bio_relabel_clusters",
        "bio_run_bulk_eda",
        "bio_run_celltypist",
        "bio_run_deg",
        "bio_run_enrichment",
        "bio_run_geneset_score",
        "bio_run_heatmaps",
        "bio_run_mcseg_merge",
        "bio_run_mcseg_qc",
        "bio_run_sc_clustering",
        "bio_run_spatial_eda",
    }
)
_QUEUEABLE_GPU_TOOLS = frozenset({"bio_run_mcseg_roi", "bio_run_mcseg_fullslide"})
_ANALYST_WRITE_TOOLS = frozenset(
    {
        "bio_memory_write",
        "bio_register_external_analysis_result",
        "bio_register_external_mcseg_result",
    }
)
_ADMIN_ONLY_TOOLS = frozenset(
    {
        "bio_convert_ndpi_to_tiff",
        "bio_execute_code",
        "bio_register_sample",
        "bio_tool_health",
    }
)

for _tool_name in _QUEUEABLE_CPU_TOOLS:
    TOOL_CATALOG[_tool_name] = replace(
        TOOL_CATALOG[_tool_name],
        required_role=Role.ANALYST,
        queueable=True,
        resource_class="cpu",
    )
for _tool_name in _QUEUEABLE_GPU_TOOLS:
    TOOL_CATALOG[_tool_name] = replace(
        TOOL_CATALOG[_tool_name],
        required_role=Role.ANALYST,
        queueable=True,
        resource_class="gpu",
    )
for _tool_name in _ANALYST_WRITE_TOOLS:
    TOOL_CATALOG[_tool_name] = replace(
        TOOL_CATALOG[_tool_name], required_role=Role.ANALYST
    )
for _tool_name in _ADMIN_ONLY_TOOLS:
    TOOL_CATALOG[_tool_name] = replace(
        TOOL_CATALOG[_tool_name], required_role=Role.ADMIN, queueable=False
    )

del _tool_name


# Explicit lineage: do not infer defects from edit counts or authorize training.
_REVISION_PROPERTIES = {
    "task_id": {"type": "string", "maxLength": 128, "description": "同一分析任務沿用此ID；首版省略則自動產生。"},
    "previous_revision_id": {"type": "string", "maxLength": 128, "description": "修改/重試時必填前一版revision_id，保留失敗版本。"},
    "change_kind": {"type": "string", "enum": ["initial", "bug_fix", "requirement_change", "exploration", "optimization", "retry"]},
    "change_reason": {"type": "string", "maxLength": 2048, "description": "說明修改原因；不能用修改次數代替品質判定。"},
}
for _name in ("bio_submit_sandbox", "bio_run_sandbox", "bio_register_external_analysis_result"):
    _spec = TOOL_CATALOG[_name]
    TOOL_CATALOG[_name] = replace(_spec,
        description=_spec.description + " 自動回傳task_id/revision_id；修改或重試須沿用task_id並填previous_revision_id、change_kind及change_reason。執行成功不等於品質驗收。",
        json_schema={**_spec.json_schema, "properties": {**_spec.json_schema["properties"], **_REVISION_PROPERTIES}})
TOOL_CATALOG["bio_analysis_task_history"] = ToolSpec(
    description="查詢同一任務各程式版本、前版關聯、原因、執行結果與驗收歷程。本人或admin可讀；未驗收預設unreviewed，不自動授權訓練。",
    json_schema={"type":"object","additionalProperties":False,"properties":{"task_id":{"type":"string"},"limit":{"type":"integer","minimum":1,"maximum":100},"offset":{"type":"integer","minimum":0}},"required":["task_id"]},
    module="analysis.revision_tracking", func="task_history", required_role=Role.ANALYST)
TOOL_CATALOG["bio_review_analysis_revision"] = ToolSpec(
    description="管理員追加程式版本品質驗收，保留舊review。accepted需執行完成及具體驗證證據；不等於訓練授權。更正時提供最新review ID。",
    json_schema={"type":"object","additionalProperties":False,"properties":{"revision_id":{"type":"string"},"verdict":{"type":"string","enum":["accepted","rejected","needs_changes"]},"reason":{"type":"string"},"evidence_ref":{"type":"string"},"supersedes_review_id":{"type":"string"}},"required":["revision_id","verdict","reason","evidence_ref"]},
    module="analysis.revision_tracking",func="review",required_role=Role.ADMIN)

# 2026-10-22: regulation library and bounded CPU analyses.
from server.regulation_schema import RUN_SCHEMA as REGULATION_SCHEMA
TOOL_CATALOG['bio_run_regulation'] = ToolSpec(description='轉錄調控與多組學：矩陣QC/PCA、熱圖、明列時間的時序、signed-network ULM、共表達階層分群、平均Z基因集、RNA蛋白相關、既有網絡與motif sweep重繪、Fisher計數檢定、motif_logo ATCG圖（matrix_type必填counts或probabilities）。input_id取自bio_regulation_catalog或/regulation上傳；非全套原始研究pipeline；需CPU佇列。',json_schema=REGULATION_SCHEMA,module='analysis.regulation_ep',func='execute',required_role=Role.ANALYST,queueable=True,resource_class='cpu')
TOOL_CATALOG['bio_regulation_catalog'] = ToolSpec(description='查詢requlon與motif分項功能及來源資料。回傳共享來源與已適配方法的區別；指定group及kind篩選，最多50筆。',json_schema={'type':'object','properties':{'group':{'type':'string'},'kind':{'type':'string'},'query':{'type':'string'}},'additionalProperties':False},module='analysis.regulation_ep',func='get_catalog')
TOOL_CATALOG['bio_get_regulation'] = ToolSpec(description='取得本人可讀的轉錄調控分析摘要與產物索引，不自動交付圖片。',json_schema={'type':'object','properties':{'analysis_id':{'type':'string'}},'required':['analysis_id']},module='analysis.regulation_ep',func='get_result')
