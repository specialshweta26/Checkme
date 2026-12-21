"""Shared bounded HTTP transport and public JSON workflow steps."""

import asyncio
import ipaddress
import json
import socket
from datetime import datetime, timezone
import httpx


def now():
    return datetime.now(timezone.utc).isoformat()


def config(raw):
    method = str(raw.get("method", "GET")).upper()
    url = str(raw.get("url", "")).strip()
    if len(url) > 2048 or method not in ("GET", "POST", "PATCH"):
        raise ValueError("Use GET, POST or PATCH and a public HTTPS endpoint.")
    try:
        u = httpx.URL(url)
    except httpx.InvalidURL as e:
        raise ValueError("Invalid API URL") from e
    if u.scheme != "https" or not u.host or u.userinfo or u.port not in (None, 443) or u.fragment or "\\" in url:
        raise ValueError("Use public HTTPS on port 443 without embedded credentials.")
    out = {"method": method, "url": str(u).replace("%7Bid%7D", "{id}")}
    if method != "GET":
        if raw.get("pick"):
            out["pick"] = str(raw["pick"])[:120]
        out["batch"] = raw.get("batch") is True
        out["verify"] = method == "PATCH" and raw.get("verify") is True
        body = raw.get("body") or ""
        if not isinstance(body, str) or len(body) > 32768:
            raise ValueError("Use up to 32 KB of JSON.")
        if body.strip():
            if not isinstance(json.loads(body), (dict, list)):
                raise ValueError("Expected JSON object or list")
            out["body"] = body
        else:
            out["from"] = str(raw.get("from") or "previous")
    return out


async def public_target(url):
    u = httpx.URL(url)
    infos = await asyncio.get_running_loop().getaddrinfo(u.raw_host.decode(), 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(i[4][0]) for i in infos]
    if not ips or any(
        not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local or getattr(ip, "ipv4_mapped", None)
        for ip in ips
    ):
        raise ValueError("Only public API addresses are permitted")
    ip = next((i for i in ips if i.version == 4), ips[0])
    return u.copy_with(host=str(ip)), u.raw_host.decode()


def validate(result):
    if isinstance(result, dict) and (
        result.get("success") is False
        or result.get("ok") is False
        or str(result.get("status", "")).lower() in ("failed", "error", "blocked", "incomplete")
    ):
        raise ValueError("API reported an unsuccessful operation")
    text = json.dumps(result, allow_nan=False)
    if len(text) > 4000000 or chr(92) + "u0000" in text:
        raise ValueError("Response cannot be stored safely")
    return {"data": result, "text": text[:20000]}


async def run(cfg, source, rec, save):
    import uuid

    cfg = config(cfg)
    method = cfg["method"]
    rec["backend"] = "public_api"
    log = rec.setdefault("http_log", [])
    if method == "GET":
        async with (
            asyncio.timeout(60),
            httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as client,
        ):
            target, host = await public_target(cfg["url"])
            return validate(await send(client, method, target, log, host=host))
    if rec.get("sending"):
        raise ValueError("Unconfirmed request. Check the destination before starting a new run.")
    if not rec.get("authorized"):
        if cfg.get("pick"):
            source = source[cfg["pick"]]
        payload = json.loads(cfg["body"]) if cfg.get("body") else source
        if not isinstance(payload, (dict, list)) or len(json.dumps(payload, allow_nan=False)) > 120000:
            raise ValueError("Writes require a JSON object or array under 120 KB")
        if cfg["batch"]:
            if not isinstance(payload, list) or len(payload) > 200:
                raise ValueError("Batch must have at most 200 entries")
            if not payload:
                return validate([])
            seen = set()
            for item in payload:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("body"), dict)
                    or not isinstance(item.get("key"), str)
                    or not item["key"]
                    or item["key"] in seen
                ):
                    raise ValueError("Each entry needs an object body and a unique key")
                seen.add(item["key"])
                if "{id}" in cfg["url"] and (type(item.get("id")) != int or not 0 < item["id"] < 10**15):
                    raise ValueError("Invalid target ID")
        rec["data"] = {"review": dict(method=method, url=cfg["url"], body=payload, token=str(uuid.uuid4()))}
        return {"text": "Awaiting review of the exact API request", "pending": True}
    state = rec["data"]
    payload = state["review"]["body"]
    items = payload if cfg["batch"] else [dict(body=payload)]
    completed = state.setdefault("completed", [])
    async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as client:
        for item in items[len(completed) :]:
            url = cfg["url"].replace("{id}", str(item.get("id", "")))
            target, host = await public_target(url)
            if "accepted" not in state:
                rec["sending"] = True
                await save()
                async with asyncio.timeout(30):
                    response = await send(client, method, target, log, item["body"], host=host, attempts=1)
                validate(response)
                state["accepted"] = {"response": response, "key": item.get("key")}
                rec["sending"] = False
                if cfg["verify"]:
                    await save()
            result = state["accepted"]
            if cfg["verify"]:
                async with asyncio.timeout(60):
                    result["fresh"] = await send(client, "GET", target, log, host=host)
                validate(result["fresh"])
            if len(json.dumps(completed)) + len(json.dumps(result)) > 2000000:
                raise ValueError("Batch output too large")
            completed.append(state.pop("accepted"))
            await save()
            if len(completed) < len(items):
                await asyncio.sleep(0.5)
    return validate(completed if cfg["batch"] else completed[0] if cfg["verify"] else completed[0]["response"])


def resume(steps, action, review_id=None):
    from copy import deepcopy

    steps = deepcopy(steps)
    for i, s in enumerate(steps):
        if s.get("backend") != "public_api":
            continue
        if action == "retry" and s["status"] == "failed" and not s.get("sending"):
            s.update(status="pending", error="")
            for later in steps[i + 1 :]:
                if later["status"] == "skipped" and not later.get("skip_reason"):
                    later["status"] = "pending"
            return steps
        if action in ("approve", "reject") and s["status"] == "needs_approval" and s.get("data", {}).get("review"):
            if not review_id or s["data"]["review"]["token"] != review_id:
                raise ValueError("Review is out of date")
            if action == "reject":
                s.update(status="succeeded", data={"declined": True}, output="Declined")
            else:
                s.update(status="pending", authorized=True)
            return steps
    raise ValueError("No matching API request to resume")


async def send(client, method, url, log, payload=None, *, host=None, attempts=3, capture=None):
    options = {"headers": {"Host": host}, "extensions": {"sni_hostname": host}} if host else {}
    for attempt in range(1, attempts + 1):
        entry = dict(at=now(), endpoint=str(url).split("?")[0] if not host else host, method=method, attempt=attempt)
        log.append(entry)
        delay = 2 ** (attempt - 1)
        try:
            async with client.stream(method, url, json=payload, **options) as response:
                entry["status"] = code = response.status_code
                if 200 <= code < 300:
                    body = bytearray()
                    async for chunk in response.aiter_bytes(65536):
                        body.extend(chunk)
                        if len(body) > 4_000_000:
                            raise ValueError("Response exceeds 4 MB")
                    if capture is not None:
                        if len(body)>1500000:raise ValueError("Source exceeds 1.5 MB")
                        capture.update(raw_body=body.decode("utf-8-sig"),headers={k:v for k,v in response.headers.items() if k.lower() not in ("authorization","set-cookie","cookie","proxy-authorization","x-api-key")})
                    if code == 204 and capture is None:
                        return {"status": 204}

                    result = json.loads(body)
                    if not isinstance(result, (dict, list)):
                        raise ValueError("Expected an object")
                    return result
                if code not in (408,425,429) and code < 500:
                    raise ValueError(f"API returned HTTP {code}")
                wait = response.headers.get("Retry-After", "")
                if wait and not wait.isdigit():
                    from email.utils import parsedate_to_datetime
                    import math
                    try:
                        wait=str(max(0,math.ceil((parsedate_to_datetime(wait)-datetime.now(timezone.utc)).total_seconds())))
                    except (ValueError,TypeError,OverflowError):
                        wait=""
                if wait.isdigit():
                    delay = max(delay, int(wait))
                    if delay > 30:
                        raise ValueError("Rate limited. Resume later.")
        except httpx.TransportError as exc:
            entry["error"] = type(exc).__name__
        if attempt < attempts:
            entry["retry_delay_s"]=delay
            await asyncio.sleep(delay)
    raise ValueError(f"API unavailable after {attempts} attempts ({entry.get('status', entry.get('error'))})")
