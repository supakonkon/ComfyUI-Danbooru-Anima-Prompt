"""Explicit remote favorites; never mirror local folders or uploaded images."""
from .config import load_settings
from .donmai_client import get
from .danbooru_history import is_upload_id, pid_of

BASE_URL = "https://danbooru.donmai.us"


def _credentials():
    s = load_settings()
    user = str(s.get("danbooru_username") or "").strip()
    key = str(s.get("danbooru_api_key") or "").strip()
    uid = str(s.get("danbooru_user_id") or "").strip()
    if not user or not key or key == "***" or not uid.isascii() or not uid.isdigit() or int(uid) <= 0:
        return None
    return user, key, int(uid)


def _call(credentials, path, method="GET", params=None, data=None):
    try:
        response = get(BASE_URL + path, method=method, params=params, data=data,
                       timeout=20, auth=credentials[:2], auth_fallback=False)
    except Exception as exc:
        # No credentials, URL query or response body escape to browser logs.
        raise RuntimeError("Danbooru お気に入り API に接続できません") from exc
    if response.status_code not in (200, 201, 204):
        raise RuntimeError(f"Danbooru お気に入り API: HTTP {response.status_code}")
    return response


def _status(credentials, pid):
    response = _call(credentials, "/favorites.json",
                     params={"search[post_id]": pid, "search[user_name]": credentials[0], "limit": 1})
    try:
        records = response.json()
        if not isinstance(records, list):
            raise ValueError("Unexpected favorite response")
        if any(int(row["post_id"]) != pid or int(row["user_id"]) != credentials[2] for row in records):
            raise ValueError("Favorite account mismatch")
        return bool(records)
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Danbooru お気に入り情報が不正です（設定の User ID を確認）") from exc


def favorite(pid, action="status"):
    pid = int(pid_of(pid))
    if is_upload_id(pid):
        raise ValueError("ローカルアップロード画像は Danbooru に登録できません")
    if action not in ("status", "add", "remove"):
        raise ValueError("Invalid favorite action")
    credentials = _credentials()
    if not credentials:
        if action != "status":
            raise ValueError("Danbooru の認証設定が必要です")
        return {"configured": False, "favorited": False}
    current = _status(credentials, pid)
    if action == "add" and not current:
        _call(credentials, "/favorites.json", method="POST", data={"post_id": pid})
        current = _status(credentials, pid)
        if not current:
            raise RuntimeError("Danbooru お気に入り登録を確認できません")
    elif action == "remove" and current:
        _call(credentials, f"/favorites/{pid}.json", method="DELETE")
        current = _status(credentials, pid)
        if current:
            raise RuntimeError("Danbooru お気に入り解除を確認できません")
    return {"configured": True, "favorited": current}
