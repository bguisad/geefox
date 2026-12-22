"""In-memory Google Drive OAuth2 loopback authorization coordinator."""

from __future__ import annotations

from dataclasses import dataclass, field
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_ABOUT_URL = "https://www.googleapis.com/drive/v3/about"
_DEFAULT_SCOPE = "https://www.googleapis.com/auth/drive.file"
_SESSION_TTL_SECONDS = 600.0


@dataclass(slots=True)
class _OAuthSession:
    state: str
    client_id: str
    client_secret: str
    redirect_uri: str
    scopes: str
    token_uri: str = _TOKEN_URL
    about_uri: str = _ABOUT_URL
    created_at: float = field(default_factory=time.time)
    status: str = "pending"  # pending | authorized | error
    refresh_token: str = ""
    email: str = ""
    error: str = ""


_SESSIONS: dict[str, _OAuthSession] = {}


def _prune_expired() -> None:
    now = time.time()
    expired = [k for k, v in _SESSIONS.items() if now - v.created_at > _SESSION_TTL_SECONDS]
    for k in expired:
        _SESSIONS.pop(k, None)


def start_oauth(
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    scopes: str = _DEFAULT_SCOPE,
    auth_base_url: str = _AUTH_URL,
    token_uri: str = _TOKEN_URL,
    about_uri: str = _ABOUT_URL,
) -> dict[str, str]:
    _prune_expired()
    cid = str(client_id or "").strip()
    csec = str(client_secret or "").strip()
    if not cid or not csec:
        raise ValueError("请先填写 Google OAuth2 的 Client ID 和 Client Secret。")
    scope_str = str(scopes or _DEFAULT_SCOPE).strip() or _DEFAULT_SCOPE
    state = secrets.token_urlsafe(24)
    _SESSIONS[state] = _OAuthSession(
        state=state,
        client_id=cid,
        client_secret=csec,
        redirect_uri=redirect_uri,
        scopes=scope_str,
        token_uri=token_uri,
        about_uri=about_uri,
    )
    query = urlencode(
        {
            "client_id": cid,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope_str,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    return {
        "state": state,
        "authUrl": f"{auth_base_url}?{query}",
        "redirectUri": redirect_uri,
    }


async def complete_oauth_callback(
    *,
    state: str,
    code: str = "",
    error: str = "",
) -> dict[str, Any]:
    _prune_expired()
    sess = _SESSIONS.get(state)
    if sess is None:
        return {"ok": False, "error": "授权会话不存在或已过期，请重新发起授权。"}
    if error:
        sess.status = "error"
        sess.error = f"Google 授权被拒绝或失败：{error}"
        return {"ok": False, "error": sess.error}
    if not code:
        sess.status = "error"
        sess.error = "回调缺少授权码 code。"
        return {"ok": False, "error": sess.error}

    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            tok_resp = await client.post(
                sess.token_uri,
                data={
                    "code": code,
                    "client_id": sess.client_id,
                    "client_secret": sess.client_secret,
                    "redirect_uri": sess.redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            if tok_resp.status_code != 200:
                raise RuntimeError(f"换取 Refresh Token 失败（HTTP {tok_resp.status_code}）：{tok_resp.text[:250]}")
            tok_data = tok_resp.json()
            refresh_token = str(tok_data.get("refresh_token") or "").strip()
            access_token = str(tok_data.get("access_token") or "").strip()
            if not refresh_token:
                raise RuntimeError("Google 未返回 refresh_token，请确认已撤销旧授权后重试（需 prompt=consent）。")

            email = ""
            if access_token:
                try:
                    about_resp = await client.get(
                        sess.about_uri,
                        headers={"Authorization": f"Bearer {access_token}"},
                        params={"fields": "user(emailAddress)"},
                    )
                    if about_resp.status_code == 200:
                        email = str((about_resp.json().get("user") or {}).get("emailAddress") or "")
                except Exception:
                    email = ""

        sess.status = "authorized"
        sess.refresh_token = refresh_token
        sess.email = email
        return {"ok": True, "email": email}
    except Exception as exc:
        sess.status = "error"
        sess.error = str(exc)
        return {"ok": False, "error": sess.error}


def get_oauth_status(state: str) -> dict[str, Any]:
    _prune_expired()
    sess = _SESSIONS.get(state)
    if sess is None:
        return {"status": "error", "error": "授权会话不存在或已过期。"}
    if sess.status == "authorized":
        return {
            "status": "authorized",
            "refreshToken": sess.refresh_token,
            "email": sess.email,
        }
    if sess.status == "error":
        return {"status": "error", "error": sess.error}
    return {"status": "pending"}
