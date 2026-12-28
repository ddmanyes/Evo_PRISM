"""Generic post-mcseg single-cell spatial analysis tools.

Operates on any AnnData h5ad with cell-level annotations (typically the output of
bio_run_mcseg_fullslide/roi's RNA counting step, or any externally-imported
single-cell result registered via bio_register_external_analysis_result).

Extracted as *generic, parameterized* tools from the VisiumHD skin-wound wound-mechanism
bundle (2026-07-21) — see sb project note "VisiumHD skin-wound 傷口機轉分析方法建置進 EP
工具箱 — 規劃". Deliberately does NOT port dataset-specific pieces from that bundle
(manual cluster→cell-type label tables, hardcoded gene panels, hardcoded paths) —
those stay as free-text parameters supplied by the caller.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from config.settings import BIO_DB_ROOT  # noqa: E402
from analysis.tool_registry import register_tool_on_import  # noqa: E402
from analysis.validators import validate_sample_id  # noqa: E402

logger = logging.getLogger("evo_prism.sc_spatial_tools")


def _load_and_filter(h5ad_path: Path, cell_filter: dict | None):
    """Load an h5ad and optionally subset by an obs column's values."""
    import scanpy as sc

    adata = sc.read_h5ad(str(h5ad_path))
    if cell_filter:
        col = cell_filter["obs_column"]
        values = set(cell_filter["values"])
        if col not in adata.obs.columns:
            raise ValueError(
                f"cell_filter.obs_column '{col}' 不在 adata.obs 裡（可用欄位：{list(adata.obs.columns)}）"
            )
        mask = adata.obs[col].astype(str).isin(values)
        if not mask.any():
            raise ValueError(f"cell_filter {cell_filter} 篩不到任何細胞")
        adata = adata[mask].copy()
    return adata


@register_tool_on_import(
    tool_name="run_geneset_score",
    version="1.0.0",
    description=(
        "任意基因模組評分（scanpy score_genes 封裝）。輸入 h5ad + 呼叫端提供的"
        "{模組名: [基因清單]} 字典,可選先用 cell_filter 篩子集(例如只評分某種細胞型別)。"
        "2026-07-21 從VisiumHD skin-wound 傷口機轉 bundle 的巨噬 M1/M2/LAM 極化評分抽出的"
        "泛用版本——基因模組完全由呼叫端提供,不寫死任何特定生物情境。"
    ),
)
def run_geneset_score(
    sample_id: str,
    h5ad_path: str | Path,
    modules: dict[str, list[str]],
    out_dir: str | Path,
    cell_filter: dict | None = None,
    group_by: str | None = None,
    ctrl_size: int = 50,
    counts_layer: str = "counts",
    requested_by: str = "agent",
) -> dict:
    """
    Score cells against arbitrary gene modules using scanpy's score_genes.

    Args:
        h5ad_path: input AnnData, must be under BIO_DB_ROOT.
        modules: {module_name: [gene, ...]}. Genes not present in var_names are
            silently dropped per-module (recorded in the returned dict); a module
            with zero present genes is skipped with a warning, not a hard failure.
        cell_filter: optional {"obs_column": ..., "values": [...]} to subset first
            (e.g. score module only within a specific cell type).
        group_by: optional obs column to include in the output table (e.g. "day",
            "sample") for downstream time-course plotting — not used for scoring
            itself, just carried through to the CSV.
        counts_layer: adata.layers key holding raw counts, re-normalized fresh
            after any cell_filter subsetting (more correct than reusing pre-subset
            normalization). If this layer isn't present, falls back to using .X
            as-is (logged as a warning) — set to "" to skip the lookup entirely
            and always use .X.
        out_dir: must be under BIO_DB_ROOT.

    Returns:
        {"analysis_id", "artifact_ids", "out_csv", "genes_used": {module: [...]},
         "n_cells_scored"}
    """

    import scanpy as sc

    from store.factory import get_store

    validate_sample_id(sample_id)
    h5ad_path = Path(h5ad_path)
    out_dir = Path(out_dir)

    store = get_store()
    if not store.get_sample(sample_id):
        raise ValueError(
            f"sample_id '{sample_id}' 不存在於 sample_registry，請先 bio_register_sample。"
        )
    if not h5ad_path.exists():
        raise FileNotFoundError(f"h5ad_path 不存在：{h5ad_path}")
    for label, p in [("h5ad_path", h5ad_path), ("out_dir", out_dir)]:
        try:
            p.relative_to(BIO_DB_ROOT)
        except ValueError:
            raise ValueError(f"{label} 必須在 BIO_DB_ROOT（{BIO_DB_ROOT}）底下；收到 {p}")
    if not modules:
        raise ValueError("modules 不能是空字典")

    adata = _load_and_filter(h5ad_path, cell_filter)
    n_cells = adata.n_obs
    logger.info(f"run_geneset_score: {n_cells} cells after filter, {len(modules)} modules")

    # Prefer raw counts + fresh normalization if available (matches convention:
    # re-normalizing after subsetting is more correct than reusing pre-subset norm).
    if counts_layer and counts_layer in adata.layers:
        adata.X = adata.layers[counts_layer].copy()
        sc.pp.normalize_total(adata, target_sum=1e4)
        sc.pp.log1p(adata)
    else:
        logger.warning(
            f"run_geneset_score: adata.layers[{counts_layer!r}] 不存在，直接用 .X 現有值評分"
            "（假設已經是合適的正規化狀態）"
        )

    genes_used: dict[str, list[str]] = {}
    for name, genes in modules.items():
        present = [g for g in genes if g in adata.var_names]
        genes_used[name] = present
        if not present:
            logger.warning(f"run_geneset_score: 模組 '{name}' 沒有任何基因出現在 var_names，跳過")
            continue
        sc.tl.score_genes(adata, present, score_name=f"{name}_score", ctrl_size=ctrl_size)

    score_cols = [f"{name}_score" for name in modules if genes_used.get(name)]
    if not score_cols:
        raise ValueError("所有模組都沒有基因出現在 var_names，沒有任何分數可算")

    cols = list(score_cols)
    if group_by:
        if group_by not in adata.obs.columns:
            raise ValueError(f"group_by '{group_by}' 不在 adata.obs 裡")
        cols = [group_by] + cols

    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / "geneset_scores.csv"
    adata.obs[cols].to_csv(out_csv)

    summary = (
        f"Gene-set module 評分：{n_cells:,} 細胞 × {len(score_cols)} 個模組"
        f"（{', '.join(score_cols)}）。"
    )
    params = {
        "h5ad_path": str(h5ad_path),
        "cell_filter": cell_filter,
        "group_by": group_by,
        "ctrl_size": ctrl_size,
        "counts_layer": counts_layer,
        "genes_used": genes_used,
    }

    # 一次性記錄 → history 走 analysis_run seam；artifact 另走專用 DuckDB con 收集 aid 回傳。
    from analysis.run_context import record_completed_run

    analysis_id = record_completed_run(
        sample_id,
        "geneset_score",
        params=params,
        result_path=str(out_csv),
        summary=summary,
        requested_by=requested_by,
        tool_name="run_geneset_score",
    )

    from analysis.artifact_registry import register_artifact
    from config.db_utils import connect_db
    from config.settings import DUCKDB_PATH

    _acon = connect_db(DUCKDB_PATH)
    try:
        aid = register_artifact(
            _acon,
            analysis_id,
            out_csv,
            "table",
            "Gene-set module scores",
            artifact_subtype="geneset_score",
        )
    finally:
        _acon.close()

    logger.info(f"run_geneset_score: analysis_id={analysis_id} {summary}")
    return {
        "analysis_id": analysis_id,
        "artifact_ids": [aid],
        "out_csv": str(out_csv),
        "genes_used": genes_used,
        "n_cells_scored": n_cells,
    }


@register_tool_on_import(
    tool_name="compute_spatial_nn_distance",
    version="1.0.0",
    description=(
        "任意兩群細胞的空間最近鄰距離(cKDTree)。輸入 h5ad + 來源/目標細胞篩選條件,"
        "可選依 group_by 分組獨立計算(例如按 sample 分組,避免跨 capture area 算出"
        "沒有意義的距離)。2026-07-21 從skin-wound bundle 的 SAA3+成纖維↔巨噬距離分析抽出"
        "的泛用版本。\n"
        "⚠️ 注意 obsm['spatial'] 的座標單位因資料而異(mcseg 產出的 h5ad 通常是像素,"
        "不是微米)——實測皮膚傷口資料集是像素(centroid_x_px 尺度),要乘 0.2737 才是 µm。"
        "確定換算比例的話帶 distance_scale/distance_unit 讓輸出直接是有意義的單位,"
        "不確定就留預設(輸出跟 obsm['spatial'] 同單位,自己換算)。"
    ),
)
def compute_spatial_nn_distance(
    sample_id: str,
    h5ad_path: str | Path,
    source_filter: dict,
    target_filter: dict,
    out_dir: str | Path,
    group_by: str | None = None,
    spatial_key: str = "spatial",
    distance_scale: float = 1.0,
    distance_unit: str = "",
    requested_by: str = "agent",
) -> dict:
    """
    For each source cell, compute distance to the nearest target cell.

    Args:
        source_filter / target_filter: {"obs_column": ..., "values": [...]}.
        group_by: obs column (e.g. "sample") to compute distances independently
            within each group. Strongly recommended whenever the h5ad spans
            multiple capture areas/sections — cross-group spatial coordinates are
            usually not comparable.
        spatial_key: adata.obsm key holding 2D coordinates (default "spatial").
        distance_scale: multiply raw distances by this factor before saving —
            obsm['spatial'] is often in pixels, not a physical unit. E.g. for the
            skin-wound bundle's mcseg output, pixel→µm ratio is 0.2737 (derived from
            centroid_x_um / centroid_x_px in adata.obs, if present).
        distance_unit: free-text label for what distance_scale converts to (e.g.
            "µm"), only used for the summary string — purely cosmetic.

    Returns:
        {"analysis_id", "artifact_ids", "out_csv", "n_source_cells", "n_target_cells"}
    """

    import numpy as np
    import scanpy as sc
    from scipy.spatial import cKDTree

    from store.factory import get_store

    validate_sample_id(sample_id)
    h5ad_path = Path(h5ad_path)
    out_dir = Path(out_dir)

    store = get_store()
    if not store.get_sample(sample_id):
        raise ValueError(
            f"sample_id '{sample_id}' 不存在於 sample_registry，請先 bio_register_sample。"
        )
    if not h5ad_path.exists():
        raise FileNotFoundError(f"h5ad_path 不存在：{h5ad_path}")
    for label, p in [("h5ad_path", h5ad_path), ("out_dir", out_dir)]:
        try:
            p.relative_to(BIO_DB_ROOT)
        except ValueError:
            raise ValueError(f"{label} 必須在 BIO_DB_ROOT（{BIO_DB_ROOT}）底下；收到 {p}")

    adata = sc.read_h5ad(str(h5ad_path))
    if spatial_key not in adata.obsm:
        raise ValueError(f"adata.obsm 沒有 '{spatial_key}'（可用：{list(adata.obsm.keys())}）")

    def _mask(f: dict):
        col = f["obs_column"]
        if col not in adata.obs.columns:
            raise ValueError(f"obs_column '{col}' 不在 adata.obs 裡")
        return adata.obs[col].astype(str).isin(set(f["values"])).values

    src_mask = _mask(source_filter)
    tgt_mask = _mask(target_filter)
    if not src_mask.any():
        raise ValueError(f"source_filter {source_filter} 篩不到任何細胞")
    if not tgt_mask.any():
        raise ValueError(f"target_filter {target_filter} 篩不到任何細胞")

    coords = adata.obsm[spatial_key]
    groups = adata.obs[group_by].astype(str).values if group_by else np.full(adata.n_obs, "all")

    distances = np.full(adata.n_obs, np.nan)
    for g in np.unique(groups[src_mask]):
        g_tgt_mask = tgt_mask & (groups == g)
        g_src_mask = src_mask & (groups == g)
        if not g_tgt_mask.any():
            logger.warning(
                f"compute_spatial_nn_distance: group '{g}' 沒有目標細胞，該組來源細胞距離留 NaN"
            )
            continue
        tree = cKDTree(coords[g_tgt_mask])
        d, _ = tree.query(coords[g_src_mask], k=1)
        distances[g_src_mask] = d

    out_df = adata.obs.loc[src_mask, [c for c in [group_by] if c]].copy()
    out_df["nn_distance"] = distances[src_mask] * distance_scale

    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / "spatial_nn_distance.csv"
    out_df.to_csv(out_csv)

    n_source = int(src_mask.sum())
    n_target = int(tgt_mask.sum())
    unit_label = (
        distance_unit
        if distance_unit
        else f"座標單位同 obsm['{spatial_key}']（scale={distance_scale}）"
    )
    summary = (
        f"空間最近鄰距離：{n_source:,} 個來源細胞 → 最近的目標細胞（{n_target:,} 個）"
        f"{'，依 ' + group_by + ' 分組計算' if group_by else ''}。"
        f"中位距離 {out_df['nn_distance'].median():.2f} {unit_label}。"
    )
    params = {
        "h5ad_path": str(h5ad_path),
        "source_filter": source_filter,
        "target_filter": target_filter,
        "group_by": group_by,
        "spatial_key": spatial_key,
        "distance_scale": distance_scale,
        "distance_unit": distance_unit,
    }

    # 一次性記錄 → history 走 analysis_run seam；artifact 另走專用 DuckDB con 收集 aid 回傳。
    from analysis.run_context import record_completed_run

    analysis_id = record_completed_run(
        sample_id,
        "spatial_nn_distance",
        params=params,
        result_path=str(out_csv),
        summary=summary,
        requested_by=requested_by,
        tool_name="compute_spatial_nn_distance",
    )

    from analysis.artifact_registry import register_artifact
    from config.db_utils import connect_db
    from config.settings import DUCKDB_PATH

    _acon = connect_db(DUCKDB_PATH)
    try:
        aid = register_artifact(
            _acon,
            analysis_id,
            out_csv,
            "table",
            "Spatial nearest-neighbor distances",
            artifact_subtype="spatial_nn_distance",
        )
    finally:
        _acon.close()

    logger.info(f"compute_spatial_nn_distance: analysis_id={analysis_id} {summary}")
    return {
        "analysis_id": analysis_id,
        "artifact_ids": [aid],
        "out_csv": str(out_csv),
        "n_source_cells": n_source,
        "n_target_cells": n_target,
    }


# ── 鄰域富集（Squidpy adapter）────────────────────────────────────────────────

_GRAPH_MODES = ("knn", "radius", "delaunay")


def _sha256_file(path: Path) -> str:
    """輸入檔的**內容**雜湊，供凍結與日後重驗。

    與 artifact_registry 的 ``input_data_hash``（path+mtime+size 的變更偵測器）語意不同：
    那個換個路徑或 touch 一下就會變、也不保證內容相同。repo 另有兩份私有的同義實作
    （staged_ingest._sha256、result_delivery._sha256_path），三者合併是獨立的小清理。
    """
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_squidpy_api():
    """固定版本與呼叫介面；上游改名就明確拒絕，不把錯的 kwargs 靜默送進去。

    1.8.4 起 ``nhood_enrichment`` 把 ``seed`` 換成 ``rng`` 且每次 permutation 用獨立
    generator，同 seed 結果不會跨版本重現；1.7 起 ``spatial_neighbors`` 被標 deprecated、
    預定 1.9 移除。本 adapter 針對實際安裝版本撰寫，不宣稱跨版本數值重現。
    """
    import inspect

    import squidpy as sq

    enrichment = set(inspect.signature(sq.gr.nhood_enrichment).parameters)
    neighbors = set(inspect.signature(sq.gr.spatial_neighbors).parameters)
    missing = {"cluster_key", "library_key", "n_perms", "seed"} - enrichment | {
        "spatial_key",
        "library_key",
        "coord_type",
        "n_neighs",
        "radius",
        "delaunay",
    } - neighbors
    if missing:
        raise RuntimeError(
            f"已安裝的 squidpy {sq.__version__} 介面與本 adapter 不符，缺少參數 {sorted(missing)}；"
            "請先確認版本與呼叫方式，不要讓參數靜默被忽略。"
        )
    return sq


def _graph_kwargs(graph: dict) -> dict:
    """把明確的 graph 規格轉成 squidpy kwargs；不提供預設模式。"""
    if not isinstance(graph, dict) or "mode" not in graph:
        raise ValueError(
            'graph 必須明確指定，例如 {"mode":"knn","n_neighs":6}、'
            '{"mode":"radius","radius":30}、{"mode":"delaunay"}；'
            f"可用 mode：{list(_GRAPH_MODES)}。鄰域定義會直接決定結果，不設預設值。"
        )
    mode = graph["mode"]
    if mode not in _GRAPH_MODES:
        raise ValueError(f"未知 graph.mode '{mode}'，可用：{list(_GRAPH_MODES)}")
    extra = set(graph) - {"mode", "n_neighs", "radius"}
    if extra:
        raise ValueError(f"graph 有未支援的欄位：{sorted(extra)}")
    kwargs = {"coord_type": "generic", "set_diag": False, "delaunay": False}
    if mode == "knn":
        n_neighs = graph.get("n_neighs")
        if not isinstance(n_neighs, int) or isinstance(n_neighs, bool) or n_neighs < 1:
            raise ValueError("graph.mode='knn' 需要正整數 n_neighs")
        kwargs["n_neighs"] = n_neighs
    elif mode == "radius":
        radius = graph.get("radius")
        if isinstance(radius, bool) or not isinstance(radius, (int, float)) or radius <= 0:
            raise ValueError("graph.mode='radius' 需要正數 radius（單位同 obsm[spatial_key]）")
        kwargs["radius"] = float(radius)
    else:
        kwargs["delaunay"] = True
    return kwargs


@register_tool_on_import(
    tool_name="bio_compute_neighborhood_enrichment",
    version="1.0.0",
    description=(
        "Squidpy 鄰域富集（permutation z-score）：先依明確指定的 graph 規格建空間鄰域圖，"
        "再對 obs 的類別欄位算 cluster×cluster 的 zscore 與 count。輸出長表、鄰域圖摘要、"
        "熱圖與完整 provenance。\n"
        "⚠️ z-score 不是 p-value，鄰近富集也不是細胞通訊或因果證據；只是『這兩類比隨機排列"
        "更常相鄰』的描述統計。h5ad 橫跨多個 capture area/切片時必須指定 library_key，"
        "否則會建出跨切片、沒有物理意義的邊——本工具會強制要求明確宣告並驗證跨 library 邊為 0。"
    ),
)
def compute_neighborhood_enrichment(
    sample_id: str,
    h5ad_path: str | Path,
    cluster_key: str,
    out_dir: str | Path,
    graph: dict,
    library_key: str | None = None,
    single_library_confirmed: bool = False,
    n_perms: int = 1000,
    seed: int = 0,
    spatial_key: str = "spatial",
    coordinate_unit: str = "",
    cell_filter: dict | None = None,
    requested_by: str = "agent",
) -> dict:
    """Spatial neighborhood enrichment on any cell-level AnnData h5ad.

    Args:
        cluster_key: obs column with the categorical labels to test. Must have no
            missing values — unlabelled cells are refused rather than silently
            dropped, because they change every denominator.
        graph: explicit neighborhood specification; see ``_graph_kwargs``. There is
            deliberately no default: the graph defines the result.
        library_key: obs column separating capture areas/sections. Edges are built
            within each library only. Pass ``single_library_confirmed=True`` instead
            only when the caller has confirmed the file holds one library.
        coordinate_unit: free text recorded in provenance. mcseg h5ad ``obsm['spatial']``
            is usually pixels, not µm; this tool does not convert, it only records.

    Returns:
        dict with analysis_id, artifact_ids, out_csv, graph summary and figure markdown.
    """
    import json

    import matplotlib
    import numpy as np
    import pandas as pd

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from analysis.viz_utils import file_to_b64_md
    from store.factory import get_store

    # 先做不需要任何相依或 I/O 的參數檢查，再查版本、最後才碰 DB 與大檔：
    # 否則缺 squidpy 的環境連參數契約都測不到，而且會為了必敗的呼叫去載 GB 級 h5ad。
    graph_kwargs = _graph_kwargs(graph)
    if isinstance(n_perms, bool) or not isinstance(n_perms, int) or n_perms < 1:
        raise ValueError("n_perms 需為正整數")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed 需為整數，且必須明確給定以便重現")
    validate_sample_id(sample_id)
    h5ad_path = Path(h5ad_path)
    out_dir = Path(out_dir)
    for label, path in [("h5ad_path", h5ad_path), ("out_dir", out_dir)]:
        try:
            path.relative_to(BIO_DB_ROOT)
        except ValueError:
            raise ValueError(f"{label} 必須在 BIO_DB_ROOT（{BIO_DB_ROOT}）底下；收到 {path}")
    if not h5ad_path.exists():
        raise FileNotFoundError(f"h5ad_path 不存在：{h5ad_path}")

    sq = _require_squidpy_api()
    store = get_store()
    if not store.get_sample(sample_id):
        raise ValueError(
            f"sample_id '{sample_id}' 不存在於 sample_registry，請先 bio_register_sample。"
        )
    adata = _load_and_filter(h5ad_path, cell_filter)
    if spatial_key not in adata.obsm:
        raise ValueError(f"adata.obsm 沒有 '{spatial_key}'（可用：{list(adata.obsm.keys())}）")
    coords = np.asarray(adata.obsm[spatial_key])
    if coords.ndim != 2 or coords.shape[1] < 2:
        raise ValueError(f"obsm['{spatial_key}'] 需為 2D 座標，收到 shape={coords.shape}")
    if not np.isfinite(coords[:, :2]).all():
        raise ValueError(f"obsm['{spatial_key}'] 含非有限座標，請先處理，不自動丟棄細胞")
    if cluster_key not in adata.obs.columns:
        raise ValueError(
            f"cluster_key '{cluster_key}' 不在 adata.obs 裡（可用：{list(adata.obs.columns)}）"
        )

    labels = adata.obs[cluster_key]
    if labels.isna().any():
        raise ValueError(
            f"cluster_key '{cluster_key}' 有 {int(labels.isna().sum())} 個缺值；"
            "未標註細胞會改變所有分母，請先用 cell_filter 明確排除或補標，不自動丟棄。"
        )
    categories = sorted(labels.astype(str).unique())
    if len(categories) < 2:
        raise ValueError(
            f"cluster_key '{cluster_key}' 只有 {len(categories)} 個類別，鄰域富集需要至少 2 類"
        )
    adata.obs[cluster_key] = pd.Categorical(labels.astype(str), categories=categories)

    if library_key is None:
        if not single_library_confirmed:
            raise ValueError(
                "未指定 library_key。若此 h5ad 橫跨多個 capture area/切片，必須指定分隔欄位，"
                "否則會建出跨切片的邊；確認只有單一 library 時請明確傳 single_library_confirmed=True。"
            )
        library_values = np.full(adata.n_obs, "single")
    else:
        if library_key not in adata.obs.columns:
            raise ValueError(f"library_key '{library_key}' 不在 adata.obs 裡")
        library_values = adata.obs[library_key].astype(str).values
        adata.obs[library_key] = pd.Categorical(library_values)

    sq.gr.spatial_neighbors(adata, spatial_key=spatial_key, library_key=library_key, **graph_kwargs)
    connectivity = adata.obsp["spatial_connectivities"].tocoo()
    cross_library_edges = int(
        (library_values[connectivity.row] != library_values[connectivity.col]).sum()
    )
    if cross_library_edges:
        raise RuntimeError(
            f"鄰域圖出現 {cross_library_edges} 條跨 library 邊，拒絕採用此結果；"
            "請確認 library_key 正確。"
        )
    degrees = np.asarray((adata.obsp["spatial_connectivities"] > 0).sum(axis=1)).ravel()
    isolated = int((degrees == 0).sum())

    sq.gr.nhood_enrichment(
        adata,
        cluster_key=cluster_key,
        library_key=library_key,
        n_perms=n_perms,
        seed=seed,
        show_progress_bar=False,
        n_jobs=1,
    )
    result = adata.uns[f"{cluster_key}_nhood_enrichment"]
    zscore = np.asarray(result["zscore"], dtype=float)
    count = np.asarray(result["count"], dtype=float)

    rows = []
    for i, first in enumerate(categories):
        for j, second in enumerate(categories):
            rows.append(
                {
                    "cluster_a": first,
                    "cluster_b": second,
                    "zscore": zscore[i, j],
                    "count": count[i, j],
                }
            )
    long_table = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / "neighborhood_enrichment.csv"
    long_table.to_csv(out_csv, index=False)

    per_category = {c: int((labels.astype(str) == c).sum()) for c in categories}
    provenance = {
        "squidpy_version": sq.__version__,
        "graph": dict(graph),
        "graph_kwargs": graph_kwargs,
        "cluster_key": cluster_key,
        "category_order": categories,
        "cells_per_category": per_category,
        "library_key": library_key,
        "libraries": sorted(set(library_values.tolist())),
        "single_library_confirmed": single_library_confirmed,
        "n_cells": int(adata.n_obs),
        "n_edges": int(connectivity.nnz),
        "cross_library_edges": cross_library_edges,
        "isolated_cells": isolated,
        "n_perms": n_perms,
        "seed": seed,
        "spatial_key": spatial_key,
        "coordinate_unit": coordinate_unit or "UNDECLARED",
        "cell_filter": cell_filter,
        "input_h5ad_sha256_content": _sha256_file(h5ad_path),
        "input_data_hash_note": "artifact 另記 registry 的 input_data_hash（path+mtime+size 變更偵測器，非內容雜湊）",
        "nan_or_inf_zscores": int((~np.isfinite(zscore)).sum()),
        "limits": [
            "zscore 是 permutation 統計量，不是 p-value，也未做多重比較校正",
            "鄰近富集不是細胞通訊或因果證據",
            "座標單位依資料而異，本工具只記錄不換算",
            "稀有類別的 count 分母小，zscore 不穩定，需看 cells_per_category",
            f"seed 語意固定於 squidpy {sq.__version__}；1.8.4 起改用 rng，數值不跨版本重現",
        ],
    }
    out_json = out_dir / "neighborhood_enrichment_provenance.json"
    out_json.write_text(json.dumps(provenance, indent=2, ensure_ascii=False), encoding="utf-8")

    figure, axis = plt.subplots(figsize=(1.1 * len(categories) + 2, 1.0 * len(categories) + 1.5))
    finite = zscore[np.isfinite(zscore)]
    limit = float(np.abs(finite).max()) if finite.size else 1.0
    image = axis.imshow(zscore, cmap="RdBu_r", vmin=-limit, vmax=limit)
    axis.set_xticks(range(len(categories)), categories, rotation=90, fontsize=7)
    axis.set_yticks(range(len(categories)), categories, fontsize=7)
    axis.set_title(
        f"Neighborhood enrichment z-score\n{cluster_key} · {graph['mode']} · n_perms={n_perms}",
        fontsize=9,
    )
    figure.colorbar(image, ax=axis, shrink=0.8)
    out_png = out_dir / "neighborhood_enrichment_heatmap.png"
    figure.savefig(out_png, dpi=150, bbox_inches="tight")
    plt.close(figure)

    top = long_table[long_table["cluster_a"] != long_table["cluster_b"]].nlargest(1, "zscore")
    strongest = (
        f"最高異類配對 {top.iloc[0]['cluster_a']}↔{top.iloc[0]['cluster_b']}"
        f"（z={top.iloc[0]['zscore']:.1f}）"
        if len(top)
        else "無異類配對"
    )
    summary = (
        f"鄰域富集：{adata.n_obs:,} 細胞 × {len(categories)} 類，{graph['mode']} 圖、"
        f"{connectivity.nnz:,} 條邊、{isolated:,} 個孤立點、n_perms={n_perms}。{strongest}。"
        "z-score 非 p-value，不代表細胞通訊。"
    )
    params = {
        "h5ad_path": str(h5ad_path),
        "cluster_key": cluster_key,
        "graph": dict(graph),
        "library_key": library_key,
        "single_library_confirmed": single_library_confirmed,
        "n_perms": n_perms,
        "seed": seed,
        "spatial_key": spatial_key,
        "coordinate_unit": coordinate_unit,
        "cell_filter": cell_filter,
    }

    # 一次性記錄 → history 走 analysis_run seam；artifact 另走專用 DuckDB con 收集 aid 回傳。
    from analysis.run_context import record_completed_run

    analysis_id = record_completed_run(
        sample_id,
        "neighborhood_enrichment",
        params=params,
        result_path=str(out_csv),
        summary=summary,
        requested_by=requested_by,
        tool_name="compute_neighborhood_enrichment",
    )

    from analysis.artifact_registry import register_artifact
    from config.db_utils import connect_db
    from config.settings import DUCKDB_PATH

    artifact_ids = []
    _acon = connect_db(DUCKDB_PATH)
    try:
        for path, kind, label, subtype in [
            (
                out_csv,
                "table",
                "Neighborhood enrichment zscore/count long table",
                "neighborhood_enrichment",
            ),
            (
                out_json,
                "table",
                "Neighborhood enrichment provenance",
                "neighborhood_enrichment_provenance",
            ),
            (
                out_png,
                "figure",
                "Neighborhood enrichment z-score heatmap",
                "neighborhood_enrichment_heatmap",
            ),
        ]:
            artifact_ids.append(
                register_artifact(
                    _acon,
                    analysis_id,
                    path,
                    kind,
                    label,
                    artifact_subtype=subtype,
                    input_paths=[h5ad_path],
                    producing_fn=compute_neighborhood_enrichment,
                )
            )
    finally:
        _acon.close()

    logger.info(f"compute_neighborhood_enrichment: analysis_id={analysis_id} {summary}")
    return {
        "analysis_id": analysis_id,
        "artifact_ids": artifact_ids,
        "out_csv": str(out_csv),
        "out_provenance_json": str(out_json),
        "figure_md": file_to_b64_md(out_png, "Neighborhood enrichment z-score"),
        "n_cells": int(adata.n_obs),
        "n_edges": int(connectivity.nnz),
        "isolated_cells": isolated,
        "cross_library_edges": cross_library_edges,
        "category_order": categories,
        "squidpy_version": sq.__version__,
    }
