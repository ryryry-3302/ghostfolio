"""Minimal Ghostfolio REST client (stdlib only). Tokens are never printed or logged."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class ApiError(RuntimeError):
    def __init__(self, status: int, path: str, body: str):
        super().__init__(f"HTTP {status} on {path}: {body[:500]}")
        self.status = status
        self.body = body


class Ghostfolio:
    def __init__(self, base_url: str, token_file: str):
        self.base = base_url.rstrip("/")
        token = Path(os.path.expanduser(token_file)).read_text().strip()
        self._jwt = self._request("POST", "/api/v1/auth/anonymous", {"accessToken": token}, auth=False)["authToken"]

    def _request(self, method: str, path: str, body=None, *, auth: bool = True, timeout: int = 300):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        if auth:
            req.add_header("Authorization", "Bearer " + self._jwt)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, path, e.read().decode(errors="replace")) from None

    def get(self, path: str, **params):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return self._request("GET", path + q)

    def post(self, path: str, body, **params):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return self._request("POST", path + q, body)

    def put(self, path: str, body):
        return self._request("PUT", path, body)
