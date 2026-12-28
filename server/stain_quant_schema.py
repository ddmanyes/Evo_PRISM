"""Shared fluorescence trial tool schemas; no scientific imports at discovery."""

RUN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sample_id": {"type": "string", "description": "從/stain-quant上傳取得的影像樣本ID。"},
        "dna_channel": {"type": "integer", "minimum": 0, "default": 0},
        "marker_A_channel": {"type": "integer", "minimum": 0, "default": 1},
        "marker_B_channel": {"type": "integer", "minimum": 0, "default": 2},
        "marker_A_name": {"type": "string", "minLength": 1, "maxLength": 40, "default": "CD11B"},
        "marker_B_name": {"type": "string", "minLength": 1, "maxLength": 40, "default": "CD16"},
        "series": {"type": "integer", "minimum": 0, "default": 0},
        "z": {"type": "integer", "minimum": 0, "default": 0},
        "t": {"type": "integer", "minimum": 0, "default": 0},
        "roi": {
            "type": ["array", "null"],
            "items": {"type": "integer"},
            "minItems": 4,
            "maxItems": 4,
            "description": "[x,y,width,height]，省略時分析整個有限大小視野。",
        },
        "method": {
            "type": "string",
            "enum": ["cellpose", "classical", "provided_mask"],
            "default": "cellpose",
            "description": "不會靜默fallback；provided_mask是既有mask replay，不是人工GT。",
        },
        "mask_sample_id": {"type": ["string", "null"]},
        "flat_sample_id": {"type": ["string", "null"]},
        "dark_sample_id": {"type": ["string", "null"]},
        "ring_px": {"type": "integer", "minimum": 1, "maximum": 12, "default": 4},
        "threshold_A": {"type": ["number", "null"], "minimum": 0},
        "threshold_B": {"type": ["number", "null"], "minimum": 0},
        "background_mode": {"type": "string", "enum": ["none", "local"], "default": "none"},
    },
    "required": ["sample_id"],
}
GET_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"analysis_id": {"type": "string"}},
    "required": ["analysis_id"],
}
REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "analysis_id": {"type": "string"},
        "review": {
            "type": "object",
            "description": "此分析圖卡的完整JSON備份；human_self_review與qa_test分開保存。",
        },
    },
    "required": ["analysis_id", "review"],
}
