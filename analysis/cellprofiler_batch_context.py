"""Trusted in-process parent context; never accepted from public request fields."""

from contextvars import ContextVar

batch_parent = ContextVar("cellprofiler_batch_parent", default=None)
# Child metadata is reported before CP execution, preserving interrupted attempts.
batch_child = ContextVar("cellprofiler_batch_child", default=None)
batch_notify = ContextVar("cellprofiler_batch_notify", default=None)
