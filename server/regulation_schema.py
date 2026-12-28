from analysis.regulation_core import MODES

PARAMS = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "matrix_type": {"enum": ["counts", "probabilities"]},
        "logo_scale": {"enum": ["information", "probability"]},
        "motif_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 100},
            "minItems": 1,
            "maxItems": 12,
            "uniqueItems": True,
        },
        "reverse_complement": {"type": "boolean"},
        "transform": {"enum": ["none", "log1p"]},
        "transpose": {"type": "boolean"},
        "top_n": {"type": "integer", "minimum": 2, "maximum": 80},
        "max_features": {"type": "integer", "minimum": 3, "maximum": 2000},
        "cut_height": {"type": "number", "exclusiveMinimum": 0, "maximum": 2},
        "min_targets": {"type": "integer", "minimum": 3, "maximum": 1000},
        "columns": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 2,
            "maxItems": 300,
            "uniqueItems": True,
        },
        "genes": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 30,
            "uniqueItems": True,
        },
        "timepoints": {
            "type": "object",
            "maxProperties": 300,
            "additionalProperties": {"type": "number"},
        },
        "gene_sets": {
            "type": "object",
            "maxProperties": 50,
            "additionalProperties": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": 5000,
                "uniqueItems": True,
            },
        },
        "x": {"type": "string"},
        "y": {"type": "string"},
        "tf": {"type": "string"},
        "pathway": {"type": "string"},
        "weight_column": {"type": "string"},
        "family_size": {"type": "integer", "minimum": 1, "maximum": 100000000},
        "exploratory_batch": {"type": "boolean"},
    },
}
RUN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["mode", "input_id"],
    "properties": {
        "mode": {"enum": list(MODES)},
        "input_id": {"type": "string", "pattern": "^[a-f0-9]{24}$"},
        "secondary_id": {"type": "string", "pattern": "^[a-f0-9]{24}$"},
        "params": PARAMS,
    },
}
