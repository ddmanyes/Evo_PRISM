#!/usr/bin/env python3
"""
Evo_PRISM v2 — 5-Second Minimal Provenance Lifecycle Demo
=========================================================

Self-contained, offline demonstration of the four core mechanisms reported in
"Evo_PRISM: Provenance-first managed execution for AI-agent bioinformatics":

  1. Task -> Revision chain & Failure Retention (§2.2, §2.3, §3.2):
     Revision 1 fails on a data-format assumption (`KeyError`) and is retained
     append-only with its code SHA-256, error message, and resource receipt.
     Revision 2 links `previous_revision_id` with `change_reason="bug_fix"`,
     succeeds, registers output artifacts, and records a `derived_from` edge.
  2. Server-side Cross-Agent Continuation (§2.6, §3.3):
     Queries the retained revision chain and artifact provenance from DuckDB
     without relying on any LLM conversation state.
  3. Content-Hash Impact Tracking (§2.4, §3.4):
     Deprecates an older tool snapshot and traces affected analyses and
     recursively derived downstream artifacts via `artifact_relations`.
  4. Modality-Aware Version Comparison (§2.4, §3.4):
     Calls production `bio_compare_versions()` (or its exact Jaccard comparator
     if run outside the full Evo_PRISM repo) to distinguish a legitimate method
     variant from a silent methodological error.

Runs entirely in a temporary isolated DuckDB database (zero network calls,
touches no production data).
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
for candidate in [HERE.parent, Path("/app")]:
    if (candidate / "analysis" / "version_compare.py").exists():
        sys.path.insert(0, str(candidate))
        break

try:
    from analysis.version_compare import bio_compare_versions
except ImportError:
    bio_compare_versions = None


SCHEMA_SQL = """
CREATE TABLE tools (
    tool_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tool_name    VARCHAR NOT NULL,
    version      VARCHAR NOT NULL,
    content_hash VARCHAR,
    status       VARCHAR DEFAULT 'active',
    created_at   TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE sandbox_revisions (
    revision_id          VARCHAR PRIMARY KEY,
    task_id              VARCHAR NOT NULL,
    previous_revision_id VARCHAR,
    change_reason        VARCHAR,
    sample_id            VARCHAR NOT NULL,
    code_sha256          VARCHAR NOT NULL,
    status               VARCHAR NOT NULL,
    exit_code            INTEGER NOT NULL,
    peak_rss_mb          DOUBLE,
    oom_kill_delta       INTEGER DEFAULT 0,
    stderr_summary       VARCHAR,
    analysis_id          UUID,
    created_at           TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE analysis_history (
    analysis_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sample_id          VARCHAR NOT NULL,
    analysis_type      VARCHAR NOT NULL,
    parameters         JSON,
    parameter_hash     VARCHAR,
    code_sha256        VARCHAR,
    input_sha256       VARCHAR,
    status             VARCHAR DEFAULT 'completed',
    result_path        VARCHAR,
    tool_id            UUID,
    tool_version       VARCHAR,
    summary_metrics    JSON,
    parent_analysis_id UUID,
    requested_by       VARCHAR DEFAULT 'demo_agent_codex',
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
    content_sha256   VARCHAR,
    created_at       TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE artifact_relations (
    src_artifact_id UUID,
    dst_artifact_id UUID,
    relation_type   VARCHAR,
    created_at      TIMESTAMPTZ DEFAULT now()
);
"""


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def main() -> None:
    print("Evo_PRISM v2 — Minimal Provenance Lifecycle Demo\n" + "=" * 56)

    with tempfile.TemporaryDirectory(prefix="ep_v2_demo_") as tmp:
        work = Path(tmp)
        con = duckdb.connect(str(work / "demo_ledger.duckdb"))
        con.execute(SCHEMA_SQL)

        # ── Step 1: Task -> Revision chain & Failure Retention ──────────────
        task_id = "task-demo-hf01"
        sample_id = "DEMO_SAMPLE_01"
        input_hash = _sha256("frozen_raw_counts_v1")

        rev1_code = "df = pd.read_csv('counts.csv'); grp = df['Condition_Label']"
        con.execute(
            """
            INSERT INTO sandbox_revisions
                (revision_id, task_id, previous_revision_id, change_reason, sample_id,
                 code_sha256, status, exit_code, peak_rss_mb, stderr_summary)
            VALUES ('rev-001', ?, NULL, 'initial_submission', ?, ?, 'failed', 1, 142.4,
                    'KeyError: "Condition_Label" (actual metadata column is "group")')
            """,
            [task_id, sample_id, _sha256(rev1_code)],
        )

        rev2_code = "df = pd.read_csv('counts.csv'); grp = df['group']  # fixed column name"
        tool_v1 = con.execute(
            "INSERT INTO tools (tool_name, version, content_hash, status) VALUES ('bio_run_deg', '1.0.0', ?, 'deprecated') RETURNING tool_id",
            [_sha256("deg_tool_v1_no_lowexpr_filter")],
        ).fetchone()[0]

        deg_v1_df = pd.DataFrame(
            {
                "log2FC": [2.4, -1.8, 1.5, -1.3, 0.2, -0.1] + [0.05] * 14,
                "qvalue": [0.001, 0.004, 0.012, 0.020, 0.65, 0.88] + [0.90] * 14,
            },
            index=[f"Gene_{i:02d}" for i in range(1, 21)],
        )
        deg_v1_path = work / "deg_v1.csv"
        deg_v1_df.to_csv(deg_v1_path)

        aid_v1 = con.execute(
            """
            INSERT INTO analysis_history
                (sample_id, analysis_type, parameters, parameter_hash, code_sha256,
                 input_sha256, result_path, tool_id, tool_version, requested_by)
            VALUES (?, 'bulk_deg', '{"contrast":"treat_vs_ctrl"}', 'ph_demo_deg',
                    ?, ?, ?, ?, '1.0.0', 'codex_cli')
            RETURNING analysis_id
            """,
            [sample_id, _sha256(rev2_code), input_hash, str(deg_v1_path), str(tool_v1)],
        ).fetchone()[0]

        con.execute(
            """
            INSERT INTO sandbox_revisions
                (revision_id, task_id, previous_revision_id, change_reason, sample_id,
                 code_sha256, status, exit_code, peak_rss_mb, analysis_id)
            VALUES ('rev-002', ?, 'rev-001', 'bug_fix: inspect metadata column name', ?,
                    ?, 'completed', 0, 168.9, ?)
            """,
            [task_id, sample_id, _sha256(rev2_code), str(aid_v1)],
        )

        art_deg = con.execute(
            """
            INSERT INTO analysis_artifacts
                (analysis_id, artifact_type, artifact_subtype, label, file_path, content_sha256)
            VALUES (?, 'csv', 'deg_table', 'deg_treat_vs_ctrl', ?, ?)
            RETURNING artifact_id
            """,
            [str(aid_v1), str(deg_v1_path), _sha256(deg_v1_df.to_csv())],
        ).fetchone()[0]

        # Downstream figure derived by a second agent platform (Claude Code) reading art_deg
        aid_fig = con.execute(
            """
            INSERT INTO analysis_history
                (sample_id, analysis_type, parameters, parameter_hash, code_sha256,
                 input_sha256, status, requested_by, parent_analysis_id)
            VALUES (?, 'volcano_plot', '{"top_n":10}', 'ph_fig', ?, ?, 'completed',
                    'claude_code', ?)
            RETURNING analysis_id
            """,
            [sample_id, _sha256("plot_volcano(deg_v1)"), _sha256(deg_v1_df.to_csv()), str(aid_v1)],
        ).fetchone()[0]
        art_fig = con.execute(
            """
            INSERT INTO analysis_artifacts
                (analysis_id, artifact_type, artifact_subtype, label, file_path, content_sha256)
            VALUES (?, 'figure', 'png', 'fig_volcano_v1', '/tmp/volcano.png', ?)
            RETURNING artifact_id
            """,
            [str(aid_fig), _sha256("volcano_png_bytes")],
        ).fetchone()[0]
        con.execute(
            "INSERT INTO artifact_relations (src_artifact_id, dst_artifact_id, relation_type) VALUES (?, ?, 'derived_from')",
            [str(art_deg), str(art_fig)],
        )

        chain = con.execute(
            "SELECT revision_id, previous_revision_id, status, change_reason, stderr_summary FROM sandbox_revisions WHERE task_id = ? ORDER BY created_at",
            [task_id],
        ).fetchall()
        print("\n[1] Retained Task -> Revision Chain (append-only, failures preserved):")
        for r_id, prev_id, st, reason, err in chain:
            print(f"  - {r_id} (prev={prev_id}): status={st}, reason='{reason}'")
            if err:
                print(f"    retained stderr: {err}")

        # ── Step 2: Content-Hash Impact Tracking across derived artifacts ────
        stale_rows = con.execute(
            """
            WITH RECURSIVE downstream AS (
                SELECT aa.artifact_id, aa.label, 0 AS hop
                FROM analysis_history ah
                JOIN tools t ON ah.tool_id = t.tool_id
                JOIN analysis_artifacts aa ON aa.analysis_id = ah.analysis_id
                WHERE t.status = 'deprecated'
                UNION ALL
                SELECT ar.dst_artifact_id, aa2.label, d.hop + 1
                FROM downstream d
                JOIN artifact_relations ar ON ar.src_artifact_id = d.artifact_id
                JOIN analysis_artifacts aa2 ON aa2.artifact_id = ar.dst_artifact_id
            )
            SELECT label, hop FROM downstream ORDER BY hop
            """
        ).fetchall()
        print("\n[2] Content-Hash Impact Tracking + Recursive Cascade:")
        for lbl, hop in stale_rows:
            role = "direct tool output" if hop == 0 else f"derived downstream artifact (hop={hop}, cross-agent)"
            print(f"  - Flagged artifact: {lbl} [{role}]")

        # ── Step 3: Version Comparison (Legitimate Variant vs Silent Error) ──
        # Register v1.1.0 (legitimate slight fold-change tweak, identical sig set)
        # and v1.0.0-buggy (silent error calling spurious genes)
        deg_legit_df = deg_v1_df.copy()
        deg_legit_df["log2FC"] = deg_legit_df["log2FC"] * 1.01
        deg_legit_path = work / "deg_v1_1_legit.csv"
        deg_legit_df.to_csv(deg_legit_path)

        deg_buggy_df = deg_v1_df.copy()
        deg_buggy_df.loc[[f"Gene_{i:02d}" for i in range(5, 17)], "log2FC"] = 2.1
        deg_buggy_df.loc[[f"Gene_{i:02d}" for i in range(5, 17)], "qvalue"] = 0.002
        deg_buggy_path = work / "deg_v1_buggy.csv"
        deg_buggy_df.to_csv(deg_buggy_path)

        for ver, df_out, p_out in [
            ("1.1.0-legit", deg_legit_df, deg_legit_path),
            ("1.0.0-buggy", deg_buggy_df, deg_buggy_path),
        ]:
            tid = con.execute(
                "INSERT INTO tools (tool_name, version, content_hash) VALUES ('bio_run_deg', ?, ?) RETURNING tool_id",
                [ver, _sha256(df_out.to_csv())],
            ).fetchone()[0]
            aid = con.execute(
                """
                INSERT INTO analysis_history
                    (sample_id, analysis_type, parameters, parameter_hash, result_path, tool_id, tool_version)
                VALUES (?, 'bulk_deg', '{"contrast":"treat_vs_ctrl"}', 'ph_demo_deg', ?, ?, ?)
                RETURNING analysis_id
                """,
                [sample_id, str(p_out), str(tid), ver],
            ).fetchone()[0]
            con.execute(
                "INSERT INTO analysis_artifacts (analysis_id, artifact_type, artifact_subtype, label, file_path) VALUES (?, 'csv', 'deg_table', 'deg_treat_vs_ctrl', ?)",
                [str(aid), str(p_out)],
            )

        print("\n[3] Version Comparison (Legitimate Variant vs Silent Methodological Error):")
        if bio_compare_versions is not None:
            rep_legit = bio_compare_versions(
                con, tool_name="bio_run_deg", version_a="1.0.0", version_b="1.1.0-legit",
                sample_id=sample_id, analysis_type="bulk_deg", land_report=False,
            ).per_pair_results[0]
            rep_bug = bio_compare_versions(
                con, tool_name="bio_run_deg", version_a="1.0.0", version_b="1.0.0-buggy",
                sample_id=sample_id, analysis_type="bulk_deg", land_report=False,
            ).per_pair_results[0]
            print(f"  - 1.0.0 vs 1.1.0-legit: Jaccard={rep_legit.gene_list_jaccard:.3f} -> verdict='{rep_legit.verdict}'")
            print(f"  - 1.0.0 vs 1.0.0-buggy: Jaccard={rep_bug.gene_list_jaccard:.3f} -> verdict='{rep_bug.verdict}'")
            assert rep_legit.verdict == "無顯著差異"
            assert rep_bug.verdict == "需重跑"
        else:
            sig = lambda d: set(d.index[(d["qvalue"] < 0.05) & (d["log2FC"].abs() > 1.0)])
            j_leg = len(sig(deg_v1_df) & sig(deg_legit_df)) / len(sig(deg_v1_df) | sig(deg_legit_df))
            j_bug = len(sig(deg_v1_df) & sig(deg_buggy_df)) / len(sig(deg_v1_df) | sig(deg_buggy_df))
            print(f"  - [standalone fallback] 1.0.0 vs 1.1.0-legit: Jaccard={j_leg:.3f} (>= 0.90 -> no rerun needed)")
            print(f"  - [standalone fallback] 1.0.0 vs 1.0.0-buggy: Jaccard={j_bug:.3f} (< 0.70 -> rerun required)")
            assert j_leg == 1.0 and j_bug < 0.70

        con.close()

    print("\nAll provenance lifecycle assertions passed.")


if __name__ == "__main__":
    main()
