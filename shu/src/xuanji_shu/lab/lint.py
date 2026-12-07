"""Lightweight system-prompt checks for the generation lab.

These are advisory: the runtime's schema/whitelist validation remains the
security boundary. The lint only catches the mistakes that make a prompt
silently produce worse pages during tuning.
"""

from __future__ import annotations

from typing import Any

_REQUIRED_TOKENS = (
    ("surface", "A2UI v1.0 surface 内联载荷输出约定"),
    ("type", "A2UI 组件类型字段名必须是 type(不是 component/name/kind)"),
    ("dataModel", "A2UI dataModel 数据绑定"),
    ("page_draft", "富页面输出路径 page_draft"),
    ("page_engine", "锁定引擎页面的 page_engine 规则"),
    ("page_template", "受信场景模板的 page_template 规则"),
    ("scene_spec", "数据型场景输出 scene_spec"),
)


def lint_system_prompt(text: str) -> list[dict[str, Any]]:
    """Return advisory issues; an empty list means no obvious problems."""
    issues: list[dict[str, Any]] = []
    if not text.strip():
        return [{"level": "error", "message": "系统提示词为空"}]

    if "{components}" not in text:
        issues.append({
            "level": "warning",
            "message": "缺少 {components} 占位符：UI 组件白名单不会注入提示词",
        })
    for token, message in _REQUIRED_TOKENS:
        if token not in text:
            issues.append({
                "level": "warning",
                "message": f"未提及 {token}：{message}",
            })

    estimated_tokens = max(1, len(text) // 4)
    if estimated_tokens > 8000:
        issues.append({
            "level": "info",
            "message": f"提示词约 {estimated_tokens} tokens，每次请求都会占用输入预算",
        })
    if "str.format" in text:
        issues.append({
            "level": "info",
            "message": "渲染使用字面占位符替换，不需要 str.format",
        })
    return issues
