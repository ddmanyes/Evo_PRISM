"""Tool catalog schema; executable validation remains in pure workflow module."""

COMPILE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "workflow_id": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,63}$"},
        "version": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "bundle": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "schema",
                "recipe",
                "cppipe",
                "recipe_sha256",
                "cppipe_sha256",
                "binding_policy",
            ],
            "properties": {
                "schema": {"const": "ep-cp-portable/v1"},
                "recipe": {"type": "object"},
                "cppipe": {"type": "string", "maxLength": 262144},
                "recipe_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "cppipe_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "binding_policy": {"const": "external-caller-only"},
            },
        },
    },
    "required": ["workflow_id"],
    "oneOf": [
        {"required": ["version"], "not": {"required": ["bundle"]}},
        {"required": ["bundle"], "not": {"required": ["version"]}},
    ],
}

WORKFLOW_RUN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["workflow_id", "version", "bindings"],
    "properties": {
        "workflow_id": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,63}$"},
        "version": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "bindings": {"type": "object"},
    },
}
