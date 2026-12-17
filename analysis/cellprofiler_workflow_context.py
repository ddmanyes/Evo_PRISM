from contextvars import ContextVar

workflow_source = ContextVar("cellprofiler_workflow_source", default=None)
