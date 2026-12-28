"""
Supplementary S5.1 (Part B): Bulk RNA-seq DEG Legitimate Dispersion Variants & 5-Run Repeatability
==================================================================================================

Verifies deterministic repeatability (5 consecutive runs, identical SHA-256) and
confirms that production `bio_compare_versions()` yields 0/3 false alarms across
legitimate pydeseq2 dispersion-fitting modes (`parametric` vs `mean`, Jaccard 0.989-1.000).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
PACK_DIR = HERE.parent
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
SAMPLE_ID = "version_consistency_bench"
ANALYSIS_TYPE = "bulk_deg"
COMPARISONS = [("pw24hr", "ctrl"), ("pw48hr", "ctrl"), ("pw12hr", "ctrl")]
N_REPEAT_WITHIN_VERSION = 5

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


def deg_pydeseq2(
    counts: pd.DataFrame, coldata: pd.DataFrame, group_a: str, group_b: str, *, fit_type: str
) -> pd.DataFrame:
    from pydeseq2.dds import DeseqDataSet
    from pydeseq2.ds import DeseqStats

    sub_meta = coldata[coldata["group"].isin([group_a, group_b])].copy()
    sub_counts = counts[sub_meta.index].T

    dds = DeseqDataSet(
        counts=sub_counts, metadata=sub_meta, design="~group", fit_type=fit_type, quiet=True
    )
    dds.deseq2()
    stat = DeseqStats(dds, contrast=["group", group_a, group_b], quiet=True)
    stat.summary()
    res = stat.results_df.rename(columns={"log2FoldChange": "log2FC", "padj": "qvalue"})
    res["qvalue"] = res["qvalue"].fillna(1.0)
    return res[["log2FC", "qvalue", "baseMean"]]


def _content_hash(df: pd.DataFrame) -> str:
    return hashlib.sha256(df.round(6).to_csv().encode("utf-8")).hexdigest()[:16]


def _register(con, *, version, content_hash, deg_df, csv_path, comparison):
    tool_id = con.execute(
        "INSERT INTO tools (tool_name, version, content_hash) VALUES (?, ?, ?) RETURNING tool_id",
        ["bio_run_deg", version, content_hash],
    ).fetchone()[0]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    deg_df.to_csv(csv_path)
    analysis_id = con.execute(
        """
        INSERT INTO analysis_history
            (sample_id, analysis_type, tool_id, tool_version, parameters, parameter_hash, result_path)
        VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING analysis_id
        """,
        [
            SAMPLE_ID,
            ANALYSIS_TYPE,
            str(tool_id),
            version,
            json.dumps({"comparison": comparison}),
            f"ph_{comparison}",
            str(csv_path),
        ],
    ).fetchone()[0]
    con.execute(
        """
        INSERT INTO analysis_artifacts (analysis_id, artifact_type, artifact_subtype, label, file_path)
        VALUES (?, 'csv', 'deg_table', ?, ?)
        """,
        [str(analysis_id), f"deg_{comparison}", str(csv_path)],
    )


def main() -> None:
    counts, coldata = load_deg_inputs(
        FIXTURES / "deseq2_counts_top1000.csv", FIXTURES / "deseq2_coldata.tsv"
    )
    counts = filter_low_expression(counts)

    a, b = COMPARISONS[0]
    within_hashes = [
        _content_hash(deg_pydeseq2(counts, coldata, a, b, fit_type="parametric"))
        for _ in range(N_REPEAT_WITHIN_VERSION)
    ]
    within_consistent = len(set(within_hashes)) == 1

    results_dir = PACK_DIR / "results" / "version_consistency"
    db_path = results_dir / "isolated_bench.duckdb"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    con.execute(_SCHEMA_SQL)

    comparison_results = []
    for grp_a, grp_b in COMPARISONS:
        comp_label = f"{grp_a}_vs_{grp_b}"
        con.execute("DELETE FROM analysis_artifacts; DELETE FROM analysis_history; DELETE FROM tools;")
        deg_v1 = deg_pydeseq2(counts, coldata, grp_a, grp_b, fit_type="parametric")
        deg_v2 = deg_pydeseq2(counts, coldata, grp_a, grp_b, fit_type="mean")
        _register(
            con,
            version="1.0.0",
            content_hash=_content_hash(deg_v1),
            deg_df=deg_v1,
            csv_path=results_dir / f"DEG_{comp_label}_v1.csv",
            comparison=comp_label,
        )
        _register(
            con,
            version="2.0.0",
            content_hash=_content_hash(deg_v2),
            deg_df=deg_v2,
            csv_path=results_dir / f"DEG_{comp_label}_v2.csv",
            comparison=comp_label,
        )
        report = bio_compare_versions(
            con,
            tool_name="bio_run_deg",
            version_a="1.0.0",
            version_b="2.0.0",
            sample_id=SAMPLE_ID,
            analysis_type=ANALYSIS_TYPE,
            land_report=False,
        )
        pair = report.per_pair_results[0]
        comparison_results.append(
            {
                "comparison": comp_label,
                "gene_list_jaccard": round(float(pair.gene_list_jaccard), 4),
                "verdict": pair.verdict,
                "verdict_reason": pair.verdict_reason,
                "drift_detected": pair.verdict != "無顯著差異",
            }
        )
        print(f"DEG legit {comp_label}: Jaccard={pair.gene_list_jaccard:.4f}, verdict={pair.verdict}")

    con.close()
    n_drifted = sum(1 for r in comparison_results if r["drift_detected"])
    output_path = PACK_DIR / "results" / "benchmark_version_consistency_real_results.json"
    output_path.write_text(
        json.dumps(
            {
                "benchmark": "version_consistency_real",
                "method": "real pydeseq2 execution (parametric vs mean fit_type)",
                "within_version_repeat": N_REPEAT_WITHIN_VERSION,
                "within_version_hashes_identical": within_consistent,
                "comparisons": comparison_results,
                "n_drifted": n_drifted,
                "n_total": len(comparison_results),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
