"""XuanJi Generation Lab: local developer workbench for generated pages.

This is a development/debugging tool, not a production control plane. It
publishes through the production artifact contract, serves pages at the
production artifact paths, and renders them in a sandboxed iframe.
"""

from .lint import lint_system_prompt
from .runs import RunStore
from .server import (
    DEFAULT_ARTIFACT_DIR,
    PromptLabServer,
    create_lab_app,
    main,
)

__all__ = [
    "DEFAULT_ARTIFACT_DIR",
    "PromptLabServer",
    "RunStore",
    "create_lab_app",
    "lint_system_prompt",
    "main",
]
