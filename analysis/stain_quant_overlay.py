"""Exact measured masks rendered as offline interactive HTML and static PNG.
No segmentation, intensity measurement, classification or threshold changes.
"""

from pathlib import Path
import base64
import hashlib
import io
import json
import sys

import numpy as np
from PIL import Image
from skimage.segmentation import expand_labels
from analysis.path_utils import read_back_bytes

OVERLAY_FILES = ("mask_overlay_v1.html", "mask_overlay.png", "mask_overlay_manifest_v1.json")
SCHEMA = "ep-stainquant-mask-overlay/v1"
RING_COLOR = (255, 184, 77)
NUCLEUS_COLOR = (51, 232, 237)
DEFAULT_OPACITY = 0.35


def _mask_hash(mask):
    return hashlib.sha256(np.ascontiguousarray(mask, dtype=np.int32).tobytes()).hexdigest()


def _sha(path):
    return hashlib.sha256(read_back_bytes(path)).hexdigest()


def _encode_mask(mask):
    flat = np.asarray(mask, dtype="<u4").ravel()
    raw = flat.tobytes()
    starts = np.r_[0, np.flatnonzero(flat[1:] != flat[:-1]) + 1]
    lengths = np.diff(np.r_[starts, len(flat)])
    keep = flat[starts] > 0
    runs = (
        np.column_stack([starts[keep], lengths[keep], flat[starts[keep]]]).astype("<u4").tobytes()
    )
    encoding, content = ("rle-u32le", runs) if len(runs) < len(raw) else ("raw-u32le", raw)
    return {
        "encoding": encoding,
        "data": base64.b64encode(content).decode("ascii"),
        "pixels": len(flat),
    }


def _outline(mask):
    boundary = np.zeros(mask.shape, dtype=bool)
    boundary[0] = mask[0] > 0
    boundary[-1] = mask[-1] > 0
    boundary[:, 0] = mask[:, 0] > 0
    boundary[:, -1] = mask[:, -1] > 0
    boundary[1:] |= (mask[1:] > 0) & (mask[1:] != mask[:-1])
    boundary[:-1] |= (mask[:-1] > 0) & (mask[:-1] != mask[1:])
    boundary[:, 1:] |= (mask[:, 1:] > 0) & (mask[:, 1:] != mask[:, :-1])
    boundary[:, :-1] |= (mask[:, :-1] > 0) & (mask[:, :-1] != mask[:, 1:])
    return boundary


def _png_uri(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return "data:image/png;base64," + base64.b64encode(stream.getvalue()).decode("ascii")


def build_mask_overlay(folder, raw, labels, cells, summary):
    folder = Path(folder)
    if any((folder / name).exists() for name in OVERLAY_FILES):
        raise ValueError("Overlay artifacts already exist; use a new analysis run.")
    if sys.byteorder != "little":
        raise ValueError(
            "Overlay mask byte-order contract requires the pinned little-endian runtime."
        )
    if labels.ndim != 2 or labels.dtype.kind not in "iu" or np.any(labels < 0):
        raise ValueError("Overlay requires a nonnegative 2D integer canonical mask.")
    labels = np.asarray(labels, dtype=np.int32)
    measured = json.loads(read_back_bytes(folder / "measurement_manifest_v1.json"))
    receipt = measured["mask_receipt"]
    if (
        measured["analysis_id"] != summary["analysis_id"]
        or list(labels.shape) != receipt["shape_yx"]
    ):
        raise ValueError("Overlay measurement identity or shape mismatch.")
    radius = measured["source_selection"]["ring_px"]
    if radius != summary["measurement_source_selection"]["ring_px"]:
        raise ValueError("Overlay ring rule differs from the measurement rule.")
    expanded = expand_labels(labels, distance=radius)
    ring = np.where(labels == 0, expanded, 0).astype(np.int32)
    observed = {"nucleus_sha256": _mask_hash(labels), "ring_sha256": _mask_hash(ring)}
    if any(observed[k] != receipt[k] for k in observed):
        raise ValueError("Overlay full-pixel mask hash differs from the measured mask; stopped.")
    if set(int(v) for v in np.unique(labels) if v) != set(int(v) for v in cells.label):
        raise ValueError("Overlay object IDs differ from the measured object table.")
    if raw.shape[1:] != labels.shape or raw.shape[0] != 3:
        raise ValueError("Overlay selected raw channels do not match the measured domain.")
    # Display contrast only, same percentile convention as the existing raw review.
    low_high = [np.percentile(channel, [1, 99.5]) for channel in raw]
    displays = [
        np.clip((channel.astype(float) - lo) / max(hi - lo, 1e-9), 0, 1)
        for channel, (lo, hi) in zip(raw, low_high)
    ]
    rgb = np.uint8(np.stack([displays[2], displays[1], displays[0]], axis=-1) * 255)
    dna = np.uint8(np.repeat(displays[0][..., None], 3, axis=-1) * 255)
    base_image = Image.fromarray(rgb, "RGB")
    ring_layer = np.zeros((*labels.shape, 4), dtype=np.uint8)
    ring_layer[ring > 0] = (*RING_COLOR, round(DEFAULT_OPACITY * 255))
    nuclear_layer = np.zeros_like(ring_layer)
    nuclear_layer[_outline(labels)] = (*NUCLEUS_COLOR, 255)
    rendered = Image.alpha_composite(
        base_image.convert("RGBA"), Image.fromarray(ring_layer, "RGBA")
    )
    rendered = Image.alpha_composite(rendered, Image.fromarray(nuclear_layer, "RGBA")).convert(
        "RGB"
    )
    rendered.save(folder / "mask_overlay.png")
    candidates = [
        {
            "label": int(row.label),
            "original_label": int(row.original_label),
            "x": float(row.cx),
            "y": float(row.cy),
        }
        for row in cells.itertuples()
    ]
    metadata = {
        "schema": SCHEMA,
        "analysis_id": summary["analysis_id"],
        "image_sha256": summary["provenance"]["image_sha256"],
        "shape_yx": list(labels.shape),
        "n_candidates": len(candidates),
        "ring_px": radius,
        "mask_hash_encoding": receipt["hash_encoding"],
        "mask_hashes": observed,
        "verified_against": "measurement_manifest_v1.json.mask_receipt",
        "full_pixel_hash_match": True,
        "nucleus_pixels": int(np.count_nonzero(labels)),
        "ring_pixels": int(np.count_nonzero(ring)),
        "display": {
            "base": "selected raw channels, display percentile 1–99.5 only; quantities unchanged",
            "marker_names": summary["marker_names"],
            "composite_colors": {"DNA": "blue", "A": "green", "B": "red"},
            "nucleus": "cyan 4-neighbor inner pixel boundary including ROI edge",
            "ring": "all measured ring pixels; amber",
            "ring_opacity_default": DEFAULT_OPACITY,
            "ids_default": False,
            "id_definition": "canonical label; original label shown on pointer readout",
        },
        "producer": {"overlay_source_sha256": _sha(__file__)},
        "limits": [
            "perinuclear ring is a measurement proxy, not observed membrane",
            "display only; no new segmentation or positive calls",
        ],
    }
    payload = {
        "metadata": metadata,
        "width": labels.shape[1],
        "height": labels.shape[0],
        "nuclei": _encode_mask(labels),
        "rings": _encode_mask(ring),
        "composite": _png_uri(base_image),
        "dna": _png_uri(Image.fromarray(dna, "RGB")),
        "candidates": candidates,
    }
    page = _HTML.replace(
        "__PAYLOAD__",
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace(
            "<", "\\u003c"
        ),
    )
    with (folder / "mask_overlay_v1.html").open("x", encoding="utf-8") as f:
        f.write(page)
    metadata["files"] = {
        name: _sha(folder / name) for name in ["mask_overlay.png", "mask_overlay_v1.html"]
    }
    with (folder / "mask_overlay_manifest_v1.json").open("x", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    return metadata


_HTML = r"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>EP 核與核外環</title>
<style>*{box-sizing:border-box}body{margin:0;padding:18px;background:#f3f7f8;color:#20394b;font:15px/1.6 system-ui,sans-serif}main{max-width:1100px;margin:auto}h1{font-size:23px;margin:0 0 8px}.controls{display:flex;gap:12px 20px;align-items:center;flex-wrap:wrap;background:white;padding:14px;border:1px solid #cbdcdf;border-radius:10px;margin:12px 0}label{display:inline-flex;align-items:center;gap:7px}select,input{font:inherit}input[type=range]{max-width:140px;accent-color:#ba7716}.cyan{color:#087f89}.amber{color:#936015}canvas{display:block;width:100%;height:auto;background:#111;image-rendering:auto;border:1px solid #667b83}.muted{color:#526b7b;font-size:13px}.status{min-height:24px}details{margin:12px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}.legend{display:flex;gap:18px;flex-wrap:wrap}.swatch{display:inline-block;width:14px;height:10px;margin-right:5px}output{min-width:36px}button{font:inherit;padding:5px 10px;background:white;border:1px solid #aac3ca;border-radius:6px;cursor:pointer}</style>
<main><h1>原圖・核輪廓・核外環</h1><div id="summary" class="muted"></div>
<div class="controls"><label>底圖 <select id="base"><option value="composite">原圖複色</option><option value="dna">DNA 原圖</option></select></label>
<label class="cyan"><input id="nuclei" type="checkbox" checked>核輪廓</label><label class="amber"><input id="rings" type="checkbox" checked>核外環</label><label><input id="ids" type="checkbox">候選 ID</label>
<label>環透明度 <input id="opacity" type="range" min="0" max="100" step="1" value="35"><output id="opacityValue">35%</output></label><button id="reset" type="button">重設</button></div>
<div class="legend muted"><span><i class="swatch" style="background:rgb(51,232,237)"></i>核內側輪廓</span><span><i class="swatch" style="background:rgb(255,184,77)"></i>實際量測核外環全部像素</span><span>ID＝量測 canonical label</span></div>
<canvas id="viewer" aria-label="原圖與核、核外環遮罩；可用上方開關調整"></canvas><p id="readout" class="status muted">移動指標可查核候選 ID 與原始 label。</p>
<p class="muted">遮罩已與此分析的量測像素完整核對。底圖只調整顯示對比；核外環是量測代理，不代表觀察到細胞膜。此圖不改變分割、量測或陽性判讀。</p>
<details><summary>來源與顯示定義</summary><pre id="provenance"></pre></details></main>
<script id="overlay-data" type="application/json">__PAYLOAD__</script>
<script>'use strict';const data=JSON.parse(document.getElementById('overlay-data').textContent),$=id=>document.getElementById(id);const width=data.width,height=data.height,canvas=$('viewer'),ctx=canvas.getContext('2d');canvas.width=width;canvas.height=height;
function decodeMask(encoded){const binary=atob(encoded.data),bytes=new Uint8Array(binary.length);for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);const view=new DataView(bytes.buffer),mask=new Uint32Array(encoded.pixels);if(encoded.encoding==='raw-u32le'){if(bytes.length!==mask.length*4)throw Error('Mask length mismatch');for(let i=0;i<mask.length;i++)mask[i]=view.getUint32(i*4,true);}else if(encoded.encoding==='rle-u32le'){if(bytes.length%12)throw Error('Mask RLE mismatch');for(let o=0;o<bytes.length;o+=12){const start=view.getUint32(o,true),length=view.getUint32(o+4,true),label=view.getUint32(o+8,true);if(start+length>mask.length)throw Error('Mask extent mismatch');mask.fill(label,start,start+length);}}else throw Error('Unknown mask encoding');return mask;}
const nuclei=decodeMask(data.nuclei),rings=decodeMask(data.rings),lookup=new Map(data.candidates.map(c=>[c.label,c]));const ringCanvas=document.createElement('canvas'),nuclearCanvas=document.createElement('canvas');for(const c of [ringCanvas,nuclearCanvas]){c.width=width;c.height=height;}const ringPixels=ringCanvas.getContext('2d').createImageData(width,height),nuclearPixels=nuclearCanvas.getContext('2d').createImageData(width,height);
for(let y=0;y<height;y++)for(let x=0;x<width;x++){const i=y*width+x,o=i*4,label=nuclei[i];if(rings[i])ringPixels.data.set([255,184,77,255],o);if(label&&(x===0||y===0||x===width-1||y===height-1||nuclei[i-1]!==label||nuclei[i+1]!==label||nuclei[i-width]!==label||nuclei[i+width]!==label))nuclearPixels.data.set([51,232,237,255],o);}ringCanvas.getContext('2d').putImageData(ringPixels,0,0);nuclearCanvas.getContext('2d').putImageData(nuclearPixels,0,0);
const images={composite:new Image(),dna:new Image()};let ready=0;for(const key of Object.keys(images)){images[key].onload=()=>{ready++;draw();};images[key].src=data[key];}
function draw(){if(ready!==2)return;ctx.globalAlpha=1;ctx.drawImage(images[$('base').value],0,0);if($('rings').checked){ctx.globalAlpha=Number($('opacity').value)/100;ctx.drawImage(ringCanvas,0,0);}ctx.globalAlpha=1;if($('nuclei').checked)ctx.drawImage(nuclearCanvas,0,0);if($('ids').checked){ctx.font=Math.max(9,Math.round(width/70))+'px system-ui';ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineWidth=3;ctx.strokeStyle='#000';ctx.fillStyle='#fff';for(const c of data.candidates){ctx.strokeText(String(c.label),c.x,c.y);ctx.fillText(String(c.label),c.x,c.y);}}$('opacityValue').textContent=$('opacity').value+'%';}
for(const id of ['base','nuclei','rings','ids','opacity'])$(id).addEventListener('input',draw);$('reset').addEventListener('click',()=>{$('base').value='composite';$('nuclei').checked=true;$('rings').checked=true;$('ids').checked=false;$('opacity').value='35';draw();});canvas.addEventListener('pointermove',event=>{const r=canvas.getBoundingClientRect(),x=Math.floor((event.clientX-r.left)*width/r.width),y=Math.floor((event.clientY-r.top)*height/r.height);if(x<0||y<0||x>=width||y>=height)return;const i=y*width+x,label=nuclei[i]||rings[i],c=lookup.get(label);$('readout').textContent='x='+x+'，y='+y+(label?'｜'+(nuclei[i]?'核':'核外環')+' ID '+label+'｜原始 label '+c.original_label:'｜背景');});
$('summary').textContent=data.metadata.n_candidates+' 個候選｜環寬 '+data.metadata.ring_px+' px｜複色：DNA 藍，'+data.metadata.display.marker_names[0]+' 綠，'+data.metadata.display.marker_names[1]+' 紅';$('provenance').textContent=JSON.stringify(data.metadata,null,2);
</script></html>"""
