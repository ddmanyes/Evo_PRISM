"""
Supplementary S5.1 (Part A): Bulk RNA-seq DEG Methodological Error Injection
============================================================================

Verifies that production `bio_compare_versions()` flags a silent normalisation
omission (raw-count Welch's t-test + BH vs pydeseq2 median-of-ratios + NB GLM)
as `"需重跑"` (Jaccard = 0.278 < 0.70) on an isolated DuckDB ledger.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy import stats
from statsmodels.stats.multitest import multipletests

HERE = Path(__file__).resolve().parent
PACK_DIR = HERE.parent  # paper_v2_reproducibility/
REPO_ROOT = PACK_DIR.parent
for candidate in [REPO_ROOT, Path("/app")]:
    if (candidate / "analysis" / "version_compare.py").exists():
        sys.path.insert(0, str(candidate))
        ACTIVE_REPO = candidate
        break
else:
    raise RuntimeError("Could not locate analysis/version_compare.py in repo or /app")

from analysis.bulk_deg import filter_low_expression, load_deg_inputs  # noqa: E402
from analysis.version_compare import bio_compare_versions  # noqa: E402

FIXTURES = (
    PACK_DIR / "fixtures_v2" / "bulk_rna"
    if (PACK_DIR / "fixtures_v2" / "bulk_rna" / "deseq2_counts_top1000.csv").exists()
    else ACTIVE_REPO / "tests" / "fixtures" / "bulk_rna"
)
SAMPLE_ID = "norm_injection_bench"
ANALYSIS_TYPE = "bulk_deg"
GROUP_A, GROUP_B = "pw24hr", "ctrl"
FC_THRESHOLD = 1.0
PVAL_THRESHOLD = 0.05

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


def deg_correct_deseq2(
    counts: pd.DataFrame, coldata: pd.DataFrame, group_a: str, group_b: str
) -> pd.DataFrame:
    from pydeseq2.dds import DeseqDataSet
    from pydeseq2.ds import DeseqStats

    sub_meta = coldata[coldata["group"].isin([group_a, group_b])].copy()
    sub_counts = counts[sub_meta.index].T

    dds = DeseqDataSet(counts=sub_counts, metadata=sub_meta, design="~group", quiet=True)
    dds.deseq2()
    stat = DeseqStats(dds, contrast=["group", group_a, group_b], quiet=True)
    stat.summary()
    res = stat.results_df.rename(columns={"log2FoldChange": "log2FC", "padj": "qvalue"})
    res["qvalue"] = res["qvalue"].fillna(1.0)
    return res[["log2FC", "qvalue", "baseMean"]]


def deg_buggy_no_normalization(
    counts: pd.DataFrame, coldata: pd.DataFrame, group_a: str, group_b: str
) -> pd.DataFrame:
    a_samples = coldata.index[coldata["group"] == group_a].tolist()
    b_samples = coldata.index[coldata["group"] == group_b].tolist()

    raw_a = counts[a_samples].astype(float)
    raw_b = counts[b_samples].astype(float)

    log2fc = np.log2(raw_a.mean(axis=1) + 1) - np.log2(raw_b.mean(axis=1) + 1)
    _, pvals = stats.ttest_ind(raw_a.to_numpy(), raw_b.to_numpy(), axis=1, equal_var=False)
    pvals = np.nan_to_num(pvals, nan=1.0)
    _, qvals, _, _ = multipletests(pvals, method="fdr_bh")

    return pd.DataFrame(
        {
            "log2FC": log2fc.to_numpy(),
            "qvalue": qvals,
            "baseMean": counts[a_samples + b_samples].mean(axis=1).to_numpy(),
        },
        index=counts.index,
    )


def _register_version(
    con: duckdb.DuckDBPyConnection,
    *,
    version: str,
    content_hash: str,
    deg_df: pd.DataFrame,
    csv_path: Path,
) -> str:
    tool_id = con.execute(
        "INSERT INTO tools (tool_name, version, content_hash) VALUES (?, ?, ?) RETURNING tool_id",
        ["bio_run_deg", version, content_hash],
    ).fetchone()[0]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    deg_df.to_csv(csv_path)
    analysis_id = con.execute(
        """
        INSERT INTO analysis_history
            (sample_id, analysis_type, tool_id, tool_version, parameters,
             parameter_hash, result_path)
        VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING analysis_id
        """,
        [
            SAMPLE_ID,
            ANALYSIS_TYPE,
            str(tool_id),
            version,
            json.dumps({"comparison": f"{GROUP_A}_vs_{GROUP_B}"}),
            "ph_norm_injection",
            str(csv_path),
        ],
    ).fetchone()[0]
    con.execute(
        """
        INSERT INTO analysis_artifacts
            (analysis_id, artifact_type, artifact_subtype, label, file_path)
        VALUES (?, 'csv', 'deg_table', ?, ?)
        """,
        [str(analysis_id), f"deg_{GROUP_A}_vs_{GROUP_B}", str(csv_path)],
    )
    return str(tool_id)


def main() -> None:
    counts, coldata = load_deg_inputs(
        FIXTURES / "deseq2_counts_top1000.csv", FIXTURES / "deseq2_coldata.tsv"
    )
    counts = filter_low_expression(counts)

    deg_correct = deg_correct_deseq2(counts, coldata, GROUP_A, GROUP_B)
    deg_buggy = deg_buggy_no_normalization(counts, coldata, GROUP_A, GROUP_B)

    sig_fn = lambda d: set(d.index[(d["qvalue"] < PVAL_THRESHOLD) & (d["log2FC"].abs() > FC_THRESHOLD)])
    sig_correct = sig_fn(deg_correct)
    sig_buggy = sig_fn(deg_buggy)
    manual_jaccard = len(sig_correct & sig_buggy) / len(sig_correct | sig_buggy)

    results_dir = PACK_DIR / "results" / "norm_injection"
    db_path = results_dir / "isolated_bench.duckdb"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    con = duckdb.connect(str(db_path))
    con.execute(_SCHEMA_SQL)
    version_correct = "1.0.0-deseq2-correct"
    version_buggy = "1.0.0-raw-counts-buggy"
    _register_version(
        con,
        version=version_correct,
        content_hash="correct_" + uuid.uuid4().hex[:8],
        deg_df=deg_correct,
        csv_path=results_dir / f"DEG_{GROUP_A}_vs_{GROUP_B}_correct.csv",
    )
    _register_version(
        con,
        version=version_buggy,
        content_hash="buggy_" + uuid.uuid4().hex[:8],
        deg_df=deg_buggy,
        csv_path=results_dir / f"DEG_{GROUP_A}_vs_{GROUP_B}_buggy.csv",
    )

    report = bio_compare_versions(
        con,
        tool_name="bio_run_deg",
        version_a=version_correct,
        version_b=version_buggy,
        sample_id=SAMPLE_ID,
        analysis_type=ANALYSIS_TYPE,
        land_report=False,
    )
    con.close()

    pair = report.per_pair_results[0]
    output_path = PACK_DIR / "results" / "benchmark_normalization_injection_results.json"
    results_data = {
        "benchmark": "normalization_injection",
        "comparison": f"{GROUP_A}_vs_{GROUP_B}",
        "n_genes_after_filter": len(counts),
        "n_samples_used": int(coldata["group"].isin([GROUP_A, GROUP_B]).sum()),
        "v_correct": {"n_sig_genes": len(sig_correct)},
        "v_buggy": {"n_sig_genes": len(sig_buggy)},
        "n_shared_sig_genes": len(sig_correct & sig_buggy),
        "manual_jaccard": round(manual_jaccard, 4),
        "bio_compare_versions_jaccard": round(float(pair.gene_list_jaccard), 4),
        "bio_compare_versions_verdict": pair.verdict,
        "verdict_reason": pair.verdict_reason,
        "correctly_flagged_as_material_drift": pair.verdict == "需重跑",
    }
    output_path.write_text(json.dumps(results_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"DEG error injection: Jaccard={pair.gene_list_jaccard:.4f}, verdict={pair.verdict}")


if __name__ == "__main__":
    main()
