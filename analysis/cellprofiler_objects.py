"""Display and pixel inspection for independent verified CP object sets."""

from pathlib import Path
import hashlib
import math
import numpy as np
from PIL import Image
from analysis import cellprofiler_bridge as bridge


def load_labels(folder, receipt, shape=None):
    path = bridge.safe(Path(folder) / receipt["path"], folder)
    if bridge.sha(path) != receipt["sha256"] or bridge.file_stat(path).st_size > 32_100_000:
        raise ValueError("Object mask hash或長度不一致。")
    labels = bridge.retry_file(lambda: np.load(path, mmap_mode="r", allow_pickle=False))
    if (
        labels.ndim != 2
        or labels.dtype.kind not in "iu"
        or labels.size > 4_000_000
        or min(labels.shape) < 1
        or np.any(labels < 0)
        or (shape is not None and tuple(shape) != labels.shape)
    ):
        raise ValueError("Object mask需為同域2D非負整數label。")
    return labels


def mask_array_sha(labels):
    return hashlib.sha256(np.ascontiguousarray(labels).tobytes()).hexdigest()


def write_object_previews(folder, image, sets):
    """Each set retains a distinct label space; colors never assert shared IDs."""
    folder = Path(folder)
    directory = folder / "object_previews"
    directory.mkdir(exist_ok=False)
    gray = image.astype(float)
    lo, hi = [float(v) for v in np.percentile(gray, [1, 99.5])]
    display = np.uint8(np.clip((gray - lo) / max(hi - lo, abs(hi) * 0.001, 1e-12), 0, 1) * 255)
    with bridge.retry_file(lambda: (directory / "base.png").open("xb")) as stream:
        Image.fromarray(display).save(stream, format="PNG")
    previews = []
    for index, item in enumerate(sets):
        labels = load_labels(folder, item["mask"], image.shape)
        active = labels > 0
        if "label_ids" in item and (
            set(int(v) for v in np.unique(labels[active])) != set(item["label_ids"])
            or item["object_count"] != len(item["label_ids"])
        ):
            raise ValueError("Object mask labels與set receipt不一致。")
        if "n_pixels" in item and int(active.sum()) != item["n_pixels"]:
            raise ValueError("Object mask像素分母不一致。")
        if "label_tiff" in item:
            import tifffile

            tiff_path = bridge.safe(folder / item["label_tiff"]["path"], folder)
            if bridge.sha(tiff_path) != item["label_tiff"]["sha256"]:
                raise ValueError("Object TIFF mask hash不一致。")
            with bridge.open_read(tiff_path) as raw, tifffile.TiffFile(raw) as tf:
                if (
                    len(tf.series) != 1
                    or tuple(tf.series[0].shape) != labels.shape
                    or tf.series[0].dtype != np.dtype("int32")
                    or not np.array_equal(tf.series[0].asarray(), labels)
                ):
                    raise ValueError("Object TIFF/NPY mask像素身份不一致。")
        if "array_sha256" in item and mask_array_sha(labels) != item["array_sha256"]:
            raise ValueError("Object mask array hash不一致。")
        overlay = np.zeros((*labels.shape, 4), np.uint8)
        # A distinct, stable palette per set, independent of numerical label equality.
        color = [[51, 232, 237], [255, 184, 77], [182, 126, 255], [112, 222, 132], [255, 125, 180]][
            index % 5
        ]
        overlay[active, :3] = color
        overlay[active, 3] = 150
        name = "object_previews/set_%03d.png" % index
        with bridge.retry_file(lambda: (folder / name).open("xb")) as stream:
            Image.fromarray(overlay).save(stream, format="PNG")
        source_preview = None
        if item.get("source_image"):
            source_preview = write_threshold_source(folder, index, item["source_image"])
        previews.append(
            {
                "source_image_preview": source_preview,
                "object_set_id": item["object_set_id"],
                "path": name,
                "sha256": bridge.sha(folder / name),
                "mask": item["mask"],
                "color_rgb": color,
                "shape_yx": list(labels.shape),
                "positive_pixels": int(active.sum()),
                "object_count": len(np.unique(labels[active])),
                "identity_rule": "IDs are local to this object set; equal IDs across sets do not establish a relationship",
                "display_only": True,
            }
        )
    bridge.atomic_json(
        directory / "manifest.json",
        {
            "schema": "ep-cp-object-display/v1",
            "base": "object_previews/base.png",
            "layers": previews,
        },
    )
    return previews


def inspect_pixel(folder, sets, x, y):
    if type(x) is not int or type(y) is not int or min(x, y) < 0:
        raise ValueError("像素座標需為非負整數。")
    result = []
    for item in sets:
        labels = load_labels(folder, item["mask"])
        if y >= labels.shape[0] or x >= labels.shape[1]:
            raise ValueError("像素座標超出ROI。")
        value = int(labels[y, x])
        result.append(
            {
                "object_set_id": item["object_set_id"],
                "label": value,
                "assignment": "background"
                if value == 0
                else "object-local-label; resolve mapping within this set",
            }
        )
    return {"x": x, "y": y, "objects": result}


def write_threshold_source(folder, index, receipt):
    import tifffile

    source = bridge.safe(folder / receipt["path"], folder)
    if bridge.sha(source) != receipt["sha256"]:
        raise ValueError("Threshold source image hash不一致。")
    with bridge.open_read(source) as stream, tifffile.TiffFile(stream) as tf:
        if (
            len(tf.series) != 1
            or list(tf.series[0].shape) != receipt["shape_yx"]
            or math.prod(tf.series[0].shape) > 4_000_000
        ):
            raise ValueError("Threshold source image domain不一致。")
        pixels = tf.series[0].asarray()
    if (
        pixels.dtype.kind != "f"
        or str(pixels.dtype) != receipt["dtype"]
        or not np.isfinite(pixels).all()
        or np.any(pixels < 0)
        or np.any(pixels > 1)
        or hashlib.sha256(np.ascontiguousarray(pixels).tobytes()).hexdigest()
        != receipt["array_sha256"]
    ):
        raise ValueError("Threshold source CP float identity／0–1範圍不一致。")
    image = Image.fromarray(np.uint8(pixels * 255))
    image.thumbnail((640, 640))
    name = "object_previews/source_%03d.png" % index
    with bridge.retry_file(lambda: (folder / name).open("xb")) as stream:
        image.save(stream, format="PNG")
    return {
        "path": name,
        "sha256": bridge.sha(folder / name),
        "source": receipt,
        "display_only": True,
        "display_range": [0, 1],
        "unit": "CP_input_units",
        "minimum": float(pixels.min()),
        "maximum": float(pixels.max()),
    }
