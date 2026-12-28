# Evo_PRISM v2 Reproducibility Package (`paper_v2_reproducibility/`)

This package contains the self-contained reproduction scripts, frozen public/synthetic fixtures, workflow-engine drift configs, and figure generation scripts for the v2 preprint:

> Chan C-J et al. (2026). **Evo_PRISM: Provenance-first managed execution for AI-agent bioinformatics — design and lessons from a laboratory deployment.** (Deployment data cutoff: 2026-12-17.)

> **Note on repository history:** This directory supersedes the legacy May 2026 `gigascience_reviewer_pack/` (which corresponded to the discarded v1 draft).

---

## What Is Included and Reproducible

| Manuscript Section | Artifact / Script | Runtime | Offline? | Expected Result |
|---|---|---:|:---:|---|
| **§2.2–§2.6** Provenance lifecycle (task→revision, failure retention, impact cascade, version comparison) | `python3 demo_minimal_lifecycle.py` | < 5 s | Yes | Retains failed `rev-001`, links `rev-002`, flags downstream cross-agent artifact via `artifact_relations`, separates legitimate variant from buggy output |
| **§3.4 & Supp. S5.1** Bulk RNA-seq DEG controlled error injection & legitimate variants | `controlled_experiments/benchmark_normalization_injection.py`, `benchmark_version_consistency_real.py` | ~20 s | Yes | Skipped normalisation Jaccard = **0.278** (`需重跑`); `parametric` vs `mean` fit Jaccard = **0.989–1.000** (`0/3` false alarms); `5/5` identical hashes |
| **§3.4 & Supp. S5.2** Pathway enrichment (ORA) background-universe inflation vs valid variants | `controlled_experiments/benchmark_enrichment_spatial_injection.py` (Part 1) | ~25 s | Yes | Omitted assayed background inflates pathways `9→70`, `11→130`, `7→51` (Jaccard **0.085–0.137**, `3/3` flagged); Fisher vs hypergeometric on assayed universe Jaccard = **1.000** (`0/3` false alarms) |
| **§3.4 & Supp. S5.3** Spatial transcriptomics (10x Visium `V1_Human_Lymph_Node`) spot normalisation/QC injection vs scaling variants | `controlled_experiments/benchmark_enrichment_spatial_injection.py` (Part 2) | ~15 s | Yes | Skipped spot normalisation (with identical summary QC) gives PCA Procrustes **0.726–0.795** (`3/3` ROIs flagged); CP10K vs Scanpy median-UMI gives Procrustes **0.0002–0.0052** (`0/3` false alarms) |
| **§3.4 & Supp. S5.4** Snakemake 9.23.1 & Nextflow 26.04.4 external-script drift observation | `controlled_experiments/pipeline_drift_test/` (`Snakefile`, `main.nf`, `README.md`) | ~30 s | Yes | External `compute_deg.py` modified in place without explicit script input declaration reuses cached Run 1 outputs (`0/2` re-runs) |
| **Figures 1–5** Publication figures | `figures/make_figures_v2.py` (Fig 1–2), `figures/make_figures_v2b.py` (Fig 3–5) | ~10 s | Yes | Vector `.pdf`/`.svg` and 300-DPI `.png` figures using `analysis.figure_style` |

**Scope of laboratory deployment statistics (§3.1–§3.3, §3.5–§3.6):** Usage, failure-taxonomy, cross-platform continuation, and stale-flag precision counts come from the laboratory production ledger (`2026-10-13` to `2026-12-17`, `n = 621` non-test jobs). Per the manuscript Data Use declaration, sample-level laboratory data and internal paths are not redistributed; full aggregation definitions and SQL schemas are documented in Supplementary S1, S4, and S6.

---

## Quick Start (~1 minute)

From the Evo_PRISM repository root (or inside the `evo-prism` Docker container):

```bash
# 1. Run the 5-second provenance lifecycle walkthrough (isolated DuckDB)
python3 paper_v2_reproducibility/demo_minimal_lifecycle.py

# 2. Run and verify all three-modality controlled version-comparison experiments (§3.4 / S5.1–S5.3)
python3 paper_v2_reproducibility/controlled_experiments/run_all_controlled_experiments.py
```

Required Python packages for running outside Docker:

```bash
pip install duckdb numpy pandas scipy statsmodels scikit-learn pydeseq2==0.5.4 gseapy==1.2.1 scanpy==1.11.5
```

---

## Directory Layout

```text
paper_v2_reproducibility/
├── README.md
├── demo_minimal_lifecycle.py
├── controlled_experiments/
│   ├── run_all_controlled_experiments.py
│   ├── benchmark_normalization_injection.py
│   ├── benchmark_version_consistency_real.py
│   ├── benchmark_enrichment_spatial_injection.py
│   └── pipeline_drift_test/
│       ├── README.md
│       ├── Snakefile
│       ├── main.nf
│       ├── compute_deg.py
│       ├── counts.csv
│       └── coldata.tsv
├── fixtures_v2/
│   ├── bulk_rna/
│   │   ├── deseq2_counts_top1000.csv
│   │   └── deseq2_coldata.tsv
│   ├── mouse_hallmark_kegg_gobp_v2023.gmt.gz
│   ├── visium_v1_human_lymph_node_top1000_counts.csv.gz
│   └── visium_v1_human_lymph_node_spot_metadata.csv.gz
├── figures/
│   ├── make_figures_v2.py
│   └── make_figures_v2b.py
└── results/
    └── expected_vs_observed_summary.json
```
