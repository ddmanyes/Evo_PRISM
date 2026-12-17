"""Offline DNA logos from explicit counts/probabilities; no motif discovery."""

import json
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.textpath import TextPath
from matplotlib.font_manager import FontProperties
from matplotlib.patches import PathPatch
from matplotlib.transforms import Affine2D

BASES = ["A", "C", "G", "T"]
COLORS = dict(A="#16804a", C="#2463c4", G="#d58a00", T="#cf394b")


def compute(df, params):
    required = {"motif_id", "position", *BASES}
    if not required <= set(df.columns):
        raise ValueError("需 motif_id,position,A,C,G,T 欄；富集表不能代替鹼基矩陣")
    kind = params.get("matrix_type")
    if kind not in ("counts", "probabilities"):
        raise ValueError("明列 matrix_type: counts 或 probabilities；不接受 log-odds PWM")
    scale = params.get("logo_scale", "information")
    if scale not in ("information", "probability"):
        raise ValueError("logo_scale 需 information 或 probability")
    d = df.copy()
    if d.motif_id.isna().any() or d.motif_id.astype(str).str.strip().eq("").any():
        raise ValueError("motif_id 不可空白")
    d["motif_id"] = d.motif_id.astype(str)
    if d.motif_id.str.len().gt(100).any():
        raise ValueError("motif_id 最多100字元")
    wanted = params.get("motif_ids")
    if wanted:
        if not set(wanted) <= set(d.motif_id):
            raise ValueError("指定 motif_id 不存在")
        d = d[d.motif_id.isin(wanted)].copy()
    if d.empty or d.motif_id.nunique() > 12:
        raise ValueError("每次明選1至12個motif；不自動截斷")
    d["position"] = pd.to_numeric(d.position, errors="raise")
    if not np.isfinite(d.position).all() or (d.position % 1 != 0).any():
        raise ValueError("position 需連續正整數，從1起")
    if d.duplicated(["motif_id", "position"]).any():
        raise ValueError("motif/position 不可重複")
    result = []
    summaries = []
    for motif, g in d.groupby("motif_id", sort=False):
        g = g.sort_values("position")
        if len(g) > 100 or list(g.position) != list(range(1, len(g) + 1)):
            raise ValueError("每個motif須1至100個連續位置，從1起")
        values = g[BASES].apply(pd.to_numeric, errors="raise").to_numpy(dtype=float)
        if not np.isfinite(values).all() or (values < 0).any():
            raise ValueError("鹼基值需有限非負數")
        totals = values.sum(axis=1)
        if not np.isfinite(totals).all() or (totals <= 0).any():
            raise ValueError("每列總量需有限且大於0")
        if kind == "counts" and (values % 1 != 0).any():
            raise ValueError("counts 需整數；機率請選 probabilities")
        if kind == "probabilities" and not np.allclose(totals, 1, rtol=0, atol=1e-5):
            raise ValueError("probabilities 每列總和需為1（容差1e-5）")
        probs = values / totals[:, None]
        if params.get("reverse_complement", False):
            probs = probs[::-1, ::-1]
            totals = totals[::-1]
        entropy = -(probs * np.log2(np.where(probs > 0, probs, 1))).sum(axis=1)
        bits = np.clip(2 - entropy, 0, 2)
        heights = probs * (bits[:, None] if scale == "information" else 1)
        for i in range(len(g)):
            row = {"motif_id": motif, "position": i + 1, "information_bits": float(bits[i])}
            if kind == "counts":
                row["n_observations"] = float(totals[i])
            for j, b in enumerate(BASES):
                row[b + "_probability"] = float(probs[i, j])
                row[b + "_height"] = float(heights[i, j])
            result.append(row)
        summaries.append(
            {
                "motif_id": motif,
                "width": len(g),
                "total_information_bits": float(bits.sum()),
                "min_observations": float(totals.min()) if kind == "counts" else None,
            }
        )
    return pd.DataFrame(result), summaries


def render(values, params, output):
    groups = list(values.groupby("motif_id", sort=False))
    fig, axes = plt.subplots(len(groups), 1, figsize=(13, 2.5 * len(groups) + 0.7), squeeze=False)
    font = FontProperties(family="DejaVu Sans", weight="bold")
    scale = params.get("logo_scale", "information")
    for ax, (motif, g) in zip(axes[:, 0], groups):
        for _, row in g.iterrows():
            bottom = 0
            for base in sorted(BASES, key=lambda b: row[b + "_height"]):
                h = row[base + "_height"]
                if h <= 1e-12:
                    continue
                glyph = TextPath((0, 0), base, size=1, prop=font)
                box = glyph.get_extents()
                transform = (
                    Affine2D()
                    .translate(-box.x0, -box.y0)
                    .scale(0.88 / box.width, h / box.height)
                    .translate(row.position - 0.44, bottom)
                )
                ax.add_patch(
                    PathPatch(
                        glyph,
                        transform=transform + ax.transData,
                        facecolor=COLORS[base],
                        edgecolor="none",
                    )
                )
                bottom += h
        ax.set(
            xlim=(0.4, len(g) + 0.6),
            ylim=(0, 2.05 if scale == "information" else 1.025),
            ylabel="Information (bits)" if scale == "information" else "Probability",
            xlabel="Position (5\u2032 to 3\u2032)",
        )
        ax.set_title(
            motif + (" | reverse complement" if params.get("reverse_complement") else ""),
            loc="left",
            fontsize=11,
        )
        ax.set_xticks(range(1, len(g) + 1, max(1, len(g) // 30)))
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle("DNA motif sequence logos", fontsize=17)
    fig.text(
        0.5,
        0.012,
        "Letter height = sequence preference; not TF activity or enrichment significance.",
        ha="center",
        fontsize=10,
        color="#444444",
    )
    fig.tight_layout(rect=(0, 0.04, 1, 0.96))
    for ext in ["png", "svg"]:
        fig.savefig(output / ("motif_logo." + ext), dpi=180)
    plt.close(fig)


def run(df, params, out):
    values, summaries = compute(df, params)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    values.to_csv(out / "motif_logo_values.csv", index=False)
    df.to_csv(out / "motif_logo_source.csv", index=False)
    render(values, params, out)
    info = {
        "method": "motif_logo",
        "input_rows": len(df),
        "motifs": summaries,
        "matrix_type": params["matrix_type"],
        "logo_scale": params.get("logo_scale", "information"),
        "reverse_complement": params.get("reverse_complement", False),
        "background": dict.fromkeys(BASES, 0.25),
        "formula": "p = counts / row total (or validated probability); R = 2 + sum(p*log2(p)); height = p*R or p",
        "small_sample_correction": "none",
        "warnings": [
            "字母高度描述序列偏好，不代表TF活性、結合強度或富集顯著性。",
            "資訊量使用均勻背景且未做小樣本修正；counts樣本少時可能高估保守性。",
            "參考資料庫矩陣不是樣本中重新估計的motif；本功能不執行序列掃描或de novo discovery。",
        ],
    }
    (out / "metrics.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2, allow_nan=False)
    )
    return info
