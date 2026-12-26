"""Bounded descriptive statistics for returned records. No remote calls or source mutations."""

import json
import math
import re
from datetime import date

from app.agent.jsonsize import fits
from app.agent import tables


def profile(value, previous=()):
    try:
        if not isinstance(value, (dict, list)) or not fits(value, 1_500_000):
            return None
        if isinstance(value, dict) and any(
            value.get(k) for k in ("error", "errors", "saved_to_computer_dir", "big_table")
        ):
            return None
        from app.agent.analytics_view import column_key, matching_count
        matrix = column_key(value)
        rows = value["rows"] if matrix else tables.find_rows(value)
        if not rows or not all(isinstance(r, (list, dict)) for r in rows[:500]):
            return None
        sample = rows[:500]
        keys = {}
        for r in sample:
            for k in r if isinstance(r, dict) else range(len(r)):
                if len(keys) >= 25:
                    break
                keys[k] = None
        if not keys:
            return None
        from app.agent.coverage import incomplete

        partial = incomplete(value)
        n = len(sample)
        total = (
            tables._num(value, ("total_rows", "totalRows", "totalCount", "total_count"))
            if isinstance(value, dict)
            else None
        )
        if isinstance(value, dict):
            partial = partial or bool(value.get("next_cursor") or value.get("nextCursor") or value.get("offset"))

        if matrix and matching_count(value):
            total = len(rows)
        result = dict(
            scope="primary row axis" if matrix else "largest returned table",
            returned=len(rows),
            examined=n,
            partial=partial or n < len(rows),
            duplicate_rows=n - len({json.dumps(r, sort_keys=True, default=str) for r in sample}),
            columns={},
        )
        result["pagination"] = "partial" if partial else "all reported rows" if total == len(rows) else "unknown"
        if total is not None:
            result["reported_rows"] = total
        if len(keys) > 24:
            result["columns_limited"] = True
        for key in list(keys)[:24]:
            name = str(key)
            if (
                isinstance(key, int)
                and isinstance(value, dict)
                and isinstance(value.get("columns"), list)
                and key < len(value["columns"])
            ):
                name = f"{key}:{value['columns'][key]}"
            if len(name) > 72:
                continue
            vals = [
                r.get(key) if isinstance(r, dict) else r[key] if isinstance(key, int) and key < len(r) else None
                for r in sample
            ]
            present = [v for v in vals if v is not None and v != ""]
            if not present:
                result["columns"][name] = {"missing": n}
                continue
            types = {type(v).__name__ for v in present}
            info = {"type": "/".join(sorted(types)), "missing": n - len(present)}
            result["columns"][name] = info
            if types & {"list", "dict"}:
                continue
            distinct = len({(type(v), v) for v in present})
            info["distinct"] = distinct
            terms = set(re.findall("[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()))
            ident = bool(terms & {"id", "key", "sku", "code", "uuid", "identifier"})
            if (ident or "email" in terms) and distinct == n and n >= 2:
                info["possible_key"] = True
            if types <= {"int", "float"} and not ident and all(math.isfinite(v) for v in present):
                avg = sum(present) / len(present)
                if math.isfinite(avg):
                    info.update(min=min(present), max=max(present), mean=round(avg, 4))
                if terms & {
                    "price",
                    "average",
                    "avg",
                    "rate",
                    "percent",
                    "percentage",
                    "ratio",
                    "margin",
                    "pct",
                    "median",
                }:
                    info["summation"] = "non-additive"
                elif terms & {"total", "stock", "inventory", "balance", "snapshot"}:
                    info["summation"] = "check overlap and time"
                elif terms & {"amount", "quantity", "units", "revenue", "sales", "qty", "cost"}:
                    info["summation"] = "possibly additive at same grain"
            elif types == {"str"} and all(re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].*)?", v) for v in present):
                try:
                    days = [date.fromisoformat(v[:10]) for v in present]
                except ValueError:
                    continue
                info.update(
                    type="date",
                    earliest=str(min(days)),
                    latest_observed=str(max(days)),
                    days_since_latest=(date.today() - max(days)).days,
                )
            if ident and isinstance(key, str):
                for old in previous[-4:]:
                    other = (old.get("profile") or {}).get("columns", {}).get(name, {})
                    if other.get("type") == info["type"] and (other.get("possible_key") or info.get("possible_key")):
                        info["possible_join"] = old.get("result_id")
                        break
        return result
    except (TypeError, ValueError, OverflowError, RecursionError, IndexError, KeyError):
        return None


def attach(ctx, value, payload, rid):
    from app.agent.multiplan import trace

    index = next((i for i, r in enumerate(ctx.results) if r.get("result_id") == rid), None)
    if index is None:
        return payload
    p = profile(value, ctx.results[:index])
    if not p:
        return payload
    if index and ctx.results[index].get("analytics_read"):
        candidates = relationships(value, ctx.results[:index])
        if candidates:
            p["relationship_candidates"] = candidates
            p["join_check"] = (
                "Sample hints only. Confirm meaning and validate full key uniqueness and coverage via group_records."
            )
    ctx.results[index]["profile"] = p
    plan = trace(ctx)
    plan["profiles"] = plan.get("profiles", 0) + 1
    if isinstance(payload, list) and p.get("relationship_candidates"):
        payload = {"rows": payload}
    if not isinstance(payload, dict) or "data_profile" in payload or "parameters" in payload:
        return payload
    compact = dict(p, columns={})
    for k, v in p["columns"].items():
        if not fits({**compact, "columns": {**compact["columns"], k: v}}, 1600):
            compact["columns_limited"] = True
            break
        compact["columns"][k] = v
    return {**payload, "data_profile": compact, "result_id": rid}


def _keys(data):
    """Small typed key signatures for discovery only. Never expose values."""
    if not fits(data, 1_500_000):
        return {}
    rows = tables.find_rows(data)[:500]
    if len(rows) < 2 or not isinstance(rows[0], (list, dict)):
        return {}
    keys = list(rows[0])[:32] if isinstance(rows[0], dict) else range(min(len(rows[0]), 32))
    result = {}
    for k in keys:
        if len(str(k)) > 80:
            continue
        vals = [tables._cell(r, k) for r in rows]
        if not all(type(v) in (str, int) and 0 < len(str(v).strip()) <= 128 for v in vals):
            continue
        distinct = {(type(v), v) for v in vals}
        if len(distinct) >= 2:
            result[str(k)] = (distinct, len(distinct) == len(rows))
    return result


def relationships(data, previous):
    current = _keys(data)
    candidates = []
    for rec in previous[-4:]:
        if not current or not rec.get("analytics_read") or rec.get("coverage_issue"):
            continue
        other = _keys(rec["data"])
        for k, (values, unique) in current.items():
            for column, (old, old_unique) in other.items():
                if not (unique or old_unique):
                    continue
                matched = len(old & values)
                if matched < 2 or matched * 2 < min(len(old), len(values)):
                    continue
                candidates.append(
                    dict(
                        column=k,
                        other_result=rec["result_id"],
                        other_column=column,
                        overlap=matched,
                        unique_in_sample="both" if unique and old_unique else "current" if unique else "other",
                    )
                )
    return sorted(candidates, key=lambda x: -x["overlap"])[:5]
