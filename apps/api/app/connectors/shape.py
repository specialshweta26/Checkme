from __future__ import annotations

import re
from typing import Any


def slim_search(result: Any, query: str = "") -> dict:
    if not isinstance(result, dict):
        return {"raw": result}
    question = query or str(result.get("query") or "")
    candidates = []
    for item in (result.get("candidates") or result.get("matches") or [])[:12]:
        if not isinstance(item, dict):
            continue
        fields, _required = _schema_fields(item)
        candidates.append(
            {
                "public_name": item.get("public_name") or item.get("name"),
                "description": (item.get("description") or "")[:800],
                "score": item.get("score"),
                "arguments": fields,
                "required": _required,
                "schema": _full_schema(item),
                **({"read_only": True} if catalog_read_only(item) else {}),
            }
        )
    return {"query": result.get("query") or question, "candidates": candidates}


def catalog_read_only(item: dict) -> bool:
    """The gateway's catalog marks this action read-only (MCP ``readOnlyHint``, or a ``read_only`` flag) and not
    destructive. Without such a mark nothing is assumed."""
    ann = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}

    def flag(*names):
        for src in (ann, item):
            for name in names:
                if isinstance(src.get(name), bool):
                    return src[name]
        return None

    read = flag("readOnlyHint", "read_only_hint", "read_only", "readOnly", "readonly")
    destructive = flag("destructiveHint", "destructive_hint", "destructive")
    if read is None:
        # A catalog that says so in words: "Read-only. Returns today's OTIF…", never "not read-only".
        text = str(item.get("description") or "")
        read = bool(re.search(r"\bread[- ]only\b", text, re.I)) and not re.search(r"\bnot\s+(?:a\s+)?read[- ]only\b", text, re.I)
    return read is True and destructive is not True


def _full_schema(item: dict) -> dict:
    schema = item.get("inputSchema") or item.get("input_schema") or item.get("parameters") or item.get("schema") or {}
    return schema if isinstance(schema, dict) else {}


def _schema_fields(item: dict) -> tuple[list[str], list[str]]:
    schema = item.get("inputSchema") or item.get("input_schema") or item.get("parameters") or item.get("schema") or {}
    if not isinstance(schema, dict):
        return [], []
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    return list(props)[:24], [str(item) for item in required[:24]]


