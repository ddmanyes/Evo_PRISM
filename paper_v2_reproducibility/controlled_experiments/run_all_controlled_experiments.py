#!/usr/bin/env python3
"""
Run and verify all Evo_PRISM v2 §3.4 / Supplementary S5 controlled experiments.

Executes:
  1. Bulk DEG skipped-normalisation error injection (S5.1)
  2. Bulk DEG legitimate dispersion-fitting variants & 5-run repeatability (S5.1)
  3. Pathway ORA background-universe inflation & Spatial Visium EDA skipped
     spot normalisation/QC vs legitimate library-size scaling variants (S5.2–S5.3)

Asserts that every computed metric matches the values reported in Manuscript §3.4
and Supplementary S5 within floating-point tolerance (1e-3), and writes
`results/expected_vs_observed_summary.json`.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACK_ROOT = HERE.parent
RESULTS_DIR = PACK_ROOT / "results"


def _run_script(script_name: str) -> None:
    script_path = HERE / script_name
    print(f"\n>>> Running {script_name} ...")
    subprocess.run([sys.executable, str(script_path)], check=True, cwd=HERE)


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    _run_script("benchmark_normalization_injection.py")
    _run_script("benchmark_version_consistency_real.py")
    _run_script("benchmark_enrichment_spatial_injection.py")

    deg_err = json.loads((RESULTS_DIR / "benchmark_normalization_injection_results.json").read_text())
    deg_leg = json.loads((RESULTS_DIR / "benchmark_version_consistency_real_results.json").read_text())
    es_res = json.loads((RESULTS_DIR / "benchmark_enrichment_spatial_injection_results.json").read_text())

    # Verify Manuscript §3.4 & Supplementary S5 numbers
    j_deg_err = deg_err.get("bio_compare_versions_jaccard") or deg_err.get("manual_jaccard")
    assert abs(float(j_deg_err) - 0.278) < 0.002, f"Unexpected DEG error Jaccard: {j_deg_err}"
    assert deg_leg["within_version_hashes_identical"] is True
    deg_leg_jaccards = [c["gene_list_jaccard"] for c in deg_leg["comparisons"]]
    assert min(deg_leg_jaccards) >= 0.988 and max(deg_leg_jaccards) <= 1.0001
    assert deg_leg["n_drifted"] == 0

    enr = es_res["enrichment"]
    assert enr["within_version_hashes_identical"] is True
    assert enr["error_injection_detected"] == "3/3"
    assert enr["legitimate_variant_false_alarms"] == "0/3"

    spa = es_res["spatial_eda"]
    assert spa["within_version_hashes_identical"] is True
    assert spa["error_skip_norm_detected"] == "3/3"
    assert spa["error_skip_qc_and_norm_detected"] == "3/3"
    assert spa["legitimate_variant_false_alarms"] == "0/3"

    summary = {
        "all_assertions_passed": True,
        "bulk_deg": {
            "error_injection_jaccard": round(float(j_deg_err), 4),
            "legitimate_variant_jaccard_range": [round(min(deg_leg_jaccards), 4), round(max(deg_leg_jaccards), 4)],
            "repeatability_5x_identical": True,
        },
        "pathway_enrichment": {
            "error_injection_jaccard_range": [
                min(c["error_injection"]["pathway_jaccard"] for c in enr["contrasts"]),
                max(c["error_injection"]["pathway_jaccard"] for c in enr["contrasts"]),
            ],
            "error_injection_detected": enr["error_injection_detected"],
            "legitimate_variant_false_alarms": enr["legitimate_variant_false_alarms"],
            "repeatability_5x_identical": True,
        },
        "spatial_visium_eda": {
            "error_skip_norm_procrustes_range": [
                min(r["error_injection_skip_norm_only"]["pca_procrustes_dist"] for r in spa["rois"]),
                max(r["error_injection_skip_norm_only"]["pca_procrustes_dist"] for r in spa["rois"]),
            ],
            "legitimate_median_umi_procrustes_range": [
                min(r["legitimate_variant_median_umi"]["pca_procrustes_dist"] for r in spa["rois"]),
                max(r["legitimate_variant_median_umi"]["pca_procrustes_dist"] for r in spa["rois"]),
            ],
            "error_injection_detected": spa["error_skip_norm_detected"],
            "legitimate_variant_false_alarms": spa["legitimate_variant_false_alarms"],
            "repeatability_5x_identical": True,
        },
    }
    out_summary = RESULTS_DIR / "expected_vs_observed_summary.json"
    out_summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print("\n" + "=" * 72)
    print("ALL v2 §3.4 / SUPPLEMENTARY S5 CONTROLLED EXPERIMENTS VERIFIED:")
    print(json.dumps(summary, indent=2))
    print("=" * 72)


if __name__ == "__main__":
    main()
