"""One owner-scoped CPU queue job, explicit ordered single-image requests."""

from server.cellprofiler_schema import RUN_SCHEMA, ID

BATCH_RUN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 120},
        "retry_of": ID,
        "items": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"item_id": ID, "request": RUN_SCHEMA},
                "required": ["item_id", "request"],
            },
        },
    },
    "required": ["items"],
}
BATCH_GET_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"analysis_id": ID},
    "required": ["analysis_id"],
}
