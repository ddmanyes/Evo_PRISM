"""
Centralized configuration for BioAgent.
All file paths and constants are defined here — no hardcoding in scripts.
"""

from pathlib import Path
import hashlib
import os
from dotenv import load_dotenv

load_dotenv()


def _compute_env_hash() -> str | None:
    """SHA256[:16] of uv.lock — records the package environment at import time."""
    lock = Path(__file__).parent.parent / "uv.lock"
    if not lock.exists():
        return None
    return hashlib.sha256(lock.read_bytes()).hexdigest()[:16]


ENV_HASH: str | None = _compute_env_hash()

# ── 根目錄 ────────────────────────────────────────────────
BIO_DB_ROOT = Path(os.getenv("BIO_DB_ROOT", Path(__file__).parent.parent))

# Isolated operational ledger; the existing Linux lock volume is preferred in Docker.
EP_DECISION_STATE_PATH = Path(
    os.getenv(
        "EP_DECISION_STATE_PATH",
        str(
            Path(
                os.getenv(
                    "DUCKDB_APP_LOCK_PATH", str(BIO_DB_ROOT / ".locks" / "bio_memory.app.lock")
                )
            ).parent
            / "ep_decision.sqlite3"
        ),
    )
)

# ── 資料層路徑 ─────────────────────────────────────────────
L3_ROOT = Path(os.getenv("L3_DATA_ROOT", BIO_DB_ROOT / "crc_visium_data"))
BULK_RNA_ROOT = Path(os.getenv("BULK_RNA_ROOT", BIO_DB_ROOT / "bulk_rna_data"))
L2_ROOT = BIO_DB_ROOT / "silver"
L1_ROOT = BIO_DB_ROOT / "gold"
RESULTS_ROOT = BIO_DB_ROOT / "results_ana"
DATA_ROOT = BIO_DB_ROOT / "data_ana"

# ── 分析佇列 ───────────────────────────────────────────
ANALYSIS_JOB_MAX_PENDING = int(os.getenv("ANALYSIS_JOB_MAX_PENDING", "3"))
ANALYSIS_JOB_LEASE_SECONDS = int(os.getenv("ANALYSIS_JOB_LEASE_SECONDS", "300"))
ANALYSIS_JOB_POLL_SECONDS = float(os.getenv("ANALYSIS_JOB_POLL_SECONDS", "2"))
LAB_EXCHANGE_ROOT = Path(os.getenv("LAB_EXCHANGE_ROOT", BIO_DB_ROOT / "lab_exchange"))
STAGING_ROOT = Path(os.getenv("STAGING_ROOT", LAB_EXCHANGE_ROOT / "staging"))
# SFTP 收件容器的設定（成員公鑰、帳號對應、產生的 compose 掛載）；含成員識別，不進 git
SFTP_CONFIG_DIR = Path(os.getenv("SFTP_CONFIG_DIR", BIO_DB_ROOT / "sftp"))
# 成員連線用的 SFTP 位址（host:port，例如 <tailscale-ip>:2222）；空字串＝未啟用，bio_staging_info 不顯示
SFTP_ENDPOINT = os.getenv("SFTP_ENDPOINT", "").strip()
INGESTED_L3_ROOT = Path(os.getenv("INGESTED_L3_ROOT", LAB_EXCHANGE_ROOT / "l3_ingested"))
# promote 時寫入的完整性 manifest（容器已掛載 lab_exchange；主機端再同步進 git 的 data_manifests/）
INTAKE_MANIFEST_DIR = Path(os.getenv("INTAKE_MANIFEST_DIR", LAB_EXCHANGE_ROOT / "manifests"))

# 工具呼叫紀錄（tool_call_log）保存天數；超過才會被 scheduler/cleanup_tool_call_log.py 清除（預設只預覽）
TOOL_CALL_LOG_RETENTION_DAYS = int(os.getenv("TOOL_CALL_LOG_RETENTION_DAYS", "180"))

# 沙盒程式碼存檔（results/dynamic_code）保留天數；同一份程式碼被完成執行 ≥2 次者永遠保留（升格候選原料）
DYNAMIC_CODE_RETENTION_DAYS = int(os.getenv("DYNAMIC_CODE_RETENTION_DAYS", "180"))

# staging 容量軟限制（ExFAT 無 quota；staging→L3 需同一檔案系統，無法用獨立 volume 硬限制）
_GIB = 1024**3
STAGING_MAX_BYTES_PER_UPLOAD = int(float(os.getenv("STAGING_MAX_GB_PER_UPLOAD", "100")) * _GIB)
STAGING_MAX_BYTES_PER_ACTOR = int(float(os.getenv("STAGING_MAX_GB_PER_ACTOR", "200")) * _GIB)
STAGING_MIN_FREE_BYTES = int(float(os.getenv("STAGING_MIN_FREE_GB", "100")) * _GIB)

# ── 外部轉檔工具 ───────────────────────────────────────────
# Bio-Formats bfconvert：libvips 不可用時的 NDPI→BigTIFF 降級工具（見 analysis/image_conversion.py）
BFTOOLS_PATH = Path(os.getenv("BFTOOLS_PATH", BIO_DB_ROOT / "tools" / "bftools" / "bfconvert"))
DYNAMIC_CODE_DIR = BIO_DB_ROOT / "results" / "dynamic_code"
MCSEG_RESULTS_ROOT = Path(os.getenv("MCSEG_RESULTS_ROOT", BIO_DB_ROOT / "results" / "mcseg"))

# ── DuckDB ─────────────────────────────────────────────────
DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", BIO_DB_ROOT / "bio_memory.duckdb"))
L1_CACHE_PATH = Path(os.getenv("L1_CACHE_PATH", L1_ROOT / "hermes_cache.duckdb"))
BACKUP_ROOT = Path(os.getenv("BACKUP_ROOT", Path.home() / "bio_db_backups"))

# ── Embedding ──────────────────────────────────────────────
EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "llamacpp")  # "llamacpp" | "google" | "openai"
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "bge-m3-Q8_0")
EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "1024"))
LLAMACPP_BASE_URL = os.getenv("LLAMACPP_BASE_URL", "http://localhost:8081/v1")
LLAMACPP_MODEL_PATH = os.path.expanduser(
    os.getenv("LLAMACPP_MODEL_PATH", "~/llama.cpp/models/bge-m3-Q8_0.gguf")
)

# Matryoshka dual-layer index (9D): coarse index uses first MATRYOSHKA_DIM dims.
# ⚠️ 2026-09-03: the claim below ("bge-m3 supports Matryoshka") is wrong — bge-m3
# is not MRL-trained, so embedding[:256] is not a valid coarse sub-embedding
# (three primary sources cross-checked in second-brain's chunking/embedding plan,
# Phase A). Defaults to disabled below; analysis/artifact_registry.py's write
# path no longer populates embedding_256 either. Do not re-enable without
# switching to a genuinely Matryoshka-trained embedding model.
MATRYOSHKA_DIM = int(os.getenv("MATRYOSHKA_DIM", "256"))
MATRYOSHKA_ENABLED = os.getenv("MATRYOSHKA_ENABLED", "false").lower() == "true"
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# ── 推理後端 ───────────────────────────────────────────────
# "local"  → llama.cpp port 8080（本機 Gemma 4，免費）
# "claude" → Anthropic Claude API（需 ANTHROPIC_API_KEY）
# "google" → Google Gemini API（需 GOOGLE_API_KEY）
INFERENCE_BACKEND = os.getenv("INFERENCE_BACKEND", "local")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "")
GOOGLE_MODEL = os.getenv("GOOGLE_MODEL", "gemini-2.0-flash")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")


def validate_inference_backend(backend: str | None = None) -> None:
    """在啟動或選定 backend 時呼叫，缺對應 API key 立即 raise。

    避免「執行時打 API → 收到 401 → 對使用者看起來像產品 bug」的延遲失敗。

    Args:
        backend: 指定要驗證的 backend；None 時讀取 INFERENCE_BACKEND env。

    Raises:
        RuntimeError: backend 為 claude/google 但對應 API key 為空字串。
    """
    resolved = (backend or INFERENCE_BACKEND or "local").lower()
    if resolved == "claude" and not ANTHROPIC_API_KEY:
        raise RuntimeError(
            "INFERENCE_BACKEND=claude 但 ANTHROPIC_API_KEY 未設定。"
            "請於 .env 或 shell env 補上後重啟。"
        )
    if resolved == "google" and not GOOGLE_API_KEY:
        raise RuntimeError(
            "INFERENCE_BACKEND=google 但 GOOGLE_API_KEY 未設定。請於 .env 或 shell env 補上後重啟。"
        )


# ── L1 快取參數 ────────────────────────────────────────────
L1_COSINE_THRESHOLD = 0.88
L1_TTL_DAYS = 7
L1_SUMMARY_MAX_CHARS = 50

# ── 工具語意搜尋（tool discovery）參數 ──────────────────────
# 門檻刻意比 L1（0.88，近重複才命中）寬鬆——發現要的是「相關工具」而非「同一筆」。
TOOL_SEARCH_COSINE_THRESHOLD = float(os.getenv("TOOL_SEARCH_COSINE_THRESHOLD", "0.45"))
TOOL_SEARCH_TOP_N = int(os.getenv("TOOL_SEARCH_TOP_N", "5"))

# Figure cache（bio_get_figure 索取用；content-addressed，過期後報告重跑會自動重建）
FIGURE_CACHE_TTL_DAYS = int(os.getenv("FIGURE_CACHE_TTL_DAYS", "14"))

# MCP Resources：read_resource 單檔大小上限（MB）。超過時拒絕 inline 回傳，
# 引導改用 web_app 下載端點（避免大型 parquet base64 灌爆傳輸/context）。
ARTIFACT_RESOURCE_MAX_MB = float(os.getenv("ARTIFACT_RESOURCE_MAX_MB", "25"))

# MCP explicit delivery: used only after the user asks to view/download/package results.
DELIVERY_BUNDLE_ROOT = BIO_DB_ROOT / "results" / "delivery"
DELIVERY_MAX_ITEMS = int(os.getenv("DELIVERY_MAX_ITEMS", "50"))
DELIVERY_MAX_TOTAL_MB = float(os.getenv("DELIVERY_MAX_TOTAL_MB", "1024"))

# web_app 對外基底 URL（bio_get_artifact 組下載連結用；web_app 預設跑 port 8000）
WEB_APP_BASE_URL = os.getenv("WEB_APP_BASE_URL", "http://localhost:8000").rstrip("/")

# ── 控制面板手動操作（dashboard Phase 2）──────────────────────
# 手動操作會觸發備份/清理/HELIX 寫入等高權限動作 → 預設關閉，需顯式開啟。
DASHBOARD_ACTIONS_ENABLED = os.getenv("DASHBOARD_ACTIONS_ENABLED", "false").lower() in (
    "true",
    "1",
    "yes",
)
# 即使啟用，預設僅允許 loopback 來源觸發；設 true 才放行遠端（不建議，僅供反向代理場景）。
DASHBOARD_ACTIONS_ALLOW_REMOTE = os.getenv("DASHBOARD_ACTIONS_ALLOW_REMOTE", "false").lower() in (
    "true",
    "1",
    "yes",
)
# 選用：設定後 POST /api/dashboard/action 必須帶 X-Dashboard-Token header 相符（額外一層）。
DASHBOARD_ACTION_TOKEN = os.getenv("DASHBOARD_ACTION_TOKEN", "")

# ── 動態程式碼畢業（dashboard Phase 3）─────────────────────────
# 畢業候選門檻：同 description 的 completed 次數 + 最大 code_lines 須同時達標，
# 才視為「值得固化成正式 analysis/ 函數」。預設過濾掉 1 行的 smoke/test 噪音。
GRADUATION_MIN_CODE_LINES = int(os.getenv("GRADUATION_MIN_CODE_LINES", "3"))
GRADUATION_MIN_COMPLETED_RUNS = int(os.getenv("GRADUATION_MIN_COMPLETED_RUNS", "2"))

# ── Visium HD 解析度 ────────────────────────────────────────
VISIUM_RESOLUTIONS = ["002um", "008um", "016um"]
DEFAULT_RESOLUTION = "008um"

# ── Telegram（Phase 0）─────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_ALLOWED_USER_IDS = [
    int(uid)
    for uid in (u.strip() for u in os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").split(","))
    if uid.isdigit()
]

# ── HELIX 設定 ─────────────────────────────────────────────
# 工具 revision_count 達到此值即列入熱區（hot zone）
HELIX_HOT_THRESHOLD = int(os.getenv("HELIX_HOT_THRESHOLD", "3"))
# 穩定化迭代超過此天數未關閉則視為失效（auto_revert 觸發閾值）
HELIX_STALE_ITERATION_DAYS = int(os.getenv("HELIX_STALE_ITERATION_DAYS", "30"))
# PM4 revert-on-regression: auto-demote if new_success_rate < prev_success_rate - τ
HELIX_REVERT_THRESHOLD = float(os.getenv("HELIX_REVERT_THRESHOLD", "0.10"))
# diagnosis_img 遺忘曲線：超過此天數後 downsample to 0.5x
HELIX_SNAPSHOT_DECAY_DAYS_1 = int(os.getenv("HELIX_SNAPSHOT_DECAY_DAYS_1", "180"))
# 超過此天數後 downsample to 0.25x
HELIX_SNAPSHOT_DECAY_DAYS_2 = int(os.getenv("HELIX_SNAPSHOT_DECAY_DAYS_2", "365"))

# ── HELIX 量化公式超參數 (Eq.1 & Eq.2) ────────────────────────
# Eq.(1)  f_promote(t) = α·ReuseCount + β·UserApproval − γ·Complexity ≥ θ_promote
HELIX_ALPHA = float(os.getenv("HELIX_ALPHA", "1.0"))  # ReuseCount 權重
HELIX_BETA = float(os.getenv("HELIX_BETA", "2.0"))  # UserApproval 權重
HELIX_GAMMA = float(os.getenv("HELIX_GAMMA", "0.2"))  # Complexity 懲罰係數
HELIX_THETA_PROMOTE = float(os.getenv("HELIX_THETA_PROMOTE", "3.0"))  # 晉升門檻

# Eq.(2)  HealthScore(t) = clip[0,1](1.0 − ω_churn·ChurnRatio − ω_complexity·ΔComplexity)
HELIX_OMEGA_CHURN = float(os.getenv("HELIX_OMEGA_CHURN", "0.6"))  # ChurnRatio 權重
HELIX_OMEGA_COMPLEXITY = float(os.getenv("HELIX_OMEGA_COMPLEXITY", "0.4"))  # ΔComplexity 權重
HELIX_THETA_WARNING = float(os.getenv("HELIX_THETA_WARNING", "0.70"))  # 健康警示門檻

# PM5 stagnation detector: explore-on-stagnation (EvolveMem-inspired)
HELIX_STAGNATION_MIN_CALLS = int(os.getenv("HELIX_STAGNATION_MIN_CALLS", "10"))
HELIX_STAGNATION_EPS = float(os.getenv("HELIX_STAGNATION_EPS", "0.05"))
HELIX_STAGNATION_LOOK_BACK_DAYS = int(os.getenv("HELIX_STAGNATION_LOOK_BACK_DAYS", "7"))


# ── Artifact 路徑工具 ──────────────────────────────────────
def resolve_artifact_path(rel_path: str) -> Path:
    """Convert a BIO_DB_ROOT-relative artifact path to an absolute Path.

    analysis_artifacts.file_path stores relative paths since migration v12.
    Call this whenever reading file_path from the DB.

    Example:
        resolve_artifact_path("results/s1/pca.png")
        → Path("/Volumes/NO NAME/bio_DB/results/s1/pca.png")
    """
    p = Path(rel_path)
    if p.is_absolute():
        return p
    return BIO_DB_ROOT / p


# ── 外部依賴路徑（env var 覆寫；預設保留 Windows 開發機的原始路徑）──────────────
# 部署到 Linux 時請在 .env 或 shell 中設定這兩個變數。
MSSEG_PATH = Path(os.getenv("MSSEG_PATH", "/opt/MSseg"))
EVO_PRISM_LEGACY_ROOT = Path(os.getenv("EVO_PRISM_LEGACY_ROOT", "/data/evo_prism_legacy"))

# ── 開發設定 ───────────────────────────────────────────────
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"

SUMMARY_MAX_CHARS: int = 50

# Clef host bridge: authenticated local shadow inference only.
EP_CLEF_BRIDGE_URL = os.environ.get("EP_CLEF_BRIDGE_URL", "http://host.docker.internal:18764")
EP_CLEF_TOKEN_PATH = Path(os.environ.get("EP_CLEF_TOKEN_PATH", "/data/locks/clef_shadow_token"))

# Member-code host sandbox: disabled until native isolation and deployment acceptance.
SANDBOX_ENABLED = os.getenv("SANDBOX_ENABLED", "false").lower() == "true"
SANDBOX_MAX_CONCURRENT = max(1, min(2, int(os.getenv("SANDBOX_MAX_CONCURRENT", "2"))))
SANDBOX_JOB_ROOT = Path(os.getenv("SANDBOX_JOB_ROOT", str(Path.home() / "ep_sandbox_jobs")))
SANDBOX_PYTHON = Path(
    os.getenv("SANDBOX_PYTHON", str(Path.home() / ".venvs/ep-member-sandbox/bin/python"))
)
