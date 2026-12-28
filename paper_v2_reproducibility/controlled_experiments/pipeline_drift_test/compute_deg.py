"""單一分析步驟：讀 counts.csv，輸出 DEG 結果。此為 v_buggy（跳過標準化）版本。
供 Snakemake/Nextflow 真實方法漂移偵測測試使用。

刻意注入的錯誤：完全跳過 DESeq2 標準化，直接對 raw counts 做 log2FC + t-test。
"""
import sys

import numpy as np
import pandas as pd
from scipy import stats
from statsmodels.stats.multitest import multipletests

counts_path, coldata_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]

counts = pd.read_csv(counts_path, index_col=0)
coldata = pd.read_csv(coldata_path, sep="\t", index_col=0)
shared = [s for s in counts.columns if s in coldata.index]
counts, coldata = counts[shared], coldata.loc[shared]

a_samples = coldata.index[coldata["group"] == "pw24hr"].tolist()
b_samples = coldata.index[coldata["group"] == "ctrl"].tolist()
raw_a = counts[a_samples].astype(float)
raw_b = counts[b_samples].astype(float)

log2fc = np.log2(raw_a.mean(axis=1) + 1) - np.log2(raw_b.mean(axis=1) + 1)
_, pvals = stats.ttest_ind(raw_a.to_numpy(), raw_b.to_numpy(), axis=1, equal_var=False)
pvals = np.nan_to_num(pvals, nan=1.0)
_, qvals, _, _ = multipletests(pvals, method="fdr_bh")

res = pd.DataFrame({"log2FC": log2fc.to_numpy(), "qvalue": qvals}, index=counts.index)
res.to_csv(out_path)
print(f"v_buggy (no normalization): wrote {out_path}, {len(res)} genes")
