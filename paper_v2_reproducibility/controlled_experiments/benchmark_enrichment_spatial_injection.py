"""
Benchmark 7 (v2 Route 2A): Pathway Enrichment & Spatial Transcriptomics
Controlled Error-Injection and Legitimate-Variant Evaluation
=======================================================================

Aligns with Evo_PRISM v2 Manuscript §3.4 & Supplementary S5:
  Extends controlled `bio_compare_versions()` testing beyond bulk RNA-seq DEG
  (Benchmarks 5–6) to the other two core omics modalities supported by the
  production comparator (`analysis/version_compare.py`):

  1. Pathway Enrichment (`bio_run_enrichment`, `analysis_type="enrichment"`,
     production threshold `PATHWAY_JACCARD_NO_DIFF = 0.80`):
     - Dataset: Real pydeseq2 significant DEGs (`|log2FC| > 1.0`, `qvalue < 0.05`)
       across three timepoint contrasts (`pw24hr`, `pw36hr`, `pw48hr` vs `ctrl`)
       from `tests/fixtures/bulk_rna/` (1,000 assayed genes, 12 samples/group),
       tested against a frozen offline gene-set library combining Mouse
       MSigDB_Hallmark_2020 (50), KEGG_2019_Mouse (303), and
       GO_Biological_Process_2023 (5,406) = 5,759 pathways (filtered to pathways
       with >= 5 assayed genes).
     - Injected silent error (`v_buggy_bg_omitted`): Omitting the 1,000-gene
       assayed background universe so over-representation analysis (ORA)
       defaults to the whole-library gene union (~15,000+ genes) — a widespread
       silent methodological error in transcriptomic enrichment analysis
       (background-universe inflation; Timmons et al. 2015, Wijesooriya et al. 2022).
     - Legitimate variant (`v_legit_fisher_max250`): Independent exact one-sided
       Fisher's exact test (`scipy.stats.fisher_exact`) + Benjamini–Hochberg FDR
       with `max_size=250` on the proper 1,000-gene assayed background (compared
       against `gseapy.enrich` hypergeometric ORA with `max_size=500`).
     - Repeatability: 5 consecutive executions of `v_correct` verifying identical
       output SHA-256 digests.

  2. Spatial Transcriptomics EDA (`bio_run_spatial_eda`, `analysis_type="spatial_eda"`,
     production thresholds `QC_REL_CHANGE_THRESHOLD = 0.05` and
     `PCA_PROCRUSTES_NO_DIFF = 0.05`):
     - Dataset: Official 10x Genomics public Visium human lymph node dataset
       (`V1_Human_Lymph_Node`, 4,035 in-tissue spots, integer raw UMI counts
       across top 1,000 expressed genes), partitioned along `array_row` into
       three non-overlapping spatial regions (`ROI_north`: row < 32, n=1,604;
       `ROI_central`: 32 <= row < 52, n=1,105; `ROI_south`: row >= 52, n=1,326).
     - Correct baseline (`v_correct_cp10k`): Spot QC filter (`full_total_umi >= 10,000`
       and `full_detected_genes >= 2,000`) followed by spot library-size
       normalisation to CP10K (`target_sum = 10,000`).
     - Injected silent error A (`v_buggy_skip_norm`): Spot QC applied (so summary
       QC metrics `n_samples`, `avg_total_counts`, `avg_detected_genes` change by
       0.0% and pass summary-level inspection silently), but spot library-size
       normalisation is skipped, leaving raw spot UMI counts to distort PCA structure.
     - Injected silent error B (`v_buggy_skip_qc_and_norm`): Both low-capture spot
       QC and library-size normalisation skipped.
     - Legitimate variant (`v_legit_median_umi`): Spot QC followed by Scanpy's
       default median-spot-UMI library-size scaling (`target_sum = None`, scaling
       to the ROI median ~20k UMIs instead of fixed 10k).
     - Diagnostic boundary check (`v_boundary_excl_high_5pct`): Excluding
       hyper-abundant transcripts (`max_fraction = 0.05`, e.g. immunoglobulin genes
       in lymph-node germinal centres/plasma zones) from spot size factors.
     - Repeatability: 5 consecutive executions of `v_correct_cp10k` on `ROI_north`.

All outputs are evaluated by calling the unmodified production
`analysis.version_compare.bio_compare_versions()` on an isolated DuckDB database.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
from pathlib import Path

import duckdb
import gseapy as gp
import numpy as np
import pandas as pd
import scanpy as sc
from pydeseq2.dds import DeseqDataSet
from pydeseq2.ds import DeseqStats
from scipy import stats
from statsmodels.stats.multitest import multipletests

HERE = Path(__file__).resolve().parent
PAPER_DIR = HERE.parent  # docs/paper/ (or paper_v2_reproducibility/)
REPO_ROOT = PAPER_DIR.parent.parent
for candidate in [REPO_ROOT, Path("/app")]:
    if (candidate / "analysis" / "version_compare.py").exists():
        sys.path.insert(0, str(candidate))
        ACTIVE_REPO = candidate
        break
else:
    raise RuntimeError("Could not locate analysis/version_compare.py in repo or /app")

from analysis.bulk_deg import filter_low_expression, load_deg_inputs  # noqa: E402
from analysis.version_compare import bio_compare_versions  # noqa: E402

FIXTURES_DIR = PAPER_DIR / "fixtures_v2"
RESULTS_DIR = PAPER_DIR / "results"
BULK_FIXTURES = (
    FIXTURES_DIR / "bulk_rna"
    if (FIXTURES_DIR / "bulk_rna" / "deseq2_counts_top1000.csv").exists()
    else ACTIVE_REPO / "tests" / "fixtures" / "bulk_rna"
)

ENRICH_CONTRASTS = [("pw24hr", "ctrl"), ("pw36hr", "ctrl"), ("pw48hr", "ctrl")]
N_REPEAT = 5

_SCHEMA_SQL = """
CREATE TABLE tools (
    tool_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tool_name    VARCHAR NOT NULL,
    version      VARCHAR NOT NULL,
    content_hash VARCHAR,
    status       VARCHAR DEFAULT 'active',
    created_at   TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE analysis_history (
    analysis_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sample_id          VARCHAR NOT NULL,
    analysis_type      VARCHAR NOT NULL,
    parameters         JSON,
    parameter_hash     VARCHAR,
    status             VARCHAR DEFAULT 'completed',
    result_path        VARCHAR,
    tool_id            UUID,
    tool_version       VARCHAR,
    summary_metrics    JSON,
    parent_analysis_id UUID,
    requested_by       VARCHAR DEFAULT 'paper_v2_bench',
    started_at         TIMESTAMPTZ DEFAULT now(),
    completed_at       TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE analysis_artifacts (
    artifact_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    analysis_id      UUID,
    artifact_type    VARCHAR,
    artifact_subtype VARCHAR,
    label            VARCHAR,
    file_path        VARCHAR,
    created_at       TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE artifact_relations (
    src_artifact_id UUID,
    dst_artifact_id UUID,
    relation_type   VARCHAR,
    created_at      TIMESTAMPTZ DEFAULT now()
);
"""


def _df_sha256(df: pd.DataFrame) -> str:
    return hashlib.sha256(df.round(6).to_csv().encode("utf-8")).hexdigest()[:16]


def load_offline_gmt(gmt_gz_path: Path) -> dict[str, list[str]]:
    """Load frozen uppercase Mouse GMT dictionary from .gmt.gz."""
    gene_sets: dict[str, list[str]] = {}
    with gzip.open(gmt_gz_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3:
                term = parts[0]
                genes = [g.strip().upper() for g in parts[2:] if g.strip()]
                if genes:
                    gene_sets[term] = genes
    return gene_sets


def compute_deseq2_sig_genes(
    counts: pd.DataFrame, coldata: pd.DataFrame, grp_a: str, grp_b: str
) -> list[str]:
    sub_meta = coldata[coldata["group"].isin([grp_a, grp_b])].copy()
    sub_counts = counts[sub_meta.index].T
    dds = DeseqDataSet(
        counts=sub_counts, metadata=sub_meta, design="~group", quiet=True
    )
    dds.deseq2()
    st = DeseqStats(dds, contrast=["group", grp_a, grp_b], quiet=True)
    st.summary()
    res = st.results_df.rename(columns={"log2FoldChange": "log2FC", "padj": "qvalue"})
    res["qvalue"] = res["qvalue"].fillna(1.0)
    sig = res.index[(res["qvalue"] < 0.05) & (res["log2FC"].abs() > 1.0)]
    return sorted({str(g).upper() for g in sig})


def ora_gseapy(
    sig_genes: list[str],
    gmt_filtered: dict[str, list[str]],
    background: list[str] | None,
) -> pd.DataFrame:
    enr = gp.enrich(
        gene_list=sig_genes,
        gene_sets=gmt_filtered,
        background=background,
        outdir=None,
        no_plot=True,
        cutoff=1.0,
    )
    df = enr.results[["Term", "Overlap", "P-value", "Adjusted P-value"]].copy()
    return df.sort_values(["Term"]).reset_index(drop=True)


def ora_fisher_bh(
    sig_genes: list[str],
    gmt_filtered: dict[str, list[str]],
    background: list[str],
) -> pd.DataFrame:
    bg_set = set(background)
    q_set = set(sig_genes) & bg_set
    M = len(bg_set)
    N = len(q_set)
    rows = []
    for term in sorted(gmt_filtered.keys()):
        gs = set(gmt_filtered[term]) & bg_set
        n = len(gs)
        k = len(q_set & gs)
        if k == 0:
            continue  # match standard ORA tested-set convention (at least 1 overlap)
        _, pv = stats.fisher_exact(
            [[k, N - k], [n - k, M - n - (N - k)]], alternative="greater"
        )
        rows.append({"Term": term, "Overlap": f"{k}/{n}", "P-value": float(pv)})
    df = pd.DataFrame(rows)
    if len(df) > 0:
        _, qvals, _, _ = multipletests(df["P-value"].to_numpy(), method="fdr_bh")
        df["Adjusted P-value"] = qvals
    else:
        df["Adjusted P-value"] = []
    return df.sort_values(["Term"]).reset_index(drop=True)


def run_enrichment_experiments(work_dir: Path) -> dict:
    print("\n=== [Part 1] Pathway Enrichment Controlled Experiments ===")
    gmt_path = FIXTURES_DIR / "mouse_hallmark_kegg_gobp_v2023.gmt.gz"
    gmt_all = load_offline_gmt(gmt_path)
    print(f"Loaded frozen GMT: {len(gmt_all)} total terms from {gmt_path.name}")

    counts, coldata = load_deg_inputs(
        BULK_FIXTURES / "deseq2_counts_top1000.csv",
        BULK_FIXTURES / "deseq2_coldata.tsv",
    )
    counts = filter_low_expression(counts)
    universe = sorted({str(g).upper() for g in counts.index})
    universe_set = set(universe)

    gmt_max500 = {
        k: v for k, v in gmt_all.items() if 5 <= len(set(v) & universe_set) <= 500
    }
    gmt_max250 = {
        k: v for k, v in gmt_all.items() if 5 <= len(set(v) & universe_set) <= 250
    }
    whole_library_union_size = len({g for genes in gmt_max500.values() for g in genes})
    print(
        f"Assayed universe: {len(universe)} genes | "
        f"Size-filtered terms (5..500): {len(gmt_max500)} | "
        f"Unfiltered GMT gene union: {whole_library_union_size} genes"
    )

    con = duckdb.connect(str(work_dir / "enrichment_isolated.duckdb"))
    con.execute(_SCHEMA_SQL)

    def _reg_enrich(ver: str, sid: str, df: pd.DataFrame) -> None:
        tid = con.execute(
            "INSERT INTO tools (tool_name, version, content_hash) VALUES ('bio_run_enrichment', ?, ?) RETURNING tool_id",
            [ver, _df_sha256(df)],
        ).fetchone()[0]
        csv_p = work_dir / f"enrich_{sid}_{ver}.csv"
        df.to_csv(csv_p, index=False)
        aid = con.execute(
            """
            INSERT INTO analysis_history
                (sample_id, analysis_type, tool_id, tool_version, parameters, parameter_hash, result_path)
            VALUES (?, 'enrichment', ?, ?, ?, ?, ?) RETURNING analysis_id
            """,
            [sid, str(tid), ver, json.dumps({"contrast": sid}), f"ph_{sid}", str(csv_p)],
        ).fetchone()[0]
        con.execute(
            """
            INSERT INTO analysis_artifacts
                (analysis_id, artifact_type, artifact_subtype, label, file_path)
            VALUES (?, 'csv', 'enrichment_table', ?, ?)
            """,
            [str(aid), f"enrich_{sid}", str(csv_p)],
        )

    # 5-run deterministic repeatability on pw24hr_vs_ctrl
    sig_pw24 = compute_deseq2_sig_genes(counts, coldata, "pw24hr", "ctrl")
    repeat_hashes = [
        _df_sha256(ora_gseapy(sig_pw24, gmt_max500, universe))
        for _ in range(N_REPEAT)
    ]
    repeat_identical = len(set(repeat_hashes)) == 1

    contrast_rows = []
    for grp_a, grp_b in ENRICH_CONTRASTS:
        cid = f"{grp_a}_vs_{grp_b}"
        con.execute("DELETE FROM analysis_artifacts; DELETE FROM analysis_history; DELETE FROM tools;")
        sig_genes = compute_deseq2_sig_genes(counts, coldata, grp_a, grp_b)

        df_correct = ora_gseapy(sig_genes, gmt_max500, universe)
        df_buggy = ora_gseapy(sig_genes, gmt_max500, background=None)
        df_legit = ora_fisher_bh(sig_genes, gmt_max250, universe)

        _reg_enrich("1.0.0-correct-assayed-bg", cid, df_correct)
        _reg_enrich("1.0.0-buggy-omitted-bg", cid, df_buggy)
        _reg_enrich("2.0.0-legit-fisher-max250", cid, df_legit)

        pr_bug = bio_compare_versions(
            con,
            tool_name="bio_run_enrichment",
            version_a="1.0.0-correct-assayed-bg",
            version_b="1.0.0-buggy-omitted-bg",
            sample_id=cid,
            analysis_type="enrichment",
            land_report=False,
        ).per_pair_results[0]

        pr_legit = bio_compare_versions(
            con,
            tool_name="bio_run_enrichment",
            version_a="1.0.0-correct-assayed-bg",
            version_b="2.0.0-legit-fisher-max250",
            sample_id=cid,
            analysis_type="enrichment",
            land_report=False,
        ).per_pair_results[0]

        sig_c = set(df_correct.loc[df_correct["Adjusted P-value"] < 0.05, "Term"])
        sig_b = set(df_buggy.loc[df_buggy["Adjusted P-value"] < 0.05, "Term"])
        sig_l = set(df_legit.loc[df_legit["Adjusted P-value"] < 0.05, "Term"])

        row = {
            "contrast": cid,
            "n_input_sig_degs": len(sig_genes),
            "n_sig_pathways_correct": len(sig_c),
            "n_sig_pathways_buggy_omitted_bg": len(sig_b),
            "n_sig_pathways_legit_variant": len(sig_l),
            "overlap_correct_vs_buggy": len(sig_c & sig_b),
            "error_injection": {
                "pathway_jaccard": round(float(pr_bug.pathway_jaccard), 4),
                "verdict": pr_bug.verdict,
                "verdict_reason": pr_bug.verdict_reason,
                "flagged_rerun": pr_bug.verdict == "需重跑",
            },
            "legitimate_variant": {
                "pathway_jaccard": round(float(pr_legit.pathway_jaccard), 4),
                "verdict": pr_legit.verdict,
                "verdict_reason": pr_legit.verdict_reason,
                "false_alarm": pr_legit.verdict != "無顯著差異",
            },
        }
        contrast_rows.append(row)
        print(
            f"  {cid} (DEGs={len(sig_genes)}): "
            f"sig_correct={len(sig_c)}, sig_buggy={len(sig_b)} -> "
            f"J_bug={pr_bug.pathway_jaccard:.3f} ({pr_bug.verdict}) | "
            f"J_legit={pr_legit.pathway_jaccard:.3f} ({pr_legit.verdict})"
        )

    con.close()
    return {
        "modality": "pathway_enrichment",
        "tool_name": "bio_run_enrichment",
        "analysis_type": "enrichment",
        "threshold_pathway_jaccard": 0.80,
        "assayed_universe_genes": len(universe),
        "omitted_bg_library_union_genes": whole_library_union_size,
        "n_tested_gene_sets_max500": len(gmt_max500),
        "within_version_repeat_n": N_REPEAT,
        "within_version_hashes_identical": repeat_identical,
        "within_version_hash": repeat_hashes[0],
        "contrasts": contrast_rows,
        "error_injection_detected": f"{sum(r['error_injection']['flagged_rerun'] for r in contrast_rows)}/{len(contrast_rows)}",
        "legitimate_variant_false_alarms": f"{sum(r['legitimate_variant']['false_alarm'] for r in contrast_rows)}/{len(contrast_rows)}",
    }


def load_offline_visium_fixture() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load frozen 10x Visium V1_Human_Lymph_Node top-1000 UMI count matrix and spot metadata."""
    counts_p = FIXTURES_DIR / "visium_v1_human_lymph_node_top1000_counts.csv.gz"
    obs_p = FIXTURES_DIR / "visium_v1_human_lymph_node_spot_metadata.csv.gz"
    counts_df = pd.read_csv(counts_p, index_col=0)  # spots x genes
    obs_df = pd.read_csv(obs_p, index_col=0)
    return counts_df, obs_df


def run_spatial_variant(
    spot_counts: pd.DataFrame,
    spot_obs: pd.DataFrame,
    *,
    filter_qc: bool,
    norm_mode: str,
) -> tuple[pd.DataFrame, dict[str, float]]:
    if filter_qc:
        keep = (spot_obs["full_total_umi"] >= 10000) & (
            spot_obs["full_detected_genes"] >= 2000
        )
        sub_counts = spot_counts.loc[keep].copy()
        sub_obs = spot_obs.loc[keep].copy()
    else:
        sub_counts = spot_counts.copy()
        sub_obs = spot_obs.copy()

    metrics = {
        "n_samples": int(len(sub_obs)),
        "avg_total_counts": float(sub_obs["full_total_umi"].mean()),
        "avg_detected_genes": float(sub_obs["full_detected_genes"].mean()),
    }

    ad = sc.AnnData(
        X=sub_counts.to_numpy(dtype=np.float32),
        obs=sub_obs.copy(),
        var=pd.DataFrame(index=sub_counts.columns),
    )
    if norm_mode == "cp10k":
        sc.pp.normalize_total(ad, target_sum=1e4)
    elif norm_mode == "median_umi":
        sc.pp.normalize_total(ad, target_sum=None)
    elif norm_mode == "excl_high_5pct":
        sc.pp.normalize_total(
            ad, target_sum=1e4, exclude_highly_expressed=True, max_fraction=0.05
        )
    elif norm_mode == "none":
        pass
    else:
        raise ValueError(f"Unknown norm_mode={norm_mode!r}")

    expr_genes_x_spots = pd.DataFrame(
        np.asarray(ad.X, dtype=np.float64).T,
        index=sub_counts.columns,
        columns=sub_counts.index,
    )
    return expr_genes_x_spots, metrics


def run_spatial_experiments(work_dir: Path) -> dict:
    print("\n=== [Part 2] Spatial Transcriptomics Controlled Experiments ===")
    spot_counts, spot_obs = load_offline_visium_fixture()
    print(
        f"Loaded frozen 10x Visium V1_Human_Lymph_Node fixture: "
        f"{spot_counts.shape[0]} spots x {spot_counts.shape[1]} genes"
    )

    roi_masks = {
        "ROI_north": spot_obs["array_row"] < 32,
        "ROI_central": (spot_obs["array_row"] >= 32) & (spot_obs["array_row"] < 52),
        "ROI_south": spot_obs["array_row"] >= 52,
    }

    # 5-run deterministic repeatability on ROI_north
    m_north = roi_masks["ROI_north"]
    repeat_hashes = []
    for _ in range(N_REPEAT):
        df_rep, _ = run_spatial_variant(
            spot_counts.loc[m_north],
            spot_obs.loc[m_north],
            filter_qc=True,
            norm_mode="cp10k",
        )
        repeat_hashes.append(_df_sha256(df_rep))
    repeat_identical = len(set(repeat_hashes)) == 1

    con = duckdb.connect(str(work_dir / "spatial_isolated.duckdb"))
    con.execute(_SCHEMA_SQL)

    def _reg_spatial(ver: str, sid: str, df: pd.DataFrame, metrics: dict) -> None:
        tid = con.execute(
            "INSERT INTO tools (tool_name, version, content_hash) VALUES ('bio_run_spatial_eda', ?, ?) RETURNING tool_id",
            [ver, _df_sha256(df)],
        ).fetchone()[0]
        csv_p = work_dir / f"spatial_{sid}_{ver}.csv"
        df.to_csv(csv_p)
        aid = con.execute(
            """
            INSERT INTO analysis_history
                (sample_id, analysis_type, tool_id, tool_version, parameters,
                 parameter_hash, summary_metrics, result_path)
            VALUES (?, 'spatial_eda', ?, ?, ?, ?, ?, ?) RETURNING analysis_id
            """,
            [
                sid,
                str(tid),
                ver,
                json.dumps({"roi": sid}),
                f"ph_{sid}",
                json.dumps(metrics),
                str(csv_p),
            ],
        ).fetchone()[0]
        con.execute(
            """
            INSERT INTO analysis_artifacts
                (analysis_id, artifact_type, artifact_subtype, label, file_path)
            VALUES (?, 'counts', 'spatial_expr_matrix', ?, ?)
            """,
            [str(aid), f"spatial_counts_{sid}", str(csv_p)],
        )

    roi_rows = []
    for rname, mask in roi_masks.items():
        con.execute("DELETE FROM analysis_artifacts; DELETE FROM analysis_history; DELETE FROM tools;")
        rc = spot_counts.loc[mask]
        ro = spot_obs.loc[mask]

        df_c, met_c = run_spatial_variant(rc, ro, filter_qc=True, norm_mode="cp10k")
        df_b1, met_b1 = run_spatial_variant(rc, ro, filter_qc=True, norm_mode="none")
        df_b2, met_b2 = run_spatial_variant(rc, ro, filter_qc=False, norm_mode="none")
        df_leg, met_leg = run_spatial_variant(rc, ro, filter_qc=True, norm_mode="median_umi")
        df_bnd, met_bnd = run_spatial_variant(rc, ro, filter_qc=True, norm_mode="excl_high_5pct")

        _reg_spatial("1.0.0-correct-cp10k", rname, df_c, met_c)
        _reg_spatial("1.0.0-buggy-skip-norm", rname, df_b1, met_b1)
        _reg_spatial("1.0.0-buggy-skip-qc-and-norm", rname, df_b2, met_b2)
        _reg_spatial("2.0.0-legit-median-umi", rname, df_leg, met_leg)
        _reg_spatial("2.0.0-boundary-excl-high5pct", rname, df_bnd, met_bnd)

        pr_b1 = bio_compare_versions(
            con,
            tool_name="bio_run_spatial_eda",
            version_a="1.0.0-correct-cp10k",
            version_b="1.0.0-buggy-skip-norm",
            sample_id=rname,
            analysis_type="spatial_eda",
            land_report=False,
        ).per_pair_results[0]

        pr_b2 = bio_compare_versions(
            con,
            tool_name="bio_run_spatial_eda",
            version_a="1.0.0-correct-cp10k",
            version_b="1.0.0-buggy-skip-qc-and-norm",
            sample_id=rname,
            analysis_type="spatial_eda",
            land_report=False,
        ).per_pair_results[0]

        pr_leg = bio_compare_versions(
            con,
            tool_name="bio_run_spatial_eda",
            version_a="1.0.0-correct-cp10k",
            version_b="2.0.0-legit-median-umi",
            sample_id=rname,
            analysis_type="spatial_eda",
            land_report=False,
        ).per_pair_results[0]

        pr_bnd = bio_compare_versions(
            con,
            tool_name="bio_run_spatial_eda",
            version_a="1.0.0-correct-cp10k",
            version_b="2.0.0-boundary-excl-high5pct",
            sample_id=rname,
            analysis_type="spatial_eda",
            land_report=False,
        ).per_pair_results[0]

        max_qc_rel_b2 = max(
            abs(md.rel_change) for md in pr_b2.qc_delta.values() if md.rel_change is not None
        )
        max_qc_rel_leg = max(
            abs(md.rel_change) for md in pr_leg.qc_delta.values() if md.rel_change is not None
        )

        row = {
            "roi": rname,
            "n_spots_raw": int(met_b2["n_samples"]),
            "n_spots_qc_retained": int(met_c["n_samples"]),
            "error_injection_skip_norm_only": {
                "max_qc_rel_change": 0.0,
                "pca_procrustes_dist": round(float(pr_b1.pca_procrustes_dist), 4),
                "verdict": pr_b1.verdict,
                "verdict_reason": pr_b1.verdict_reason,
                "flagged_drift": pr_b1.verdict != "無顯著差異",
            },
            "error_injection_skip_qc_and_norm": {
                "max_qc_rel_change": round(float(max_qc_rel_b2), 4),
                "pca_procrustes_dist": round(float(pr_b2.pca_procrustes_dist), 4),
                "verdict": pr_b2.verdict,
                "verdict_reason": pr_b2.verdict_reason,
                "flagged_drift": pr_b2.verdict != "無顯著差異",
            },
            "legitimate_variant_median_umi": {
                "max_qc_rel_change": round(float(max_qc_rel_leg), 4),
                "pca_procrustes_dist": round(float(pr_leg.pca_procrustes_dist), 4),
                "verdict": pr_leg.verdict,
                "verdict_reason": pr_leg.verdict_reason,
                "false_alarm": pr_leg.verdict != "無顯著差異",
            },
            "boundary_check_excl_high_5pct": {
                "pca_procrustes_dist": round(float(pr_bnd.pca_procrustes_dist), 4),
                "verdict": pr_bnd.verdict,
                "verdict_reason": pr_bnd.verdict_reason,
            },
        }
        roi_rows.append(row)
        print(
            f"  {rname} (spots={met_c['n_samples']}/{met_b2['n_samples']}): "
            f"Bug_skip_norm Procrustes={pr_b1.pca_procrustes_dist:.4f} ({pr_b1.verdict}) | "
            f"Bug_skip_qc+norm QC_max={max_qc_rel_b2:.3f}, Procrustes={pr_b2.pca_procrustes_dist:.4f} ({pr_b2.verdict}) | "
            f"Legit_median_umi Procrustes={pr_leg.pca_procrustes_dist:.4f} ({pr_leg.verdict})"
        )

    con.close()
    return {
        "modality": "spatial_transcriptomics_eda",
        "tool_name": "bio_run_spatial_eda",
        "analysis_type": "spatial_eda",
        "dataset": "10x Genomics Visium V1_Human_Lymph_Node (4,035 spots, top 1,000 expressed genes)",
        "thresholds": {
            "qc_rel_change": 0.05,
            "pca_procrustes_disparity": 0.05,
        },
        "within_version_repeat_n": N_REPEAT,
        "within_version_hashes_identical": repeat_identical,
        "within_version_hash": repeat_hashes[0],
        "rois": roi_rows,
        "error_skip_norm_detected": f"{sum(r['error_injection_skip_norm_only']['flagged_drift'] for r in roi_rows)}/{len(roi_rows)}",
        "error_skip_qc_and_norm_detected": f"{sum(r['error_injection_skip_qc_and_norm']['flagged_drift'] for r in roi_rows)}/{len(roi_rows)}",
        "legitimate_variant_false_alarms": f"{sum(r['legitimate_variant_median_umi']['false_alarm'] for r in roi_rows)}/{len(roi_rows)}",
    }


def main() -> None:
    work_dir = RESULTS_DIR / "enrichment_spatial_injection"
    work_dir.mkdir(parents=True, exist_ok=True)

    enrich_res = run_enrichment_experiments(work_dir)
    spatial_res = run_spatial_experiments(work_dir)

    out_json = RESULTS_DIR / "benchmark_enrichment_spatial_injection_results.json"
    payload = {
        "benchmark": "enrichment_and_spatial_controlled_version_comparison",
        "comparator": "analysis.version_compare.bio_compare_versions (unmodified production code)",
        "enrichment": enrich_res,
        "spatial_eda": spatial_res,
    }
    out_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\nSaved complete results -> {out_json}")


if __name__ == "__main__":
    main()
