"""Bounded, offline regulation analyses. Source-specific claims stay in source records."""

from pathlib import Path
import json
import numpy as np
import pandas as pd
from scipy import stats
from scipy.cluster.hierarchy import linkage, fcluster
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

MODES = {
    "motif_logo": "DNA motif ATCG 序列標誌圖",
    "matrix_qc": "表達矩陣 QC / PCA / 樣本相關",
    "heatmap": "矩陣熱圖重繪",
    "timecourse": "基因／TF 時序均值與曲線",
    "tf_ulm": "帶符號調控網絡 ULM 活性",
    "modules": "共表達階層分群",
    "geneset": "基因集平均 Z-score",
    "multiomics": "RNA–蛋白同時間點相關",
    "network": "既有網絡邊視覺化",
    "motif_sweep": "既有 FIMO / Fisher 完整閾值曲線",
    "scatter": "數值表格散點圖",
    "fisher": "前景／背景命中數 Fisher 檢定",
}


def read_table(path):
    path = Path(path)
    if path.stat().st_size > 128 * 1024**2:
        raise ValueError("表格上限128 MiB")
    import csv

    sep = "\t" if path.suffix.lower() == ".tsv" else ","
    with path.open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f, delimiter=sep))
    if len(header) != len(set(header)):
        raise ValueError("重複欄位名稱")
    df = pd.read_csv(path, sep=sep, encoding="utf-8-sig", nrows=100001)
    if len(df) > 100000 or df.shape[1] > 1000:
        raise ValueError("最多100000列與1000欄")
    return df


def matrix(df, p):
    if df.shape[1] < 3:
        raise ValueError("矩陣第一欄為唯一ID，至少兩個數值欄")
    ids = df.iloc[:, 0]
    if ids.isna().any() or ids.astype(str).duplicated().any():
        raise ValueError("矩陣ID需非空且唯一")
    m = df.iloc[:, 1:].apply(pd.to_numeric, errors="raise")
    m.index = ids.astype(str)
    if p.get("transpose"):
        m = m.T
    if not np.isfinite(m.to_numpy()).all():
        raise ValueError("矩陣缺值或非有限數值，請先處理並記錄")
    if p.get("columns"):
        if not set(p["columns"]) <= set(m.columns):
            raise ValueError("指定樣本欄不存在")
        m = m.loc[:, p["columns"]]
    if p.get("transform", "none") == "log1p":
        if (m < 0).any().any():
            raise ValueError("負數資料不能log1p")
        m = np.log1p(m)
    if m.shape[0] < 2 or m.shape[1] < 2:
        raise ValueError("矩陣至少2列2欄")
    if m.shape[1] > 300:
        raise ValueError("矩陣最多300個樣本，請明列columns")
    return m


def zscore(m):
    sd = m.std(axis=1, ddof=0).replace(0, np.nan)
    return m.sub(m.mean(axis=1), axis=0).div(sd, axis=0).fillna(0)


def savefig(fig, out, name):
    fig.tight_layout()
    fig.savefig(out / name, dpi=130, bbox_inches="tight")
    plt.close(fig)


def heat(m, out, name="heatmap.png"):
    fig, ax = plt.subplots(
        figsize=(min(16, max(6, len(m.columns) * 0.26)), min(14, max(4, len(m) * 0.23)))
    )
    im = ax.imshow(m.to_numpy(), aspect="auto", cmap="RdBu_r")
    fig.colorbar(im, ax=ax)
    ax.set_xticks(range(len(m.columns)), m.columns, rotation=90, fontsize=7)
    ax.set_yticks(range(len(m)), m.index, fontsize=7)
    savefig(fig, out, name)


def run(mode, df, p, out, secondary=None):
    if mode == "motif_logo":
        from analysis.motif_logo import run as run_logo

        return run_logo(df, p, out)
    if mode not in MODES:
        raise ValueError("未知分析方法")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    info = {"method": mode, "input_rows": len(df), "input_columns": len(df.columns), "warnings": []}

    def table(x, name):
        x.to_csv(out / name, index=True, index_label=x.index.name or "id", na_rep="NA")

    if mode in {"matrix_qc", "heatmap", "timecourse", "tf_ulm", "modules", "geneset", "multiomics"}:
        m = matrix(df, p)
        info.update(features=len(m), samples=len(m.columns))
        if mode in {"matrix_qc", "heatmap"}:
            n = p.get("top_n", 40)
            selected = m.var(axis=1).nlargest(n).index
            table(m.loc[selected], "selected_matrix.csv")
            heat(zscore(m.loc[selected]), out)
            info["selection"] = "highest variance; display subset only"
            info["constant_features"] = int((m.std(axis=1) == 0).sum())
            if mode == "matrix_qc":
                table(
                    pd.DataFrame(
                        {"sum": m.sum(), "detected_nonzero": (m != 0).sum(), "mean": m.mean()}
                    ),
                    "sample_qc.csv",
                )
                centered = m.T - m.mean(axis=1)
                u, s, vt = np.linalg.svd(centered.to_numpy(), full_matrices=False)
                if np.sum(s * s) == 0:
                    raise ValueError("無樣本間變異，PCA無定義")
                scores = pd.DataFrame(u[:, :2] * s[:2], index=m.columns, columns=["PC1", "PC2"])
                table(scores, "pca.csv")
                fig, ax = plt.subplots(figsize=(8, 6))
                ax.scatter(scores.PC1, scores.PC2)
                for sample, row in scores.iterrows():
                    ax.annotate(sample, (row.PC1, row.PC2), fontsize=7)
                variance = s * s / np.sum(s * s)
                ax.set(xlabel=f"PC1 ({variance[0]:.1%})", ylabel=f"PC2 ({variance[1]:.1%})")
                savefig(fig, out, "pca.png")
                corr = m.corr()
                table(corr, "sample_correlation.csv")
                heat(corr, out, "sample_correlation.png")
        elif mode == "timecourse":
            times = p.get("timepoints", {})
            if set(times) != set(m.columns):
                raise ValueError("timepoints需明列每一樣本欄與時間，不猜測樣本名稱")
            ts = np.array([float(times[c]) for c in m.columns])
            unique = np.unique(ts)
            if len(unique) < 2:
                raise ValueError("需至少兩個時間點")
            genes = p.get("genes") or list(
                m.var(axis=1).nlargest(min(12, p.get("top_n", 12))).index
            )
            if not set(genes) <= set(m.index):
                raise ValueError("指定基因不存在")
            rows = []
            fig, ax = plt.subplots(figsize=(9, 5))
            for gene in genes:
                vals = []
                for t in unique:
                    a = m.loc[gene].to_numpy()[ts == t]
                    val = float(a.mean())
                    vals.append(val)
                    rows.append(
                        {
                            "feature": gene,
                            "time": t,
                            "mean": val,
                            "n_samples": len(a),
                            "sd": float(a.std(ddof=1)) if len(a) > 1 else None,
                        }
                    )
                ax.plot(unique, vals, marker="o", label=gene)
            table(pd.DataFrame(rows), "timecourse.csv")
            ax.set(xlabel="Time (declared units)", ylabel=p.get("transform", "none"))
            ax.legend(fontsize=7)
            savefig(fig, out, "timecourse.png")
            info["warnings"].append("樣本數不是已確認生物複本數；均值曲線不提供因果或組間顯著性。")
        elif mode == "tf_ulm":
            if secondary is None or not {"source", "target", "weight"} <= set(secondary):
                raise ValueError("需第二個source/target/weight網絡表")
            net = secondary.copy()
            net["weight"] = pd.to_numeric(net.weight, errors="raise")
            if (
                not np.isfinite(net.weight).all()
                or net[["source", "target"]].isna().any().any()
                or net.duplicated(["source", "target"]).any()
            ):
                raise ValueError("網絡需唯一TF-target與有限權重")
            if len(m) < 3:
                raise ValueError("ULM至少需要3個量測基因")
            if (m.std(axis=0) == 0).any():
                raise ValueError("ULM樣本需有跨基因變異")
            # ULM: OLS t statistic over the complete measured gene universe, zero for absent edges.
            y = m.to_numpy()
            yc = y - y.mean(axis=0)
            sy = (yc * yc).sum(axis=0)
            n = len(m)
            rows = []
            ps = []
            names = []
            excluded = []
            for tf, edges in net.groupby("source"):
                edges = edges[edges.target.isin(m.index)]
                if len(edges) < p.get("min_targets", 5):
                    excluded.append(str(tf))
                    continue
                x = edges.set_index("target").weight.reindex(m.index, fill_value=0).to_numpy()
                xc = x - x.mean()
                sx = (xc * xc).sum()
                if sx == 0:
                    excluded.append(str(tf))
                    continue
                r = (xc @ yc) / np.sqrt(sx * np.where(sy > 0, sy, np.nan))
                r = np.clip(r, -1 + 1e-15, 1 - 1e-15)
                t = r * np.sqrt((n - 2) / (1 - r * r))
                rows.append(t)
                ps.append(2 * stats.t.sf(abs(t), df=n - 2))
                names.append(str(tf))
            if not rows:
                raise ValueError("沒有TF符合可量測靶基因門檻")
            result = pd.DataFrame(rows, index=names, columns=m.columns)
            table(result, "tf_ulm_activity.csv")
            table(pd.DataFrame(ps, index=names, columns=m.columns), "tf_ulm_pvalue_unadjusted.csv")
            heat(result.loc[result.var(axis=1).nlargest(p.get("top_n", 40)).index], out)
            info["excluded_tfs"] = excluded
            info["warnings"].append(
                "ULM t-statistic，不是TF蛋白直接活性；全基因背景，未校正p值另存，不做顯著TF自動宣告。"
            )
        elif mode == "modules":
            chosen = m.var(axis=1).nlargest(min(p.get("max_features", 500), len(m))).index
            v = m.loc[chosen]
            v = v.loc[v.std(axis=1) > 0]
            if len(v) < 3:
                raise ValueError("至少三個非恆定特徵")
            tree = linkage(v.to_numpy(), method="average", metric="correlation")
            labels = fcluster(tree, t=p.get("cut_height", 0.3), criterion="distance")
            tab = pd.DataFrame({"feature": v.index, "module": labels})
            table(tab, "modules.csv")
            heat(zscore(v.iloc[np.argsort(labels)].head(p.get("top_n", 40))), out)
            info["warnings"].append(
                "僅對明列上限的高變異特徵做相關距離階層分群；不是原專案已驗證模組，無自動生物標註。"
            )
        elif mode == "geneset":
            sets = p.get("gene_sets", {})
            if not sets:
                raise ValueError("需提供具版本來源的gene_sets字典")
            z = zscore(m)
            scores = {}
            coverage = []
            for label, genes in sets.items():
                genes = set(genes)
                present = sorted(genes & set(m.index))
                coverage.append(
                    {
                        "set": label,
                        "requested": len(genes),
                        "measured": len(present),
                        "missing": ";".join(sorted(genes - set(present))),
                    }
                )
                if present:
                    scores[label] = z.loc[present].mean()
            if not scores:
                raise ValueError("基因集無可量測基因")
            result = pd.DataFrame(scores).T
            table(result, "mean_z_scores.csv")
            table(pd.DataFrame(coverage), "coverage.csv")
            heat(result, out)
            info["warnings"].append(
                "此為平均逐基因Z-score，不是ssGSEA；保留基因覆蓋率，基因集定義需固定。"
            )
        elif mode == "multiomics":
            if secondary is None:
                raise ValueError("需第二個已整理好的蛋白矩陣")
            b = matrix(secondary, {"transform": "none"})
            common = m.index.intersection(b.index)
            cols = m.columns.intersection(b.columns)
            if len(cols) < 3 or len(common) < 1:
                raise ValueError("需至少3個同名時間點欄位與共同基因；不自動配對RNA/蛋白複本")
            rows = []
            for gene in common:
                a = m.loc[gene, cols]
                v = b.loc[gene, cols]
                rho = (
                    float(stats.spearmanr(a, v).statistic)
                    if a.nunique() > 1 and v.nunique() > 1
                    else None
                )
                rows.append(
                    {
                        "gene": gene,
                        "spearman_rho": rho,
                        "n_matched_times": len(cols),
                        "rna_peak": a.idxmax(),
                        "protein_peak": v.idxmax(),
                    }
                )
            tab = pd.DataFrame(rows)
            table(tab, "rna_protein_correlation.csv")
            fig, ax = plt.subplots()
            ax.hist(tab.spearman_rho.dropna(), bins=20)
            ax.set(xlabel="Per-gene Spearman rho", ylabel="Genes")
            savefig(fig, out, "correlation.png")
            info["warnings"].append(
                "同名欄必須是已核對的同時間點均值；無插值、無因果推論、無將不同複本當配對。"
            )
    elif mode == "network":
        if not {"source", "target"} <= set(df):
            raise ValueError("需source/target欄")
        import networkx as nx

        weight = p.get("weight_column", "importance")
        edges = df.copy()
        if edges[["source", "target"]].isna().any().any():
            raise ValueError("邊端點不可空白")
        if weight in edges:
            edges[weight] = pd.to_numeric(edges[weight], errors="raise")
            if not np.isfinite(edges[weight]).all():
                raise ValueError("邊權重非有限")
            edges = edges.sort_values(weight, ascending=False)
        edges = edges.head(p.get("top_n", 40))
        g = nx.DiGraph()
        g.add_edges_from(zip(edges.source.astype(str), edges.target.astype(str)))
        fig, ax = plt.subplots(figsize=(12, 9))
        nx.draw_networkx(
            g, nx.spring_layout(g, seed=42), ax=ax, node_size=220, font_size=7, arrows=True
        )
        ax.axis("off")
        savefig(fig, out, "network.png")
        table(edges, "displayed_edges.csv")
        info["warnings"].append("僅重繪既有邊，未重新推斷GRN；箭頭依輸入定義，不代表因果驗證。")
    elif mode == "motif_sweep":
        req = {
            "TF",
            "motif",
            "pathway",
            "fimo_thresh",
            "n_fg",
            "hits_fg",
            "enrichment",
            "fisher_p",
            "bonferroni",
        }
        if not req <= set(df):
            raise ValueError("需完整FIMO/Fisher sweep表：" + ",".join(sorted(req)))
        d = df.copy()
        for c in req - {"TF", "motif", "pathway"}:
            d[c] = pd.to_numeric(d[c], errors="raise")
        if not np.isfinite(d[list(req - {"TF", "motif", "pathway"})]).all().all():
            raise ValueError("sweep數值不可缺漏")
        if (
            (d.fimo_thresh <= 0)
            | (d.fimo_thresh > 1)
            | (d.hits_fg < 0)
            | (d.hits_fg > d.n_fg)
            | (d.fisher_p < 0)
            | (d.fisher_p > 1)
            | (d.bonferroni < 0)
            | (d.bonferroni > 1)
        ).any():
            raise ValueError("sweep範圍錯誤")
        if p.get("tf"):
            d = d[d.TF == p["tf"]]
        if p.get("pathway"):
            d = d[d.pathway == p["pathway"]]
        if d.empty:
            raise ValueError("無符合的TF/通路")
        keys = list(d.groupby(["TF", "motif", "pathway"]))
        if len(keys) > 12:
            raise ValueError("圖表最多12條曲線，請選TF或pathway；不截斷完整閾值")
        d["low_hit_count"] = d.hits_fg < 10
        table(d, "motif_sweep.csv")
        fig, axes = plt.subplots(1, 2, figsize=(13, 5))
        for key, g in keys:
            g = g.sort_values("fimo_thresh")
            label = " / ".join(map(str, key))
            axes[0].plot(g.fimo_thresh, g.enrichment, "o-", label=label)
            axes[1].plot(g.fimo_thresh, g.bonferroni, "o-", label=label)
        for ax in axes:
            ax.set_xscale("log")
            ax.invert_xaxis()
            ax.set_xlabel("FIMO p threshold")
            ax.legend(fontsize=6)
        axes[0].set_ylabel("Enrichment (source)")
        axes[1].set_ylabel("Bonferroni p (source)")
        axes[1].axhline(0.05, color="gray", ls="--")
        savefig(fig, out, "motif_sweep.png")
        info["warnings"].append(
            "重繪完整既有FIMO/Fisher結果，未重新掃描序列或重算原校正；hits<10保留旗標，不能挑單一最佳閾值。"
        )
    elif mode == "fisher":
        needed = ["hits_fg", "n_fg", "hits_bg", "n_bg"]
        if not set(needed) <= set(df):
            raise ValueError("需hits_fg,n_fg,hits_bg,n_bg計數欄")
        d = df.copy()
        vals = d[needed].apply(pd.to_numeric, errors="raise")
        if (
            not np.isfinite(vals).all().all()
            or (vals < 0).any().any()
            or (vals % 1 != 0).any().any()
        ):
            raise ValueError("命中/分母需非負整數")
        if (
            (vals.hits_fg > vals.n_fg).any()
            or (vals.hits_bg > vals.n_bg).any()
            or (vals[["n_fg", "n_bg"]] <= 0).any().any()
        ):
            raise ValueError("命中或分母不合法")
        family = p.get("family_size")
        if not family or family < len(d):
            raise ValueError("明列family_size且不得小於表格列數；包含全部事前比較")
        d["fisher_p"] = [
            stats.fisher_exact([[a, n - a], [b, k - b]], alternative="greater").pvalue
            for a, n, b, k in vals.itertuples(index=False, name=None)
        ]
        d["bonferroni"] = np.minimum(1, d.fisher_p * family)
        d["low_hit_count"] = vals.hits_fg < 10
        d["enrichment"] = (vals.hits_fg / vals.n_fg) / (vals.hits_bg / vals.n_bg).replace(0, np.nan)
        table(d, "fisher_results.csv")
        fig, ax = plt.subplots(figsize=(8, 5))
        ax.scatter(range(len(d)), -np.log10(d.bonferroni.clip(lower=np.finfo(float).tiny)))
        ax.set(xlabel="Declared comparison row", ylabel="-log10 Bonferroni p")
        savefig(fig, out, "fisher.png")
        info["warnings"].append(
            "前景與背景必須互斥且同一掃描閾值；此介面不從計數推斷基因身份，需來源證據。"
        )
    elif mode == "scatter":
        x, y = p.get("x"), p.get("y")
        if x not in df or y not in df:
            raise ValueError("需選擇存在的x/y欄")
        data = df[[x, y]].apply(pd.to_numeric, errors="raise")
        valid = np.isfinite(data).all(axis=1)
        info["excluded_nonfinite_rows"] = int((~valid).sum())
        data = data[valid]
        if data.empty:
            raise ValueError("沒有有限數值")
        fig, ax = plt.subplots()
        ax.scatter(data[x], data[y], s=15, alpha=0.6)
        ax.set(xlabel=x, ylabel=y)
        savefig(fig, out, "scatter.png")
        table(data, "plotted_values.csv")
    (out / "metrics.json").write_text(
        json.dumps(info, ensure_ascii=False, allow_nan=False, indent=2)
    )
    return info
