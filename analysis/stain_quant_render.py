"""Static trial reports, figures, and blinded review bundle for EP runs."""

from pathlib import Path
from analysis.path_utils import read_back_bytes
from analysis.stain_quant_overlay import build_mask_overlay
import base64
import hashlib
import html
import json
import zipfile

import numpy as np
from PIL import Image, ImageDraw
from skimage import measure
from skimage.segmentation import find_boundaries
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

COLORS = ["#81909d", "#007f91", "#d77a22", "#a442a1", "#b7a01a"]
CLASSES = ["A-B-", "A+B-", "A-B+", "A+B+", "UNKNOWN"]


def _norm(a, low, high):
    return np.clip((a.astype(float) - low) / max(high - low, 1e-9), 0, 1)


def _blob(path):
    return "data:image/png;base64," + base64.b64encode(read_back_bytes(path)).decode()


def _save(fig, path):
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def render_result(folder, raw, corrected, labels, cells, summary):
    names = summary["marker_names"]
    n = len(cells)
    physical = summary["physical_um_per_pixel"]
    scale = [physical["x"], physical["y"]] if physical else [1, 1]
    unit = "um" if physical else "px"
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9})
    fig, axes = plt.subplots(2, 3, figsize=(14, 8.5), layout="constrained")
    if n:
        for ax, marker in zip(axes[0, :2], ["A", "B"]):
            vals = np.sort(cells[marker + "_signal"])
            ax.step(
                vals, np.arange(1, n + 1) / n, where="post", color=COLORS[1 if marker == "A" else 3]
            )
            q1, med, q3 = np.quantile(vals, [0.25, 0.5, 0.75])
            ax.axvspan(q1, q3, alpha=0.15, color="#728eaa")
            ax.axvline(med, ls="--", lw=1, color="#345")
            ax.set(
                xlabel="Ring signal (respective detector-equivalent scale)",
                ylabel="Cumulative fraction",
                title=f"Marker {marker} | n={n}\nmedian {med:.1f}, Q1-Q3 {q1:.1f}-{q3:.1f}",
            )
        for cls, color in zip(CLASSES, COLORS):
            part = cells[cells["class"] == cls]
            axes[0, 2].scatter(
                part.A_signal, part.B_signal, s=10, c=color, label=f"{cls} ({len(part)})", alpha=0.8
            )
            axes[1, 1].scatter(part.cx * scale[0], part.cy * scale[1], c=color, s=9, alpha=0.8)
        axes[0, 2].legend(fontsize=7)
        for marker, direction in [("A", "x"), ("B", "y")]:
            gate = summary["thresholds"][marker]
            if gate is None:
                continue
            ax = axes[0, 2]
            if direction == "x":
                ax.axvline(gate, ls="--", lw=0.8, color="#456")
                ax.axvspan(gate * 0.85, gate * 1.15, color="#777", alpha=0.1)
            else:
                ax.axhline(gate, ls="--", lw=0.8, color="#456")
                ax.axhspan(gate * 0.85, gate * 1.15, color="#777", alpha=0.1)
        counts = [summary["counts"][c] for c in CLASSES]
        axes[1, 0].barh(CLASSES, np.array(counts) / n * 100, color=COLORS)
        axes[1, 0].set_xlim(0, 115)
        for i, v in enumerate(counts):
            axes[1, 0].text(
                v / n * 100 + 1, i, f"{v}/{n} ({v / n * 100:.2f}%)", va="center", fontsize=8
            )
        axes[1, 2].hist(cells.area * scale[0] * scale[1], bins=min(35, max(1, n)), color="#56839c")
    else:
        for ax in axes.flat:
            ax.text(
                0.5,
                0.5,
                "No candidates detected\nManual missed-object scan available",
                ha="center",
                va="center",
                transform=ax.transAxes,
            )
    axes[0, 2].set(
        xlabel="Marker A ring signal",
        ylabel="Marker B ring signal",
        title="Joint calls; gray bands = gate +/-15%",
    )
    axes[1, 0].set(
        xlabel="Percent of ALL candidates; UNKNOWN retained", title="Five-state composition"
    )
    axes[1, 1].set(
        xlim=(0, labels.shape[1] * scale[0]),
        ylim=(labels.shape[0] * scale[1], 0),
        xlabel="x (" + unit + ")",
        ylabel="y (" + unit + ")",
        title="Candidate nuclear centers",
        aspect="equal",
    )
    axes[1, 2].set(
        xlabel="Nuclear area (" + unit + "^2)",
        ylabel="Candidates",
        title="Nuclear area, not whole-cell area",
    )
    fig.suptitle(
        f"EP fluorescence trial | method={summary['method']} | n={n}\nNo independent validation; no between-group p values or biological-replicate CI",
        fontsize=13,
    )
    _save(fig, folder / "overview.png")
    limits = [np.percentile(a, [1, 99.5]) for a in raw]
    dna = _norm(raw[0], *limits[0])
    composite = np.stack([_norm(raw[2], *limits[2]), _norm(raw[1], *limits[1]), dna], axis=-1)
    fig, ax = plt.subplots(figsize=(7, 7), layout="constrained")
    ax.imshow(composite * 0.6)
    for c, color in zip(CLASSES, COLORS):
        part = cells[cells["class"] == c]
        ax.scatter(part.cx, part.cy, s=9, c=color, label=f"{c} ({len(part)})")
    ax.set(
        xlim=(0, labels.shape[1]),
        ylim=(labels.shape[0], 0),
        xlabel="x (px)",
        ylabel="y (px)",
        title="Raw image with candidate centers | no spatial inference",
    )
    ax.legend(fontsize=7, loc="upper right")
    _save(fig, folder / "spatial.png")
    build_mask_overlay(folder, raw, labels, cells, summary)
    make_review(folder, raw, corrected, labels, cells, summary, limits, composite)
    escaped_names = [html.escape(x) for x in names]
    d = summary["double_positive_fraction_all"]
    k = summary["double_positive_fraction_joint_known"]
    metrics = (
        f"雙陽／全部：{summary['counts']['A+B+']}/{n}"
        + (f"＝{d * 100:.2f}%" if d is not None else "（無分母）")
        + "；雙陽／雙標記可判讀："
        + str(summary["counts"]["A+B+"])
        + "/"
        + str(summary["n_joint_known"])
        + (f"＝{k * 100:.2f}%" if k is not None else "（無分母）")
    )
    notes = f"方法：{summary['method']}。A＝{escaped_names[0]}；B＝{escaped_names[1]}。UNKNOWN＝{summary['counts']['UNKNOWN']}。背景模式：{summary['correction']['background_subtraction']}；照明校正：{summary['correction']['method']}。"
    warning = "試用結果：模型候選不等於確認細胞。核外環是胞質／膜訊號代理。尚無陰性／串色對照與人工實例GT，PQ/RQ/SQ/Recall及組間p值均未計算；個人核對不等於兩位獨立人工。"
    body = (
        '<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><title>EP螢光定量試用報告</title><style>body{font:16px/1.7 system-ui;max-width:1200px;padding:24px;margin:auto;color:#24374a}img{width:100%}table{border-collapse:collapse}td,th{padding:8px;border-bottom:1px solid #ddd}.notice{padding:16px;background:#fff1cc}</style><h1>EP螢光定量試用報告</h1><p class="notice">'
        + warning
        + "</p><p>"
        + notes
        + "</p><p>"
        + metrics
        + '</p><img alt="定量總覽" src="'
        + _blob(folder / "overview.png")
        + '"><img alt="候選空間位置" src="'
        + _blob(folder / "spatial.png")
        + '"><h2>描述性統計</h2><p>全部候選與非碰邊候選分列；候選間SD不是生物複本SEM。ADU-equivalent不代表跨標記可比較的絕對蛋白量。沒有物理尺度時只報px。</p>'
        + '<div style="overflow:auto">'
        + __import__("pandas").DataFrame(summary["descriptive"]).to_html(index=False, escape=True)
        + "</div></html>"
    )
    overlay_note = (
        '<h2>核與實際量測核外環</h2><p>青色為核內側輪廓，琥珀色為完整核外環（不含任何核像素）。遮罩已與此分析量測的全部像素 hash 核對一致。下載 mask_overlay_v1.html 可離線切換核輪廓、環範圍、候選 ID 與環透明度。</p><img alt="原圖、核輪廓與實際核外環" src="'
        + _blob(folder / "mask_overlay.png")
        + '">'
    )
    body = body.replace("</html>", overlay_note + "</html>")
    measurement_note = ""
    if summary.get("measurements"):
        measurement_note = "<h2>逐物件量測檔案</h2><p>measurements_v1.csv：核／環像素數、既有均值與積分強度；measurement_manifest_v1.json：版本、定義、尺度與分母；label_mapping_v1.csv：原始遮罩至核對標籤對照。請由分析結果頁下載。量測來自既有 corrected 路徑（未校正時為原像素直通），不是另一套 raw 結果。積分強度以既有 float32 像素做 float64 累加，空環為 NA；判陽與 UNKNOWN 規則維持原均值語意。</p>"
        body = body.replace("</html>", measurement_note + "</html>")
    (folder / "report.html").write_text(body, encoding="utf-8")
    md = (
        "# EP螢光定量試用\n\n"
        + warning
        + "\n\n"
        + notes
        + "\n\n"
        + metrics
        + "\n\n![定量總覽]("
        + _blob(folder / "overview.png")
        + ")\n\n![候選空間位置]("
        + _blob(folder / "spatial.png")
        + ")\n"
    )
    md += (
        "\n\n## 核與實際核外環\n\n![核輪廓與核外環]("
        + _blob(folder / "mask_overlay.png")
        + ")\n\n可由分析頁下載 mask_overlay_v1.html 離線調整顯示；遮罩與量測完整像素 hash 相符。\n"
    )
    if measurement_note:
        md += "\n\n逐物件量測：measurements_v1.csv、measurement_manifest_v1.json、label_mapping_v1.csv；既有 corrected 路徑、float32 像素／float64 sum，空環 NA，判陽與 UNKNOWN 不變。\n"
    (folder / "report.md").write_text(md, encoding="utf-8")


def make_review(folder, raw, corrected, labels, cells, summary, limits, composite):
    root = folder / "review"
    (root / "cards").mkdir(parents=True)
    h, w = labels.shape
    Image.fromarray(np.uint8(_norm(raw[0], *limits[0]) * 255)).save(root / "roi_dna.png")
    Image.fromarray(np.uint8(composite * 255)).save(root / "roi_composite.png")
    candidates = []
    props = {p.label: p for p in measure.regionprops(labels)}
    for p in props.values():
        y0, x0, y1, x1 = p.bbox
        padded = np.pad(labels[y0:y1, x0:x1] == p.label, 1)
        paths = []
        for contour in measure.find_contours(padded.astype(float), 0.5):
            xy = measure.approximate_polygon(contour, tolerance=0.25)
            paths.append("M" + "L".join(f"{x + x0 - 1:.1f},{y + y0 - 1:.1f}" for y, x in xy) + "Z")
        candidates.append(
            {
                "id": int(p.label),
                "x": float(p.centroid[1]),
                "y": float(p.centroid[0]),
                "path": " ".join(paths),
            }
        )
    selected = (
        sorted(
            np.random.default_rng(20261017)
            .choice(cells.label.to_numpy(), min(48, len(cells)), replace=False)
            .tolist()
        )
        if len(cells)
        else []
    )
    cards, mapping = [], []
    for i, label in enumerate(selected, 1):
        rid = f"R{i:03}"
        p = props[label]
        cy, cx = p.centroid
        side = max(64, p.bbox[2] - p.bbox[0] + 24, p.bbox[3] - p.bbox[1] + 24)
        x0, y0 = max(0, int(cx - side / 2)), max(0, int(cy - side / 2))
        x1, y1 = min(w, x0 + side), min(h, y0 + side)
        boundary = find_boundaries(labels[y0:y1, x0:x1] == label, mode="inner")
        canvas = Image.new("RGB", (620, 390), "white")
        draw = ImageDraw.Draw(canvas)
        draw.text((12, 7), rid + " | target nucleus in cyan | no model calls shown", fill="black")
        for row, array in enumerate([raw, corrected]):
            imgs = [
                np.repeat(_norm(array[c, y0:y1, x0:x1], *limits[c])[..., None], 3, axis=-1)
                for c in range(3)
            ]
            imgs.append(
                np.stack(
                    [
                        _norm(array[2, y0:y1, x0:x1], *limits[2]),
                        _norm(array[1, y0:y1, x0:x1], *limits[1]),
                        _norm(array[0, y0:y1, x0:x1], *limits[0]),
                    ],
                    axis=-1,
                )
            )
            for col, (image, name) in enumerate(zip(imgs, ["DNA", "A", "B", "Composite"])):
                image[boundary] = [0, 1, 1]
                panel = Image.fromarray(np.uint8(image * 255)).resize(
                    (140, 140), Image.Resampling.BILINEAR
                )
                x, y = 10 + 154 * col, 52 + 173 * row
                canvas.paste(panel, (x, y))
                draw.text((x, y - 18), ("Raw " if row == 0 else "Corrected ") + name, fill="black")
        path = root / "cards" / f"{rid}.png"
        canvas.save(path)
        cards.append(
            {
                "review_id": rid,
                "image": "cards/" + path.name,
                "sha256": hashlib.sha256(read_back_bytes(path)).hexdigest(),
            }
        )
        mapping.append({"review_id": rid, "candidate_label": label})
    # No class strata or AI decisions enter the blinded page or export schema.
    signature = hashlib.sha256(
        json.dumps(
            {
                "analysis_id": summary["analysis_id"],
                "source": summary["provenance"],
                "cards": cards,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    dataset = {
        "id": summary["analysis_id"],
        "signature": signature,
        "width": w,
        "height": h,
        "cards": cards,
        "candidates": candidates,
        "marker_names": summary["marker_names"],
        "scope": "trial development review; points are not instance GT",
        "ep_api_base": "/api/stain-quant/runs/" + summary["analysis_id"],
    }
    (root / "dataset.json").write_text(json.dumps(dataset, separators=(",", ":")))
    (folder / "review_mapping.json").write_text(json.dumps(mapping))
    assets = Path(__file__).parent.parent / "server/static/stain_review"
    page = (assets / "index.html").read_text()
    for marker, filename in [
        ("/*STYLE*/", "styles.css"),
        ("/*CORE*/", "review-core.js"),
        ("/*APP*/", "app.js"),
    ]:
        page = page.replace(marker, (assets / filename).read_text())
    for marker, value in [
        ("__WIDTH__", w),
        ("__HEIGHT__", h),
        ("__CARD_COUNT__", len(cards)),
        ("__CANDIDATE_COUNT__", len(candidates)),
        ("__MARKER_A_NAME__", html.escape(summary["marker_names"][0])),
        ("__MARKER_B_NAME__", html.escape(summary["marker_names"][1])),
    ]:
        page = page.replace(marker, str(value))
    page = page.replace(
        "/*DATA*/", json.dumps(dataset, separators=(",", ":")).replace("<", "\\u003c")
    )
    (root / "index.html").write_text(page, encoding="utf-8")
    with zipfile.ZipFile(folder / "review_bundle.zip", "w", zipfile.ZIP_DEFLATED) as z:
        # Download includes cards and source dataset. The EP review page is authenticated,
        # so downloaded files are evidence/backup, not a pretend working offline app.
        for p in root.rglob("*"):
            if p.is_file() and p.name != "index.html":
                z.writestr(str(p.relative_to(root)), read_back_bytes(p))
        z.writestr(
            "READ_ME.txt",
            "EP核對圖卡與資料備份；互動核對請回EP的分析頁。QA不等於人工GT；漏圈點不是實例遮罩。",
        )
