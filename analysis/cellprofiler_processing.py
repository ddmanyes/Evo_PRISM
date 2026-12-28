"""Display-only rendering of verified CP float intermediate versions."""

from pathlib import Path
import math
import hashlib
import numpy as np
from PIL import Image
from analysis import cellprofiler_bridge as bridge


def write_processing_previews(folder, receipt):
    import tifffile

    folder = Path(folder)
    directory = folder / "previews"
    directory.mkdir(exist_ok=False)
    previews = []
    for index, version in enumerate(receipt["image_versions"]):
        source = bridge.safe(folder / version["file"]["path"], folder)
        if bridge.sha(source) != version["file"]["sha256"]:
            raise ValueError("中間影像hash在預覽前改變。")
        with bridge.open_read(source) as raw, tifffile.TiffFile(raw) as tf:
            if (
                len(tf.series) != 1
                or len(tf.series[0].shape) != 2
                or math.prod(tf.series[0].shape) > 4_000_000
                or list(tf.series[0].shape) != version["shape_yx"]
            ):
                raise ValueError("中間影像shape超出已驗證範圍。")
            image = tf.series[0].asarray()
        if image.dtype.kind != "f" or not np.isfinite(image).all():
            raise ValueError("成功中間影像必須為有限float資料。")
        if (
            str(image.dtype) != version["dtype"]
            or hashlib.sha256(np.ascontiguousarray(image).tobytes()).hexdigest()
            != version["array_sha256"]
        ):
            raise ValueError("中間影像float array identity不一致。")
        for key in ("mask", "crop_mask"):
            if key not in version:
                continue
            entry = version[key]
            mask_path = bridge.safe(folder / entry["path"], folder)
            if (
                bridge.sha(mask_path) != entry["sha256"]
                or bridge.file_stat(mask_path).st_size > 4_100_000
            ):
                raise ValueError("中間影像有效域mask hash或長度不一致。")
            mask = bridge.retry_file(lambda: np.load(mask_path, mmap_mode="r", allow_pickle=False))
            if mask.dtype.kind != "b" or mask.shape != image.shape or not bool(np.all(mask)):
                raise ValueError("中間影像有效域mask不可減少分母。")
        stats = version["statistics"]
        if (
            image.size != stats["total"]
            or int((image < 0).sum()) != stats["negative"]
            or int((image > 1).sum()) != stats["above_one"]
        ):
            raise ValueError("中間影像statistics與實際float像素不一致。")
        finite = image.astype(np.float64)
        lo, hi = [float(v) for v in np.percentile(finite, [1, 99])]
        negative = bool(np.any(finite < 0))
        if negative:
            ceiling = max(abs(lo), abs(hi), float(np.max(np.abs(finite))) * 0.001, 1e-12)
            scaled = np.clip(finite / ceiling, -1, 1)
            rgb = np.zeros((*image.shape, 3), np.uint8)
            rgb[..., 0] = np.uint8(np.maximum(-scaled, 0) * 255)
            rgb[..., 1] = np.uint8(np.maximum(scaled, 0) * 220)
            rgb[..., 2] = np.uint8(np.maximum(scaled, 0) * 255)
            display = {
                "kind": "signed-red-negative-cyan-positive",
                "low": -ceiling,
                "high": ceiling,
                "zero": "black",
            }
        else:
            width = hi - lo
            gray = np.uint8(
                np.clip((finite - lo) / (width if width > 0 else max(abs(hi), 1e-12)), 0, 1) * 255
            )
            if width == 0 and hi > 0:
                gray[:] = 128
            rgb = np.repeat(gray[..., None], 3, axis=-1)
            display = {
                "kind": "grayscale-percentile-1-99",
                "low": lo,
                "high": hi,
                "constant_positive": width == 0 and hi > 0,
            }
        preview = Image.fromarray(rgb)
        preview.thumbnail((640, 640))
        name = "previews/version_%03d.png" % index
        with bridge.retry_file(lambda: (folder / name).open("xb")) as stream:
            preview.save(stream, format="PNG")
        previews.append(
            {
                "image_version_id": version["image_version_id"],
                "track": version["track"],
                "channel_id": version["channel_id"],
                "path": name,
                "sha256": bridge.sha(folder / name),
                "source_file": version["file"],
                "intensity_unit": version["intensity_unit"],
                "statistics": stats,
                "display": display,
                "display_only": True,
                "values": "stored CP float pixels; declared measurement scale in intensity_unit; PNG is not measurement input",
            }
        )
    bridge.atomic_json(
        folder / "preview_manifest.json",
        {
            "schema": "ep-cp-display-preview/v1",
            "recipe_sha256": receipt["recipe_sha256"],
            "previews": previews,
        },
    )
    return previews
