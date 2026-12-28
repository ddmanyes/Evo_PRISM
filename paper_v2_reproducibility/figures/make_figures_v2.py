"""Evo_PRISM paper v2 figures (Fig.1 architecture, Fig.2 lineage, Fig.3 deployment usage).

Data for Fig.3 are aggregate counts from the EP job queue (500 most recent jobs,
2026-11-04..2026-12-16); no sample data is read.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
from ep_figure_style import apply_publication_style, finalize_figure, PALETTE, FigureStyle

apply_publication_style(FigureStyle(font_size=11, axes_linewidth=1.2))
P = PALETTE
INK = "#222222"
GREY = "#6B6B6B"
GREEN = "#2E7D32"


def box(ax, x, y, w, h, title, lines=(), fc="#FFFFFF", ec=P["blue_main"], title_color=None,
        fs=10.5, lfs=8.6, lw=1.4, step=0.042):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.006,rounding_size=0.014",
                                fc=fc, ec=ec, lw=lw, zorder=2))
    ax.text(x + w / 2, y + h - 0.022, title, ha="center", va="top", fontsize=fs,
            fontweight="bold", color=title_color or ec, zorder=3)
    for i, t in enumerate(lines):
        ax.text(x + w / 2, y + h - 0.066 - i * step, t, ha="center", va="top", fontsize=lfs,
                color=INK, zorder=3)


def arrow(ax, x0, y0, x1, y1, color=GREY, ls="-", lw=1.4, text=None, tx=0.0, ty=0.0):
    ax.annotate("", xy=(x1, y1), xytext=(x0, y0), zorder=5,
                arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, ls=ls,
                                shrinkA=0, shrinkB=0, mutation_scale=13))
    if text:
        ax.text((x0 + x1) / 2 + tx, (y0 + y1) / 2 + ty, text, fontsize=8, color=color,
                ha="center", va="center", zorder=4, bbox=dict(fc="white", ec="none", pad=0.6))


def band(ax, y, h, label):
    ax.add_patch(FancyBboxPatch((0.005, y), 0.99, h, boxstyle="round,pad=0,rounding_size=0.01",
                                fc="#F6F6F6", ec="none", zorder=0))
    ax.text(0.025, y + h / 2, label, rotation=90, ha="center", va="center", fontsize=8.5,
            color=GREY, fontweight="bold")


# ---------------------------------------------------------------- Figure 1
fig, ax = plt.subplots(figsize=(11.5, 9.4))
ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
band(ax, 0.88, 0.11, "Clients")
band(ax, 0.755, 0.105, "Gateway")
band(ax, 0.49, 0.245, "Execution")
band(ax, 0.26, 0.21, "Provenance")
band(ax, 0.0, 0.24, "Services")
cx = [0.06, 0.29, 0.52, 0.75]
names = [("AI coding agents", ["Claude Code / Codex"]), ("Chat clients", ["Claude Desktop, any MCP client"]),
         ("Web UI", ["history, artifacts, dashboard"]), ("Lab members", ["one API key per person"])]
for x, (t, l) in zip(cx, names):
    box(ax, x, 0.895, 0.2, 0.08, t, l, ec=P["blue_secondary"], step=0.03)
box(ax, 0.06, 0.77, 0.89, 0.075, "MCP server (HTTP, single entry point)",
    ["API-key authentication  ·  roles and per-sample access control  ·  every tool call logged"],
    fc="#EEF3FA", ec=P["blue_main"], step=0.03)
for x in cx:
    arrow(ax, x + 0.1, 0.888, x + 0.1, 0.852)
box(ax, 0.06, 0.505, 0.4, 0.2, "Path A: registered tools (HELIX)",
    ["bio_find_tool: local embedding search, no LLM call",
     "bulk / spatial / single-cell / segmentation / R",
     "each version: source hash, revision count,",
     "health score, hotspot and stagnation flags"],
    fc="#F3FAF3", ec=GREEN, title_color=GREEN, step=0.033)
box(ax, 0.55, 0.505, 0.4, 0.2, "Path B: managed sandbox queue",
    ["agent-written code runs as task -> revision",
     "a retry must cite the previous revision + reason",
     "CPU / GPU (host-native) / R workers, resource limits",
     "per-job receipt: exit code, stderr, RSS, OOM delta"],
    fc="#FDF4F3", ec=P["red_strong"], title_color=P["red_strong"], step=0.033)
arrow(ax, 0.3, 0.763, 0.26, 0.712, text="tool found", tx=-0.06)
arrow(ax, 0.7, 0.763, 0.75, 0.712, text="no suitable tool", tx=0.075)
arrow(ax, 0.543, 0.545, 0.467, 0.545, color=GREEN, ls="--")
ax.text(0.505, 0.6, "promotion\n(human-\napproved)", ha="center", va="center", fontsize=8, color=GREEN)
box(ax, 0.06, 0.275, 0.89, 0.16, "Provenance ledger (ENGRAM)",
    ["analysis_history: sample, tool version (tool_id), code SHA-256, parameters, input hashes, status",
     "analysis_artifacts + artifact_relations: every figure / table / report with derived_from edges",
     "failed and canceled revisions are kept, never overwritten"],
    fc="#F4F1F8", ec=P["violet"], title_color=P["violet"], step=0.033)
arrow(ax, 0.26, 0.499, 0.26, 0.442, text="completed / failed", tx=0.08)
arrow(ax, 0.75, 0.499, 0.75, 0.442, text="completed / failed", tx=0.08)
sx = [0.06, 0.288, 0.516, 0.744]
svc = [("History reuse", ["semantic search of past", "analyses; cache key =", "input hash + tool version"]),
       ("Impact tracking", ["tool upgrade -> stale", "analyses and downstream", "artifacts (recursive query)"]),
       ("Version comparison", ["rerun old vs new version,", "compare outputs (Jaccard)", "-> rerun or no change"]),
       ("Result delivery", ["figures and tables by id,", "not pasted into the", "model context"])]
for x, (t, l) in zip(sx, svc):
    box(ax, x, 0.06, 0.206, 0.145, t, l, ec=P["teal"], title_color=P["teal"], lfs=8.2, step=0.03)
    arrow(ax, x + 0.103, 0.268, x + 0.103, 0.212, color=P["violet"])
ax.text(0.505, 0.022, "Storage: raw data read-only (L3)  ·  converted Parquet / DuckDB (L2)  ·  metadata store "
        "(DuckDB or PostgreSQL)  ·  daily backup", ha="center", va="center", fontsize=8.6, color=GREY)
print(finalize_figure(fig, "Fig1_architecture", formats=["png", "svg", "pdf"], dpi=300, pad=0.5))

# ---------------------------------------------------------------- Figure 2
fig, ax = plt.subplots(figsize=(11.5, 6.8))
ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
ax.text(0.005, 0.99, "a", fontsize=15, fontweight="bold", va="top")
ax.text(0.04, 0.98, "One analysis task: every attempt is a revision, and failed revisions stay in the ledger",
        fontsize=10.5, va="top", color=INK)
revs = [("rev 1: failed", ["TypeError: int64 not", "JSON serializable"], P["red_1"], P["red_strong"]),
        ("rev 2: failed", ["AssertionError", "(validation gate)"], P["red_1"], P["red_strong"]),
        ("rev 3: succeeded", ["analysis_id issued", "artifacts registered"], P["green_1"], GREEN)]
xs = [0.04, 0.29, 0.54]
for x, (t, msg, fc, ec) in zip(xs, revs):
    box(ax, x, 0.64, 0.2, 0.27, t, msg + ["", "code SHA-256, parameters", "stderr, resource receipt"],
        fc=fc, ec=ec, lfs=8.2, step=0.036)
arrow(ax, 0.245, 0.775, 0.285, 0.775, text="bug_fix", ty=0.062)
arrow(ax, 0.495, 0.775, 0.535, 0.775, text="bug_fix", ty=0.062)
box(ax, 0.79, 0.64, 0.19, 0.27, "Artifacts", ["volcano.png", "deg_table.csv", "heatmap.png",
                                              "enrichment.csv", "(derived_from deg_table)"],
    ec=P["violet"], title_color=P["violet"], lfs=8.2, step=0.036)
arrow(ax, 0.747, 0.775, 0.783, 0.775)

ax.plot([0.01, 0.99], [0.585, 0.585], color="#DDDDDD", lw=1)
ax.text(0.005, 0.565, "b", fontsize=15, fontweight="bold", va="top")
ax.text(0.04, 0.555, "Tool upgrade: impact tracking lists what may be stale; version comparison decides "
        "whether it matters", fontsize=10.5, va="top", color=INK)
box(ax, 0.04, 0.17, 0.2, 0.28, "Tool upgraded", ["bio_run_deg", "v1.2 -> v1.3", "new source hash,",
                                                "revision_count + 1"], ec=P["blue_main"], step=0.038)
box(ax, 0.31, 0.17, 0.25, 0.28, "Impact tracking", ["analyses with tool_id = v1.2", "and derived artifacts",
                                                    "confidence 1.0 / 0.9 / 0.6", "(exact / same run /",
                                                    "name heuristic)"], ec=P["violet"],
    title_color=P["violet"], step=0.038)
box(ax, 0.63, 0.17, 0.2, 0.28, "Version comparison", ["rerun both versions", "on the same input,",
                                                     "DEG-set Jaccard"], ec=P["teal"],
    title_color=P["teal"], step=0.038)
arrow(ax, 0.247, 0.31, 0.303, 0.31)
arrow(ax, 0.567, 0.31, 0.623, 0.31)
box(ax, 0.87, 0.33, 0.115, 0.12, ">= 0.70", ["no material", "change"], fc=P["green_1"], ec=GREEN,
    lfs=8.2, step=0.034)
box(ax, 0.87, 0.17, 0.115, 0.12, "< 0.70", ["rerun", "downstream"], fc=P["red_1"], ec=P["red_strong"],
    lfs=8.2, step=0.034)
arrow(ax, 0.837, 0.34, 0.863, 0.385)
arrow(ax, 0.837, 0.28, 0.863, 0.235)
ax.text(0.5, 0.075, "Controlled test (pydeseq2, 24 samples): legitimate dispersion-fit change, Jaccard 0.989-1.000 "
        "-> no change;  injected skipped-normalisation bug, Jaccard 0.278 -> rerun", ha="center",
        fontsize=8.6, color=GREY)
print(finalize_figure(fig, "Fig2_lineage", formats=["png", "svg", "pdf"], dpi=300, pad=0.5))

# ---------------------------------------------------------------- Figure 3
fig, axs = plt.subplots(2, 2, figsize=(11, 8.2))
C_OK, C_FAIL, C_CAN = P["green_3"], P["red_strong"], P["neutral"]

ax = axs[0, 0]
weeks = ["W45", "W46", "W47", "W48", "W49", "W50", "W51"]
ok = [194, 47, 65, 0, 21, 15, 39]; fail = [37, 28, 14, 0, 4, 11, 18]; can = [2, 3, 0, 0, 0, 0, 2]
ax.bar(weeks, ok, color=C_OK, label="succeeded")
ax.bar(weeks, fail, bottom=ok, color=C_FAIL, label="failed")
ax.bar(weeks, can, bottom=[a + b for a, b in zip(ok, fail)], color=C_CAN, label="canceled")
ax.set_ylabel("Jobs per ISO week (W48: no jobs)"); ax.legend(frameon=False, fontsize=9)
ax.set_title("Queue activity, 2026-11-04 to 12-16 (n = 500)", fontsize=10.5, loc="left")

ax = axs[0, 1]
tools = ["sandbox (agent code)", "r_spatial", "paper_methods", "regulation", "bulk_eda"]
tok = [356, 2, 15, 8, 0]; tfail = [96, 15, 0, 0, 1]; tcan = [6, 1, 0, 0, 0]
tot = [a + b + c for a, b, c in zip(tok, tfail, tcan)]
pk = [100 * a / t for a, t in zip(tok, tot)]; pf = [100 * a / t for a, t in zip(tfail, tot)]
pc = [100 * a / t for a, t in zip(tcan, tot)]
yy = list(range(len(tools)))
ax.barh(yy, pk, color=C_OK); ax.barh(yy, pf, left=pk, color=C_FAIL)
ax.barh(yy, pc, left=[a + b for a, b in zip(pk, pf)], color=C_CAN)
ax.set_yticks(yy); ax.set_yticklabels([f"{t}\nn = {n}" for t, n in zip(tools, tot)], fontsize=9)
ax.invert_yaxis(); ax.set_xlim(0, 100); ax.set_xlabel("Share of jobs (%)")
for i, f in enumerate(pf):
    if f > 0:
        ax.text(min(pk[i] + f / 2, 92), i, f"{f:.0f}% failed", va="center", ha="center", fontsize=8.5,
                color="white" if f > 12 else INK)
ax.set_title("Outcome by entry point (92% of jobs are agent code)", fontsize=10.5, loc="left")

ax = axs[1, 0]
att = [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 14, 16]
cnt = [114, 63, 22, 9, 6, 2, 2, 1, 1, 1, 1, 1]
ax.bar([str(a) for a in att], cnt, color=P["blue_main"])
ax.set_xlabel("Revisions per task"); ax.set_ylabel("Tasks (n = 223)")
ax.set_title("Revisions needed per task", fontsize=10.5, loc="left")

ax = axs[1, 1]
bars = ax.bar(["first revision\nsucceeded", "eventually\nsucceeded"], [159 / 223 * 100, 220 / 223 * 100],
              color=[P["blue_secondary"], P["green_3"]], width=0.55)
ax.bar_label(bars, labels=["71.3% (159)", "98.7% (220)"], fontsize=9.5, padding=3)
ax.set_ylim(0, 112); ax.set_ylabel("Tasks (%)")
ax.set_title("Task-level success (n = 223)", fontsize=10.5, loc="left")

for a, lab in zip(axs.flat, "abcd"):
    a.text(-0.13, 1.1, lab, transform=a.transAxes, fontsize=15, fontweight="bold", va="top")
print(finalize_figure(fig, "Fig3_deployment_usage", formats=["png", "svg", "pdf"], dpi=300, pad=1.0))
