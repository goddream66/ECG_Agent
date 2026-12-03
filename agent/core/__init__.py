"""Shared Agent execution contracts and entry points."""
from .contracts import Task, ToolResult
from .orchestrator import run_task
from .planner import TASK_PROFILES

__all__ = ["Task", "ToolResult", "run_task", "TASK_PROFILES"]
