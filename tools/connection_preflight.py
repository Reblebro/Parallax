"""Parallax host-link preflight: read-only, dependency-free connectivity check.

No credentials are read, transmitted, or printed. HTTP 4xx counts as network
reachable but not a healthy endpoint. Local/private targets are permitted;
public addresses are blocked unless explicitly authorized with --allow-public.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request


def validate_base_url(base_url: str, allow_public: bool = False) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("A full http(s) host URL is required")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Credentials must not appear in the URL")
    if parsed.query or parsed.fragment:
        raise ValueError("Use only a host URL, not a query or fragment")
    if parsed.path not in ("", "/"):
        raise ValueError("Use --path for the endpoint path")
    host = parsed.hostname.lower()
    if not allow_public:
        if host not in ("localhost",) and not host.endswith(".local"):
            try:
                address = ipaddress.ip_address(host)
            except ValueError as exc:
                raise ValueError("Hostnames other than localhost or .local require --allow-public") from exc
            if not (address.is_private or address.is_loopback or address.is_link_local):
                raise ValueError("Refusing public target without --allow-public")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError("Invalid port")
    return base_url.rstrip("/")


def probe(base_url: str, path: str = "/", timeout: float = 3, allow_public: bool = False) -> dict:
    base = validate_base_url(base_url, allow_public=allow_public)
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("The probe path must begin with a single /")
    if timeout <= 0 or timeout > 30:
        raise ValueError("Timeout must be between 0 and 30 seconds")
    url = base + path
    parsed = urllib.parse.urlsplit(url)
    if parsed.netloc != urllib.parse.urlsplit(base).netloc:
        raise ValueError("Probe path cannot change the target host")
    start = time.monotonic()
    output = {"schema": "parallax-preflight-v1", "target": base, "path": path,
              "reachable": False, "status": "unknown", "http_status": None,
              "duration_ms": None}
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "Parallax-Preflight/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            output["reachable"] = True
            output["http_status"] = response.status
            output["status"] = "ok" if 200 <= response.status < 400 else "http_error"
            response.read(1)
    except urllib.error.HTTPError as exc:
        output["reachable"] = True
        output["http_status"] = exc.code
        output["status"] = "http_error"
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
        output["status"] = "unreachable"
        output["failure_class"] = type(exc).__name__
    finally:
        output["duration_ms"] = round((time.monotonic() - start) * 1000)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect a Naroth host link without sending credentials")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--path", default="/")
    parser.add_argument("--timeout", type=float, default=3)
    parser.add_argument("--allow-public", action="store_true")
    args = parser.parse_args()
    try:
        result = probe(args.base_url, args.path, args.timeout, args.allow_public)
    except (ValueError, OverflowError) as exc:
        result = {"schema": "parallax-preflight-v1", "reachable": False,
                  "status": "invalid_target", "error": str(exc)}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
