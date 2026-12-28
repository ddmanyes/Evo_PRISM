"""Evo_PRISM paper v2 figures, round 2: Fig.3 (full period), Fig.4 (failure taxonomy), Fig.5 (cross-platform timeline).

All inputs are aggregate counts already computed from the EP ledger, the sandbox job
directories and the conversation recorder (2026-10-12..2026-12-17); no sample data is read.
"""
import datetime as dt
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.patches import Patch
from ep_figure_style import apply_publication_style, finalize_figure, PALETTE, FigureStyle

apply_publication_style(FigureStyle(font_size=11, axes_linewidth=1.2))
P = PALETTE
INK = "#222222"
C_OK, C_FAIL, C_CAN = P["green_3"], P["red_strong"], P["neutral"]


def panel_labels(axs, x=-0.13, y=1.1):
    for a, lab in zip(axs, "abcdefgh"):
        a.text(x, y, lab, transform=a.transAxes, fontsize=15, fontweight="bold", va="top")


# ---------------------------------------------------------------- Figure 3 (full period)
fig, axs = plt.subplots(2, 2, figsize=(11, 8.2))

ax = axs[0, 0]
weeks = ["W42", "W43", "W44", "W45", "W46", "W47", "W48", "W49", "W50", "W51"]
ok = [20, 1, 0, 250, 47, 65, 0, 21, 15, 42]
fail = [3, 1, 0, 70, 28, 14, 0, 4, 11, 20]
can = [0, 0, 0, 4, 3, 0, 0, 0, 0, 2]
ax.bar(weeks, ok, color=C_OK, label="succeeded")
ax.bar(weeks, fail, bottom=ok, color=C_FAIL, label="failed")
ax.bar(weeks, can, bottom=[a + b for a, b in zip(ok, fail)], color=C_CAN, label="canceled")
ax.set_ylabel("Jobs per ISO week"); ax.legend(frameon=False, fontsize=9)
ax.set_title("Queue activity, 2026-10-13 to 12-17 (n = 621)", fontsize=10.5, loc="left")

ax = axs[0, 1]
tools = ["sandbox (agent code)", "r_spatial", "paper_methods", "sc_clustering", "regulation", "other tools"]
tok = [409, 11, 15, 7, 8, 11]
tfail = [116, 24, 0, 5, 0, 6]
tcan = [6, 1, 0, 2, 0, 0]
tot = [a + b + c for a, b, c in zip(tok, tfail, tcan)]
pk = [100 * a / t for a, t in zip(tok, tot)]
pf = [100 * a / t for a, t in zip(tfail, tot)]
pc = [100 * a / t for a, t in zip(tcan, tot)]
yy = list(range(len(tools)))
ax.barh(yy, pk, color=C_OK); ax.barh(yy, pf, left=pk, color=C_FAIL)
ax.barh(yy, pc, left=[a + b for a, b in zip(pk, pf)], color=C_CAN)
ax.set_yticks(yy); ax.set_yticklabels([f"{t}\nn = {n}" for t, n in zip(tools, tot)], fontsize=9)
ax.invert_yaxis(); ax.set_xlim(0, 100); ax.set_xlabel("Share of jobs (%)")
for i, f in enumerate(pf):
    if f > 0:
        ax.text(min(pk[i] + f / 2, 92), i, f"{f:.0f}%", va="center", ha="center", fontsize=8.5,
                color="white" if f > 12 else INK)
ax.set_title("Outcome by entry point (85.5% agent code)", fontsize=10.5, loc="left")

ax = axs[1, 0]
att = [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 13, 14, 16]
cnt = [137, 71, 26, 11, 7, 1, 2, 1, 1, 1, 1, 1, 1]
ax.bar([str(a) for a in att], cnt, color=P["blue_main"])
ax.set_xlabel("Revisions per task"); ax.set_ylabel("Tasks (n = 261)")
ax.set_title("Revisions needed per sandbox task", fontsize=10.5, loc="left")

ax = axs[1, 1]
bars = ax.bar(["first revision\nsucceeded", "eventually\nsucceeded"], [185 / 261 * 100, 258 / 261 * 100],
              color=[P["blue_secondary"], P["green_3"]], width=0.55)
ax.bar_label(bars, labels=["70.9% (185)", "98.9% (258)"], fontsize=9.5, padding=3)
ax.set_ylim(0, 112); ax.set_ylabel("Tasks (%)")
ax.set_title("Task-level success (n = 261)", fontsize=10.5, loc="left")

panel_labels(axs.flat)
print(finalize_figure(fig, "Fig3_deployment_usage", formats=["png", "svg", "pdf"], dpi=300, pad=1.0))

# ---------------------------------------------------------------- Figure 4 (failure taxonomy)
fig, (a1, a2) = plt.subplots(1, 2, figsize=(12.5, 4.9), gridspec_kw=dict(width_ratios=[1.3, 1]))
cats = ["Data assumption", "Sandbox boundary", "Code / API misuse", "Self-check caught",
        "Platform & environment", "Result registration"]
side = ["agent", "agent", "agent", "guard", "platform", "platform"]
n = [26, 24, 21, 21, 11, 10]
fixed = [25, 19, 15, 20, 8, 5]
col = {"agent": P["red_strong"], "guard": P["blue_secondary"], "platform": P["neutral"]}
yy = list(range(len(cats)))
a1.barh(yy, fixed, color=[col[s] for s in side])
a1.barh(yy, [a - b for a, b in zip(n, fixed)], left=fixed, color="white",
        edgecolor=[col[s] for s in side], hatch="///", lw=1.0)
for i, (a, b) in enumerate(zip(n, fixed)):
    a1.text(a + 0.6, i, f"{b}/{a} fixed", va="center", fontsize=8.8)
a1.set_yticks(yy); a1.set_yticklabels(cats, fontsize=9.5); a1.invert_yaxis()
a1.set_xlabel("Failed sandbox jobs (n = 113)"); a1.set_xlim(0, 36)
a1.legend(handles=[Patch(color=col["agent"], label="agent code"),
                   Patch(color=col["guard"], label="agent's own check"),
                   Patch(color=col["platform"], label="platform"),
                   Patch(fc="white", ec=INK, hatch="///", label="not fixed later")],
          frameon=False, fontsize=8.5, loc="lower right")
a1.set_title("Failure types and recovery", fontsize=10.5, loc="left")

wk = ["W45", "W46", "W47", "W49", "W50", "W51"]
jobs = [268, 66, 86, 17, 24, 52]
sb = [3, 5, 3, 0, 5, 8]
da = [15, 4, 5, 0, 1, 1]
a2.plot(wk, [100 * a / b for a, b in zip(sb, jobs)], marker="o", color=P["red_strong"],
        label="sandbox boundary")
a2.plot(wk, [100 * a / b for a, b in zip(da, jobs)], marker="s", color=P["blue_main"],
        label="data assumption")
a2.set_ylabel("Failures per job submitted (%)"); a2.set_xlabel("ISO week (W48: no jobs)")
a2.legend(frameon=False, fontsize=9)
a2.set_title("Boundary errors do not decline over time", fontsize=10.5, loc="left")
panel_labels([a1, a2], x=-0.08)
print(finalize_figure(fig, "Fig4_failure_taxonomy", formats=["png", "svg", "pdf"], dpi=300, pad=1.0))

# ---------------------------------------------------------------- Figure 5 (cross-platform timeline)
S = {"Codex": ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-18", "2026-10-22", "2026-11-03",
               "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-07", "2026-11-09", "2026-11-10",
               "2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17",
               "2026-11-18", "2026-11-19", "2026-11-21", "2026-11-26", "2026-11-28", "2026-12-02",
               "2026-12-14", "2026-12-17"],
     "Claude Code": ["2026-10-16", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-15", "2026-11-17",
                     "2026-11-18", "2026-11-19", "2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25",
                     "2026-11-30", "2026-12-10", "2026-12-11"]}
L = {"2026-10-13": (7, 0), "2026-10-14": (3, 0), "2026-10-22": (3, 1), "2026-11-03": (4, 1),
     "2026-11-04": (59, 12), "2026-11-05": (79, 3), "2026-11-06": (60, 13), "2026-11-07": (15, 2),
     "2026-11-09": (1, 0), "2026-11-11": (2, 0), "2026-11-15": (38, 18), "2026-11-21": (13, 7),
     "2026-11-22": (18, 4), "2026-11-23": (6, 0), "2026-11-25": (4, 0), "2026-11-26": (1, 0)}
D = lambda s: dt.datetime.strptime(s, "%Y-%m-%d")
fig, (b1, b2) = plt.subplots(2, 1, figsize=(11.5, 5.8), sharex=True,
                             gridspec_kw=dict(height_ratios=[1, 1.6]))
for i, (name, c) in enumerate([("Codex", P["blue_main"]), ("Claude Code", P["red_strong"])]):
    b1.scatter([D(d) for d in S[name]], [i] * len(S[name]), s=46, color=c, zorder=3)
b1.set_yticks([0, 1]); b1.set_yticklabels(["Codex", "Claude Code"]); b1.set_ylim(-0.6, 1.8)
b1.axvspan(D("2026-11-10"), D("2026-12-12"), color="#F2F2F2", zorder=0)
b1.text(D("2026-11-11"), 1.5, "both platforms alternate", fontsize=8.5, color="#555555")
b1.set_title("Days with agent sessions that referenced HF01_VH_SDS_D02", fontsize=10.5, loc="left")
days = sorted(L)
b2.bar([D(d) for d in days], [L[d][0] for d in days], color=C_OK, width=0.8, label="completed")
b2.bar([D(d) for d in days], [L[d][1] for d in days], bottom=[L[d][0] for d in days], color=C_FAIL,
       width=0.8, label="failed revision")
b2.set_ylabel("Ledger records / day"); b2.legend(frameon=False, fontsize=9, loc="upper right")
b2.annotate("locked replay s00–s13\n(128 output hashes audited)", xy=(D("2026-11-26"), 3),
            xytext=(D("2026-12-03"), 45), fontsize=8, ha="center",
            arrowprops=dict(arrowstyle="-", color="#888888", lw=0.8))
b2.set_ylim(0, 100)
b2.set_title("Analyses recorded in the ledger for this sample (n = 375 since 10-13)",
             fontsize=10.5, loc="left")
b2.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=0))
b2.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
b2.set_xlim(D("2026-10-10"), D("2026-12-19"))
panel_labels([b1, b2], x=-0.07, y=1.2)
print(finalize_figure(fig, "Fig5_crossplatform_timeline", formats=["png", "svg", "pdf"], dpi=300, pad=1.0))
