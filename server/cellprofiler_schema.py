"""Public CellProfiler Phase1 schema; channel provenance is server-derived."""

ID = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,100}$"}
CHANNEL = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,39}$"},
        "index": {"type": "integer", "minimum": 0, "maximum": 255},
        "marker": {"type": "string", "minLength": 1, "maxLength": 80},
    },
    "required": ["id", "index", "marker"],
}
METRICS = ["mean", "sum", "median", "q1", "q3", "std", "min", "max"]
RUN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "source_analysis_id": ID,
        "sample_id": ID,
        "mask_sample_id": ID,
        "ring_sample_id": ID,
        "include_ring": {"type": "boolean", "default": True},
        "series": {"type": "integer", "minimum": 0, "maximum": 127},
        "z": {"type": "integer", "minimum": 0, "maximum": 100000},
        "t": {"type": "integer", "minimum": 0, "maximum": 100000},
        "roi": {
            "type": ["array", "null"],
            "items": {"type": "integer", "minimum": 0},
            "minItems": 4,
            "maxItems": 4,
        },
        "channels": {"type": "array", "items": CHANNEL, "minItems": 1, "maxItems": 32},
        "intensity": {
            "type": "array",
            "items": {"enum": METRICS},
            "uniqueItems": True,
            "maxItems": 8,
        },
        "shape": {"type": "boolean", "default": True},
        "retry_of": ID,
    },
    "required": ["channels", "intensity", "shape"],
    "oneOf": [
        {
            "required": ["source_analysis_id"],
            "not": {
                "anyOf": [
                    {"required": [k]}
                    for k in [
                        "sample_id",
                        "mask_sample_id",
                        "ring_sample_id",
                        "series",
                        "z",
                        "t",
                        "roi",
                    ]
                ]
            },
        },
        {"required": ["sample_id", "mask_sample_id"], "not": {"required": ["source_analysis_id"]}},
    ],
}
GET_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"analysis_id": ID},
    "required": ["analysis_id"],
}

# A versioned subset of core CP modules; executable pipelines are never accepted.
import json as _json  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

PROCESSING_SCHEMA = _json.loads(
    (_Path(__file__).with_name("cellprofiler_processing_schema.json")).read_text()
)
RUN_SCHEMA["properties"]["processing"] = PROCESSING_SCHEMA


def validate_processing(processing, channels):
    """Validate DAG semantics beyond JSON schema, before queue allocation."""
    import math
    import jsonschema

    jsonschema.validate(processing, PROCESSING_SCHEMA)

    def finite(value):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("前處理設定需為有限數值，不能含NaN/Inf。")
        if isinstance(value, dict):
            for item in value.values():
                finite(item)
        if isinstance(value, list):
            for item in value:
                finite(item)

    finite(processing)
    raw_ids = {c["id"] for c in channels}
    available = {"raw:" + name for name in raw_ids}
    step_ids = set()
    for step in processing["steps"]:
        name = step["id"]
        if name in step_ids:
            raise ValueError("前處理step ID不可重複。")
        refs = (
            [item["image"] for item in step["inputs"]]
            if step["op"] == "image_math"
            else [step["input"]]
        )
        if step["op"] == "illumination_apply":
            refs.append(step["illumination"])
        if any(ref not in available for ref in refs):
            raise ValueError(
                "DAG來源不存在、forward reference或cycle；只能引用raw:<channel_id>或先前步驟。"
            )
        step_ids.add(name)
        available.add(name)
    measured = set()
    measured_steps = set()
    for item in processing["measure_outputs"]:
        if (
            item["step_id"] not in step_ids
            or item["step_id"] in measured_steps
            or item["channel_id"] in raw_ids | measured
        ):
            raise ValueError("processed量測channel ID需唯一且引用既有step。")
        measured.add(item["channel_id"])
        measured_steps.add(item["step_id"])
    return processing


OBJECT_SOURCE_SCHEMA = _json.loads(
    (_Path(__file__).with_name("cellprofiler_segmentation_schema.json")).read_text()
)
RUN_SCHEMA["properties"]["object_source"] = OBJECT_SOURCE_SCHEMA
_source_modes = RUN_SCHEMA.pop("oneOf")
_source_modes[1]["required"] = ["sample_id"]
RUN_SCHEMA["allOf"] = [
    {"oneOf": _source_modes},
    {
        "if": {
            "required": ["object_source"],
            "properties": {
                "object_source": {
                    "required": ["mode"],
                    "properties": {"mode": {"const": "segmentation"}},
                }
            },
        },
        "then": {
            "not": {"anyOf": [{"required": ["mask_sample_id"]}, {"required": ["ring_sample_id"]}]}
        },
        "else": {"anyOf": [{"required": ["source_analysis_id"]}, {"required": ["mask_sample_id"]}]},
    },
]


def validate_object_source(source, channels, processing=None):
    import jsonschema
    import math

    jsonschema.validate(source, OBJECT_SOURCE_SCHEMA)

    def finite(value):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("分割設定需為有限數值。")
        if isinstance(value, dict):
            for item in value.values():
                finite(item)
        if isinstance(value, list):
            for item in value:
                finite(item)

    finite(source)
    if source["mode"] in ("provided_masks", "none"):
        return source
    available_images = {"raw:" + c["id"] for c in channels} | {
        s["id"] for s in (processing or {}).get("steps", [])
    }
    sets = set()
    native_pairs = set()
    for step in source["steps"]:
        names = {step["id"]}
        if step["op"] == "area_filter":
            names.add(step["id"] + "_removed")
        if step["op"] == "area_filter" and len(step["id"]) > 56:
            raise ValueError("Area filter ID最多56字，以保留_removed獨立set名稱。")
        if names & sets:
            raise ValueError("Object set ID重複或覆蓋filter removed set。")
        if step["op"] in ("primary", "secondary") and step["image"] not in available_images:
            raise ValueError("分割影像來源不是已選raw通道或processing版本。")
        refs = (
            [step["parent"]]
            if step["op"] == "secondary"
            else [step["primary"], step["secondary"]]
            if step["op"] == "tertiary"
            else [step["input"]]
            if step["op"] == "area_filter"
            else []
        )
        if any(ref not in sets for ref in refs):
            raise ValueError("Object set來源不存在或有forward/cyclic reference。")
        settings = step["settings"]
        if step["op"] == "primary" and settings["diameter_min"] > settings["diameter_max"]:
            raise ValueError("Primary直徑最小值不可大於最大值。")
        if step["op"] == "area_filter" and settings["minimum"] > settings["maximum"]:
            raise ValueError("Area filter最小面積不可大於最大值。")
        native_pairs |= {(ref, name) for ref in refs for name in names}
        sets |= names
    for relation in source["relations"]:
        if (relation["parent"], relation["child"]) in native_pairs:
            raise ValueError("此父子pair已有native關係，不能用Relate覆寫。")
        if (
            relation["parent"] not in sets
            or relation["child"] not in sets
            or relation["parent"] == relation["child"]
        ):
            raise ValueError("Relate需引用兩個不同的實際object sets。")
    relations = [(r["parent"], r["child"]) for r in source["relations"]]
    if len(set(relations)) != len(relations) or not set(source["measure_sets"]) <= sets:
        raise ValueError("Relate重複或量測set不存在。")
    return source


ADVANCED_SCHEMA = _json.loads(
    (_Path(__file__).with_name("cellprofiler_advanced_schema.json")).read_text()
)
RUN_SCHEMA["properties"]["advanced"] = ADVANCED_SCHEMA
# Objectless image-only advanced requests have no fabricated nucleus mask.
RUN_SCHEMA["allOf"][1]["if"]["properties"]["object_source"]["properties"]["mode"] = {
    "enum": ["segmentation", "none"]
}


def validate_advanced(requests, channels, object_source, processing=None, has_ring=False):
    import jsonschema

    jsonschema.validate(requests, ADVANCED_SCHEMA)
    if not object_source:
        raise ValueError("Advanced需明列object_source模式。")
    images = {"raw:" + ch["id"] for ch in channels} | {
        "step:" + row["id"] for row in (processing or {}).get("steps", [])
    }
    if object_source["mode"] == "provided_masks":
        objects = {"nucleus"} | ({"ring"} if has_ring else set())
    elif object_source["mode"] == "none":
        objects = set()
    else:
        objects = {row["id"] for row in object_source["steps"]} | {
            row["id"] + "_removed" for row in object_source["steps"] if row["op"] == "area_filter"
        }
    for row in requests:
        if not set(row.get("images", [])) <= images or not set(row.get("objects", [])) <= objects:
            raise ValueError("Advanced影像需canonical raw:/step:，objects需實際set alias。")
        if row["kind"] == "neighbors" and row["neighbors"] not in objects:
            raise ValueError("Neighbor set不存在。")
        if object_source["mode"] == "none" and (
            row.get("objects") or row["kind"] in ("radial", "neighbors")
        ):
            raise ValueError("none模式不接受object-level量測。")
    return requests
