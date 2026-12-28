"""IF 影像端核心 (stain_quant_image v0)：核分割、逐細胞量測、陽性判定、雙陽性、面積分率。

輸出的 per-cell 表欄位與 analysis.stain_quant 統計層相容（加上 group/animal/section/field
後即可餵給 analyze_proportion）。統計層與宣告閘門目前「記錄但不運行」，本模組不呼叫它們。

限制（務必隨結果引用）：
- 陽性判定是三態（1/0/NaN=UNKNOWN）的啟發式，不是校準機率；未經 ground truth 驗證。
- 影像若無 µm/px 校準，所有尺寸參數以像素為單位。
- 8-bit 影像的飽和（=255）會截斷強度；qc 會報飽和比例。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
from scipy import ndimage as ndi
from skimage import filters, measure, morphology, segmentation


AREA_SWEEP_GRID = (5, 10, 20, 40, 60, 80, 120, 160, 200)  # 8-bit 絕對強度；其他位元深度請自訂


# ---------------------------------------------------------------- 讀檔
def load_plane(path: str | Path) -> np.ndarray:
    """讀成 2D 陣列。TIFF 多頁／多 series 時取第一個影像平面。"""
    import tifffile

    arr = tifffile.imread(str(path))
    while arr.ndim > 2:
        arr = arr[0]
    return arr


# ---------------------------------------------------------------- 組織遮罩與背景
def tissue_mask(*channels: np.ndarray, sigma: float = 4.0, min_size: int = 500) -> np.ndarray:
    """任一通道平滑後高於低門檻的區域。全空白的視野回傳全 False。"""
    stack = np.max([c.astype(np.float32) for c in channels], axis=0)
    sm = filters.gaussian(stack, sigma=sigma, preserve_range=True)
    if sm.max() < 3:  # 幾乎沒有訊號
        return np.zeros_like(sm, bool)
    thr = max(filters.threshold_otsu(sm) * 0.35, 2.0)
    m = sm > thr
    m = morphology.remove_small_objects(m, min_size)
    return ndi.binary_fill_holes(m)


def signal_to_noise(channel: np.ndarray, mask: np.ndarray | None = None) -> dict:
    """無需 ground truth 的訊噪比估計：Otsu 切前景／背景後取 mean FG / mean BG。

    對齊 Kromp 2020 (S-BSST265) 的定義（該資料集的 Signal/Noise 欄 = mean FG / mean BG），
    差別在於 Kromp 用標註遮罩界定前景，這裡用 Otsu，因此數值不會完全相同，只求單調對應。
    背景為 0 時 snr 回 inf（Kromp 在這種情況也給極大值）。

    **必須在全圖上算，不要傳組織遮罩。** 在 Kromp 79 張上實測：全圖版與該資料集標註的
    Signal/Noise 的 Spearman rho=+0.973、三個分級中位數 3.0／6.0／34.8 分得開；
    若先限制在組織遮罩內，背景被組織本身的亮度灌高，rho 掉到 0.384、三級中位數
    擠成 3.0／3.2／3.7 完全不可用。mask 參數僅保留給刻意只看某區域的呼叫端。
    """
    px = (
        channel[mask].astype(np.float32)
        if mask is not None and mask.any()
        else channel.astype(np.float32).ravel()
    )
    out = {
        "snr": float("nan"),
        "fg_mean": float("nan"),
        "bg_mean": float("nan"),
        "fg_frac": float("nan"),
    }
    if px.size < 100 or px.max() == px.min():
        return out
    thr = float(filters.threshold_otsu(px))
    fg, bg = px[px > thr], px[px <= thr]
    if fg.size == 0 or bg.size == 0:
        return out
    fgm, bgm = float(fg.mean()), float(bg.mean())
    out.update(
        fg_mean=fgm,
        bg_mean=bgm,
        fg_frac=float(fg.size / px.size),
        snr=float("inf") if bgm <= 0 else fgm / bgm,
    )
    return out


def field_quality(
    dapi: np.ndarray,
    tissue: np.ndarray,
    min_snr: float = 4.0,
    min_tissue_frac: float = 0.02,
    max_saturation: float = 0.05,
) -> dict:
    """視野品質閘門。回傳 pass 與逐項原因；**不丟棄資料**，由呼叫端決定如何處理。

    min_snr 預設 4.0 取自 Kromp 2020 的 S/N 分級下界（該資料集 <4 一類）；
    在本專案的 12 張組織切片評測中，S/N<4 的影像分割 F1 為 0.40–0.76，明顯低於其餘。
    """
    sn = signal_to_noise(dapi)  # 全圖；傳遮罩會讓 snr 失去鑑別力（見 signal_to_noise docstring）
    sat = float((dapi >= (255 if dapi.dtype == np.uint8 else dapi.max())).mean())
    tf = float(tissue.mean())
    reasons = []
    if tf < min_tissue_frac:
        reasons.append(f"tissue_frac {tf:.3f} < {min_tissue_frac}")
    if not np.isnan(sn["snr"]) and sn["snr"] < min_snr:
        reasons.append(f"snr {sn['snr']:.1f} < {min_snr}")
    if np.isnan(sn["snr"]):
        reasons.append("snr_unmeasurable")
    if sat > max_saturation:
        reasons.append(f"saturation {sat:.3f} > {max_saturation}")
    return {
        "pass": not reasons,
        "reasons": reasons,
        "saturation_frac": sat,
        "tissue_frac": tf,
        "thresholds": {
            "min_snr": min_snr,
            "min_tissue_frac": min_tissue_frac,
            "max_saturation": max_saturation,
        },
        **sn,
    }


def background_stats(channel: np.ndarray, exclude: np.ndarray) -> tuple[float, float, float]:
    """在『非細胞』像素上估計背景 (中位數, 穩健SD=MAD×1.4826, p99)。

    8-bit 暗背景常有 MAD=0，此時 SD 不可用；p99 作為雜訊底線，避免門檻退化成 0。
    """
    px = channel[~exclude].astype(np.float32)
    if px.size < 100:
        return float("nan"), float("nan"), float("nan")
    med = float(np.median(px))
    sd = float(1.4826 * np.median(np.abs(px - med)))
    return med, sd, float(np.percentile(px, 99))


# ---------------------------------------------------------------- 核分割
_CP = {}


CELLPOSE_MODEL = "cpsam_v2"  # cellpose 4.x 預設；4.x 已移除舊的 `nuclei` 模型


def _cellpose(gpu: bool, pretrained_model: str = CELLPOSE_MODEL):
    """載入並快取 cellpose 模型。模型名稱明寫，不依賴套件預設值（會隨版本改變）。"""
    key = (gpu, pretrained_model)
    if key not in _CP:
        from cellpose import models

        _CP[key] = models.CellposeModel(gpu=gpu, pretrained_model=pretrained_model)
    return _CP[key]


def segment_nuclei(
    dapi: np.ndarray,
    method: str = "cellpose",
    diameter: float | None = None,
    min_area: int = 20,
    gpu: bool = True,
    min_distance: int = 5,
) -> np.ndarray:
    """回傳整數 label mask（0=背景）。method: 'cellpose' | 'classical'。"""
    if method == "cellpose":
        model = _cellpose(gpu)
        masks, _, _ = model.eval(dapi, diameter=diameter)
        lab = np.asarray(masks, dtype=np.int32)
    elif method == "classical":
        sm = filters.gaussian(dapi.astype(np.float32), sigma=1.0, preserve_range=True)
        if sm.max() < 3:
            return np.zeros(dapi.shape, np.int32)
        fg = sm > filters.threshold_local(sm, 51, offset=0)
        fg &= sm > max(filters.threshold_otsu(sm) * 0.5, 3.0)
        fg = morphology.remove_small_objects(
            morphology.binary_opening(fg, morphology.disk(1)), min_area
        )
        dist = ndi.distance_transform_edt(fg)
        peaks = measure.label(morphology.h_maxima(filters.gaussian(dist, 1.0), 0.5))
        lab = segmentation.watershed(-dist, peaks, mask=fg).astype(np.int32)
    else:
        raise ValueError(f"unknown method {method!r}")
    return _drop_small(lab, min_area)


def _drop_small(lab: np.ndarray, min_area: int) -> np.ndarray:
    if lab.max() == 0:
        return lab
    areas = np.bincount(lab.ravel())
    small = np.where(areas < min_area)[0]
    small = small[small != 0]
    if small.size:
        lab = lab.copy()
        lab[np.isin(lab, small)] = 0
        lab, _, _ = segmentation.relabel_sequential(lab)
    return lab.astype(np.int32)


def match_objects(lab_a: np.ndarray, lab_b: np.ndarray, iou_thr: float = 0.5) -> dict:
    """物件層級比對兩個分割（一對一貪婪配對，IoU ≥ iou_thr 才算匹配）。

    不需要 ground truth：用來量化兩種方法或兩組參數的一致性。
    回傳 n_a、n_b、matched、only_a、only_b，以及以 a 為參考的 precision/recall 式指標。
    """
    na, nb = int(lab_a.max()), int(lab_b.max())
    if na == 0 or nb == 0:
        return {
            "n_a": na,
            "n_b": nb,
            "matched": 0,
            "only_a": na,
            "only_b": nb,
            "frac_a_matched": float("nan") if na == 0 else 0.0,
            "frac_b_matched": float("nan") if nb == 0 else 0.0,
            "iou_thr": iou_thr,
        }
    both = (lab_a > 0) & (lab_b > 0)
    pair = lab_a[both].astype(np.int64) * (nb + 1) + lab_b[both].astype(np.int64)
    keys, inter = np.unique(pair, return_counts=True)
    ia, ib = keys // (nb + 1), keys % (nb + 1)
    area_a = np.bincount(lab_a.ravel(), minlength=na + 1)
    area_b = np.bincount(lab_b.ravel(), minlength=nb + 1)
    iou = inter / (area_a[ia] + area_b[ib] - inter)
    used_a, used_b, matched = set(), set(), 0
    for k in np.argsort(-iou):
        if iou[k] < iou_thr:
            break
        if ia[k] in used_a or ib[k] in used_b:
            continue
        used_a.add(int(ia[k]))
        used_b.add(int(ib[k]))
        matched += 1
    return {
        "n_a": na,
        "n_b": nb,
        "matched": matched,
        "only_a": na - matched,
        "only_b": nb - matched,
        "frac_a_matched": matched / na,
        "frac_b_matched": matched / nb,
        "iou_thr": iou_thr,
    }


CONSENSUS_DIAMETERS = (None, 12.0, 17.0, 24.0)


def consensus_votes(
    runs: Sequence[np.ndarray], reference: int = 0, iou_thr: float = 0.5
) -> pd.DataFrame:
    """對多個分割結果投票：參考分割的每個物件，在其他分割中有幾個 IoU≥iou_thr 的對應物件。

    參考分割自己算一票，所以票數範圍是 1..len(runs)。與影像無關，純遮罩運算。
    """
    if not runs:
        raise ValueError("runs 不可為空")
    ref = runs[reference]
    n = int(ref.max())
    if n == 0:
        return pd.DataFrame({"label": np.array([], int), "votes": np.array([], int)})
    votes = np.ones(n + 1, int)
    votes[0] = 0
    for i, other in enumerate(runs):
        if i == reference or int(other.max()) == 0:
            continue
        nb = int(other.max())
        both = (ref > 0) & (other > 0)
        if not both.any():
            continue
        pair = ref[both].astype(np.int64) * (nb + 1) + other[both].astype(np.int64)
        keys, inter = np.unique(pair, return_counts=True)
        ia, ib = keys // (nb + 1), keys % (nb + 1)
        iou = inter / (
            np.bincount(ref.ravel(), minlength=n + 1)[ia]
            + np.bincount(other.ravel(), minlength=nb + 1)[ib]
            - inter
        )
        used_a, used_b = set(), set()
        for k in np.argsort(-iou):
            if iou[k] < iou_thr:
                break
            if ia[k] in used_a or ib[k] in used_b:
                continue
            used_a.add(int(ia[k]))
            used_b.add(int(ib[k]))
            votes[ia[k]] += 1
    return pd.DataFrame({"label": np.arange(1, n + 1), "votes": votes[1:]})


def apply_votes(labels: np.ndarray, votes: pd.DataFrame, min_votes: int) -> np.ndarray:
    """只保留票數 >= min_votes 的物件，並重新編號。"""
    keep = votes.label[votes.votes >= min_votes].to_numpy()
    out = labels.copy()
    out[~np.isin(out, keep)] = 0
    out, _, _ = segmentation.relabel_sequential(out)
    return out.astype(np.int32)


def segment_nuclei_consensus(
    dapi: np.ndarray,
    diameters: Sequence[float | None] = CONSENSUS_DIAMETERS,
    min_votes: int = 4,
    iou_thr: float = 0.5,
    gpu: bool = True,
    reference: int = 0,
) -> tuple[np.ndarray, pd.DataFrame]:
    """多直徑 cellpose 集成：只保留在多個直徑設定下都被找到的核（借自 MCseg 的多 pass 想法）。

    以 diameters[reference] 的分割為骨幹，對每個物件數它在其他設定中有幾個 IoU≥iou_thr 的
    對應物件；支持數 < min_votes 的物件視為不穩定而剔除。目的是壓低過度分割，代價是 recall
    略降——兩者都會在回傳的票數表裡攤開，不替使用者選。

    在 Kromp 12 張組織切片上實測（IoU≥0.5）：min_votes=4（四個直徑一致）把 precision 由
    0.759 拉到 0.797、計數偏差由 +1.14× 降到 +1.05×，recall 由 0.866 降到 0.838，
    F1 0.809→0.817。代價是 cellpose 要跑 len(diameters) 次。
    **不是每張都改善**：低訊噪影像會變差（如 GNB_6 F1 0.61→0.49）。

    回傳 (篩選後的 label mask, 每個參考物件的票數表)。
    """
    if not 1 <= min_votes <= len(diameters):
        raise ValueError(f"min_votes 必須在 1..{len(diameters)}")
    runs = [segment_nuclei(dapi, method="cellpose", diameter=d, gpu=gpu) for d in diameters]
    votes = consensus_votes(runs, reference=reference, iou_thr=iou_thr)
    return apply_votes(runs[reference], votes, min_votes), votes


# ---------------------------------------------------------------- 逐細胞量測
def measure_cells(
    labels: np.ndarray,
    channels: Mapping[str, np.ndarray],
    ring_px: int = 4,
) -> pd.DataFrame:
    """每顆核一列：面積、位置、是否碰邊，以及每個通道在核內與核周環的平均強度。

    環（ring）讓胞質／膜標記也能量測；環不含任何核像素。
    """
    n = int(labels.max())
    if n == 0:
        cols = ["label", "area", "cy", "cx", "touches_border"]
        for c in channels:
            cols += [f"nuc_{c}", f"ring_{c}"]
        cols += [
            "nuc_n_pixels",
            "ring_n_pixels",
            "nuc_measurement_reason",
            "ring_measurement_reason",
        ]
        for c in channels:
            cols += [f"nuc_sum_{c}", f"ring_sum_{c}"]
        table = pd.DataFrame(columns=cols)
        table.attrs["measurement_masks"] = _measurement_mask_receipt(labels, np.zeros_like(labels))
        return table
    idx = np.arange(1, n + 1)
    props = measure.regionprops(labels)
    H, W = labels.shape
    rows = {
        "label": idx,
        "area": [p.area for p in props],
        "cy": [p.centroid[0] for p in props],
        "cx": [p.centroid[1] for p in props],
        "touches_border": [
            p.bbox[0] == 0 or p.bbox[1] == 0 or p.bbox[2] == H or p.bbox[3] == W for p in props
        ],
    }
    expanded = segmentation.expand_labels(labels, distance=ring_px)
    ring = np.where(labels == 0, expanded, 0)
    for name, ch in channels.items():
        ch = ch.astype(np.float32)
        rows[f"nuc_{name}"] = ndi.mean(ch, labels, idx)
        rows[f"ring_{name}"] = ndi.mean(ch, ring, idx)
    # Additive only: existing means above retain their exact float32/ndi path.
    nucleus_counts = np.bincount(labels.ravel(), minlength=n + 1)[1:]
    ring_counts = np.bincount(ring.ravel(), minlength=n + 1)[1:]
    rows["nuc_n_pixels"] = nucleus_counts
    rows["ring_n_pixels"] = ring_counts
    rows["nuc_measurement_reason"] = np.where(nucleus_counts > 0, "", "EMPTY_COMPARTMENT")
    rows["ring_measurement_reason"] = np.where(ring_counts > 0, "", "EMPTY_COMPARTMENT")
    for name, ch in channels.items():
        # scipy.ndimage.sum accumulates these same float32 pixels into float64.
        ch = ch.astype(np.float32)
        rows[f"nuc_sum_{name}"] = np.where(nucleus_counts > 0, ndi.sum(ch, labels, idx), np.nan)
        rows[f"ring_sum_{name}"] = np.where(ring_counts > 0, ndi.sum(ch, ring, idx), np.nan)
    table = pd.DataFrame(rows)
    table.attrs["measurement_masks"] = _measurement_mask_receipt(labels, ring)
    return table


def _measurement_mask_receipt(labels, ring):
    import hashlib

    return {
        "hash_encoding": "C-order int32 bytes; shape recorded separately",
        "shape_yx": list(labels.shape),
        "nucleus_sha256": hashlib.sha256(
            np.ascontiguousarray(labels, dtype=np.int32).tobytes()
        ).hexdigest(),
        "ring_sha256": hashlib.sha256(
            np.ascontiguousarray(ring, dtype=np.int32).tobytes()
        ).hexdigest(),
    }


# ---------------------------------------------------------------- 陽性判定（三態）
@dataclass(frozen=True)
class CallParams:
    """陽性判定參數。threshold=None 時用 Otsu（對背景扣除後的細胞訊號）。"""

    compartment: str = "nucleus"  # 'nucleus' | 'ring'
    threshold: float | None = None
    band_frac: float = 0.15  # 距門檻 ±band_frac×門檻 內判為 UNKNOWN
    min_area: int = 20
    max_area: int = 2000
    drop_border: bool = True


def classify_positive(
    cells: pd.DataFrame, channel: str, bg: float, params: CallParams = CallParams()
) -> tuple[pd.DataFrame, float]:
    """加上 <channel>_signal / <channel>_pos（1/0/NaN）/ <channel>_reason。回傳 (表, 使用的門檻)。"""
    col = ("nuc_" if params.compartment == "nucleus" else "ring_") + channel
    df = cells.copy()
    sig = df[col] - (0.0 if not np.isfinite(bg) else bg)
    df[f"{channel}_signal"] = sig

    ok = (df.area >= params.min_area) & (df.area <= params.max_area)
    if params.drop_border:
        ok &= ~df.touches_border
    thr = params.threshold
    if thr is None:
        s = sig[ok].dropna()
        thr = (
            float(filters.threshold_otsu(s.to_numpy()))
            if len(s) >= 10 and s.nunique() > 1
            else float("nan")
        )

    pos = pd.Series(np.nan, index=df.index, dtype=float)
    reason = pd.Series("", index=df.index, dtype=object)
    if np.isfinite(thr):
        band = params.band_frac * abs(thr)
        pos[ok & (sig > thr + band)] = 1.0
        pos[ok & (sig < thr - band)] = 0.0
        in_band = ok & (sig.sub(thr).abs() <= band)
        reason[in_band] = "near_threshold"
    else:
        reason[ok] = "no_threshold"
    reason[ok & sig.isna()] = "no_signal"
    reason[~ok] = np.where(
        df.touches_border[~ok] & params.drop_border,
        "border",
        np.where(df.area[~ok] < params.min_area, "too_small", "too_large"),
    )
    df[f"{channel}_pos"] = pos
    df[f"{channel}_reason"] = reason
    return df, float(thr)


def pooled_threshold(
    cell_tables: Sequence[pd.DataFrame],
    channel: str,
    bgs: Sequence[float],
    params: CallParams = CallParams(),
) -> float:
    """跨多個視野合併背景扣除後的細胞訊號，求一個共用 Otsu 門檻。

    每個視野的 bg 各自扣除；回傳的門檻是扣背景後的訊號門檻，傳給 CallParams(threshold=...)。
    """
    col = ("nuc_" if params.compartment == "nucleus" else "ring_") + channel
    sigs = []
    for df, bg in zip(cell_tables, bgs):
        ok = (df.area >= params.min_area) & (df.area <= params.max_area)
        if params.drop_border:
            ok &= ~df.touches_border
        sigs.append((df.loc[ok, col] - (0.0 if not np.isfinite(bg) else bg)).dropna())
    s = pd.concat(sigs) if sigs else pd.Series(dtype=float)
    if len(s) < 10 or s.nunique() < 2:
        return float("nan")
    return float(filters.threshold_otsu(s.to_numpy()))


def double_positive_table(cells: pd.DataFrame, a: str, b: str) -> dict:
    """雙陽性計數與三種分母下的比例。任一通道 UNKNOWN 的細胞不入四象限，單獨計數。"""
    pa, pb = cells[f"{a}_pos"], cells[f"{b}_pos"]
    known = pa.notna() & pb.notna()
    n = int(known.sum())
    q = {
        f"{a}+{b}+": int(((pa == 1) & (pb == 1) & known).sum()),
        f"{a}+{b}-": int(((pa == 1) & (pb == 0) & known).sum()),
        f"{a}-{b}+": int(((pa == 0) & (pb == 1) & known).sum()),
        f"{a}-{b}-": int(((pa == 0) & (pb == 0) & known).sum()),
    }
    both = q[f"{a}+{b}+"]
    na_pos = both + q[f"{a}+{b}-"]
    nb_pos = both + q[f"{a}-{b}+"]
    div = lambda x, y: x / y if y else float("nan")  # noqa: E731
    return {
        **q,
        "n_known_both": n,
        "n_unknown_either": int((~known).sum()),
        "frac_of_all_known": div(both, n),
        f"frac_of_{a}+": div(both, na_pos),
        f"frac_of_{b}+": div(both, nb_pos),
    }


# ---------------------------------------------------------------- 面積分率
def area_fraction(
    channel: np.ndarray,
    mask: np.ndarray,
    bg: float,
    threshold: float | None = None,
    k_sd: float = 3.0,
    bg_sd: float = float("nan"),
    bg_p99: float = float("nan"),
) -> tuple[float, float]:
    """組織遮罩內，高於門檻的像素比例。

    threshold=None 時用 max(背景中位數 + k_sd×背景SD, 背景p99)（需 bg_sd；p99 為雜訊底線）。
    回傳 (比例, 使用的絕對門檻)。
    """
    if mask.sum() == 0:
        return float("nan"), float("nan")
    if threshold is None:
        if not np.isfinite(bg_sd):
            raise ValueError("未提供 threshold 時需要 bg_sd")
        threshold = bg + k_sd * bg_sd
        if np.isfinite(bg_p99):
            threshold = max(threshold, bg_p99)
    return float((channel[mask] > threshold).mean()), float(threshold)


def area_fraction_sweep(
    channel: np.ndarray, mask: np.ndarray, thresholds: Sequence[float]
) -> pd.DataFrame:
    """多個絕對門檻下的面積分率；單一門檻不可靠時一眼看得出來。"""
    vals = channel[mask]
    return pd.DataFrame(
        {
            "threshold": list(thresholds),
            "area_fraction": [
                float((vals > t).mean()) if vals.size else np.nan for t in thresholds
            ],
        }
    )


# ---------------------------------------------------------------- 整合
@dataclass
class TileResult:
    labels: np.ndarray
    cells: pd.DataFrame
    tissue: np.ndarray
    qc: dict
    thresholds: dict = field(default_factory=dict)
    area_fractions: dict = field(default_factory=dict)  # 單一預設門檻；背景估計不可靠時不可信
    area_sweeps: dict = field(default_factory=dict)  # 多門檻掃描；面積分率請以此為主
    consensus_votes: "pd.DataFrame | None" = None  # consensus=True 時每個物件的票數


def analyze_tile(
    dapi: np.ndarray,
    markers: Mapping[str, np.ndarray],
    method: str = "cellpose",
    params: Mapping[str, CallParams] | None = None,
    diameter: float | None = None,
    gpu: bool = True,
    min_snr: float = 4.0,
    consensus: bool = False,
) -> TileResult:
    """單一視野：核分割 → 量測 → 各標記陽性判定 → 各標記面積分率。

    注意：params 未給 threshold 時，每個視野各自用 Otsu，門檻會隨視野飄動，
    跨視野的比例不可比。跨視野分析請先用 pooled_threshold() 求共用門檻再傳入 CallParams。
    """
    params = params or {}
    chans = {"DAPI": dapi, **markers}
    tm = tissue_mask(*chans.values())
    quality = field_quality(dapi, tm, min_snr=min_snr)
    votes = None
    if consensus:
        labels, votes = segment_nuclei_consensus(dapi, gpu=gpu)
    else:
        labels = segment_nuclei(dapi, method=method, diameter=diameter, gpu=gpu)
    cells = measure_cells(labels, markers)
    near = segmentation.expand_labels(labels, distance=4) > 0

    qc = {
        "n_nuclei": int(labels.max()),
        "tissue_frac": float(tm.mean()),
        "method": "cellpose_consensus" if consensus else method,
        "quality": quality,
        "saturation_frac": {
            n: float((c[tm] >= (255 if c.dtype == np.uint8 else c.max())).mean())
            if tm.any()
            else float("nan")
            for n, c in chans.items()
        },
    }
    thresholds, afs, sweeps = {}, {}, {}
    for name, ch in markers.items():
        bg, sd, p99 = background_stats(ch, exclude=near | ~tm)
        qc.setdefault("background", {})[name] = {"median": bg, "sd": sd, "p99": p99}
        if len(cells):
            cells, thr = classify_positive(cells, name, bg, params.get(name, CallParams()))
            thresholds[name] = thr
        if tm.any() and np.isfinite(sd):
            afs[name] = area_fraction(ch, tm, bg, bg_sd=sd, bg_p99=p99)
        if tm.any():
            sweeps[name] = area_fraction_sweep(ch, tm, AREA_SWEEP_GRID)
    if len(cells):
        for name in markers:
            col = f"{name}_pos"
            if col in cells:
                qc.setdefault("unknown_rate", {})[name] = float(cells[col].isna().mean())
    return TileResult(labels, cells, tm, qc, thresholds, afs, sweeps, votes)


# ---------------------------------------------------------------- 目視檢查用疊圖
def qc_overlay(
    dapi: np.ndarray,
    marker: np.ndarray,
    labels: np.ndarray,
    cells: pd.DataFrame,
    marker_name: str,
    out_path: str | Path,
    crop: tuple[slice, slice] | None = None,
) -> Path:
    """DAPI（藍）＋標記（紅）疊圖；核輪廓 綠=陽性 白=陰性 黃=UNKNOWN。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    crop = crop or (slice(None), slice(None))

    def norm(x):
        x = x.astype(np.float32)
        hi = np.percentile(x, 99.5) or 1.0
        return np.clip(x / hi, 0, 1)

    rgb = np.stack([norm(marker), np.zeros_like(dapi, np.float32), norm(dapi)], -1)
    state = pd.Series(0, index=range(labels.max() + 1))
    if len(cells):
        p = cells.set_index("label")[f"{marker_name}_pos"]
        state.loc[p.index] = np.where(p.isna(), 3, np.where(p == 1, 1, 2))
    lut = np.array([[0, 0, 0], [0, 1, 0], [1, 1, 1], [1, 1, 0]], np.float32)  # bg, pos, neg, unk
    edge = segmentation.find_boundaries(labels, mode="inner")
    col = lut[state.to_numpy()[labels]]
    rgb = np.where(edge[..., None], col, rgb)
    rgb = rgb[crop]
    fig, ax = plt.subplots(figsize=(9, 9 * rgb.shape[0] / rgb.shape[1]))
    ax.imshow(rgb)
    ax.set_axis_off()
    ax.set_title(f"{marker_name}: green=pos white=neg yellow=UNKNOWN", fontsize=9)
    fig.savefig(out_path, dpi=130, bbox_inches="tight")
    plt.close(fig)
    return Path(out_path)
