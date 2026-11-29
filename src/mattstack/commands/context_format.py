"""Context renderers: markdown and JSON, plus token budgeting."""

from __future__ import annotations

import json
from typing import Any

FORMATS = ("markdown", "json")


def estimate_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars per token."""
    return max(1, len(text) // 4)


def format_context_markdown(ctx: dict[str, Any]) -> str:
    lines = [f"# Project: {ctx.get('project_name', 'unknown')}", ""]
    comps = ctx.get("components", {})
    active = [k for k, v in comps.items() if v]
    if active:
        lines += [f"**Components:** {', '.join(active)}", ""]
    if "backend" in ctx:
        lines.append("## Backend")
        for k, v in ctx["backend"].items():
            lines.append(f"- **{k}:** {'unknown' if v is None else v}")
        lines.append("")
    if "frontend" in ctx:
        lines.append("## Frontend")
        for k, v in ctx["frontend"].items():
            if k == "scripts":
                lines.append(f"- **scripts:** {', '.join(v)}")
            else:
                lines.append(f"- **{k}:** {'unknown' if v is None else v}")
        lines.append("")
    if "env_vars" in ctx:
        lines += ["## Environment Variables", f"`{', '.join(ctx['env_vars'])}`", ""]
    if "just_recipes" in ctx:
        lines += ["## Just Recipes", f"`{', '.join(ctx['just_recipes'])}`", ""]
    if "tools" in ctx:
        lines.append("## Dev Tools")
        for tool, ver in ctx["tools"].items():
            lines.append(f"- **{tool}:** {ver}")
        lines.append("")
    if "models" in ctx and ctx["models"]:
        lines.append("## Models")
        for m in ctx["models"]:
            field_names = ", ".join(f["name"] for f in m.get("fields", []))
            inherits = m["inherits"]
            flds = field_names or "none"
            lines.append(f"- **{m['name']}** ({m['app']}) inherits `{inherits}` — fields: {flds}")
        lines.append("")
    if "routes" in ctx and ctx["routes"]:
        lines.append("## API Routes")
        for c in ctx["routes"]:
            lines.append(f"### {c['controller']} — `{c['prefix']}`")
            for ep in c.get("endpoints", []):
                auth_mark = " 🔒" if ep["auth"] else ""
                resp = f" → {ep['response']}" if ep["response"] else ""
                lines.append(f"  - `{ep['method']} {c['prefix']}{ep['path']}`{resp}{auth_mark}")
        lines.append("")
    if "interfaces" in ctx and ctx["interfaces"]:
        lines.append("## TypeScript Interfaces")
        for iface in ctx["interfaces"]:
            field_names = ", ".join(f["name"] for f in iface.get("fields", []))
            lines.append(f"- **{iface['name']}** — {field_names or 'no fields'}")
        lines.append("")
    return "\n".join(lines)


def apply_format(ctx: dict[str, Any], fmt: str, include_token_count: bool = True) -> str:
    """Render ``ctx`` as ``fmt`` (one of ``FORMATS``)."""
    if fmt == "json":
        if include_token_count:
            text = json.dumps(ctx, indent=2)
            ctx_with_tokens = {**ctx, "_estimated_tokens": estimate_tokens(text)}
            return json.dumps(ctx_with_tokens, indent=2)
        return json.dumps(ctx, indent=2)
    text = format_context_markdown(ctx)
    if include_token_count:
        tokens = estimate_tokens(text)
        text += f"\n\n# Estimated tokens: ~{tokens:,}"
    return text


def truncate_to_tokens(ctx: dict[str, Any], max_tokens: int, fmt: str) -> dict[str, Any]:
    """Naively trim lists in ctx until estimated token count fits."""
    text = apply_format(ctx, fmt, include_token_count=False)
    if estimate_tokens(text) <= max_tokens:
        return ctx
    # Trim models / routes / interfaces
    for key in ("models", "routes", "interfaces", "zod_schemas"):
        if key in ctx and isinstance(ctx[key], list):
            while ctx[key] and estimate_tokens(apply_format(ctx, fmt, False)) > max_tokens:
                ctx[key] = ctx[key][:-1]
    return ctx
