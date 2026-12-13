"""Danbooru / cdn.donmai.us client.

Cloudflare now puts a Turnstile check in front of both the API and the image
CDN. Plain requests receive 403 and the browsers show an empty gallery.
A normal Chrome window can finish that check. We keep its cf_clearance and
replay it with curl_cffi (browser TLS). The cookie is tied to this machine's
IP and to the Chrome user agent, so the user agent is stored with it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
from urllib.parse import urlencode, urlparse

_STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "donmai_cf.json")
_PROFILE = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".", "danbooru_anima_cf_profile")
_LOCK = threading.Lock()
_CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
)


class DonmaiBlocked(RuntimeError):
    pass


def _proxies():
    found = urllib.request.getproxies() or {}
    proxies = {}
    for key in ("http", "https"):
        value = found.get(key)
        if value:
            proxies[key] = value
    return proxies


def _proxy_server():
    proxies = _proxies()
    return proxies.get("https") or proxies.get("http") or ""


def _load_store():
    try:
        with open(_STORE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return "", {}, ""
    ua = str(data.get("ua") or "")
    cookies = data.get("cookies") if isinstance(data.get("cookies"), dict) else {}
    cookies = {str(k): str(v) for k, v in cookies.items() if k and v}
    impersonate = str(data.get("impersonate") or "")
    return ua, cookies, impersonate


def _save_store(ua, cookies, impersonate=""):
    os.makedirs(os.path.dirname(_STORE), exist_ok=True)
    tmp = _STORE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"ua": ua, "cookies": cookies, "impersonate": impersonate}, f, ensure_ascii=False)
    os.replace(tmp, _STORE)


def _chrome_profiles():
    names = []
    try:
        from curl_cffi.requests.impersonate import BrowserType
        names = [x.value for x in BrowserType]
    except Exception:
        return [(0, "chrome")]
    found = []
    for name in names:
        if not name.startswith("chrome") or "android" in name or "macos" in name:
            continue
        digits = ""
        for ch in name[6:]:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits:
            found.append((int(digits), name))
    found.sort()
    return found or [(0, "chrome")]


def _chrome_major(ua):
    token = "Chrome/"
    i = str(ua or "").find(token)
    if i < 0:
        return 0
    j = i + len(token)
    text = str(ua or "")
    digits = ""
    while j < len(text) and text[j].isdigit():
        digits += text[j]
        j += 1
    try:
        return int(digits or "0")
    except Exception:
        return 0


def _impersonate_for_ua(ua):
    profiles = _chrome_profiles()
    major = _chrome_major(ua)
    if major <= 0:
        return profiles[-1][1]
    chosen = profiles[0][1]
    for ver, name in profiles:
        if ver <= major:
            chosen = name
        else:
            break
    return chosen


def _chrome_path():
    for path in _CHROME_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    try:
        import winreg
        keys = (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        )
        for root, sub in keys:
            try:
                with winreg.OpenKey(root, sub) as key:
                    val, _typ = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            if val and os.path.isfile(val):
                return val
    except Exception:
        pass
    return ""


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _is_challenge(resp):
    if getattr(resp, "status_code", 0) != 403:
        return False
    mitigated = ""
    try:
        mitigated = resp.headers.get("cf-mitigated") or ""
    except Exception:
        mitigated = ""
    if mitigated:
        return True
    text = (getattr(resp, "text", "") or "")[:2500].lower()
    return "just a moment" in text or "请稍候" in text or "cdn-cgi/challenge" in text or "turnstile" in text


def _basic_header(user, key):
    """Danbooru 用登录名 + API Key 做 HTTP Basic。缺一就不登录。"""
    user = str(user or "").strip()
    key = str(key or "").strip()
    if not user or not key or key == "***":
        return ""
    token = base64.b64encode((user + ":" + key).encode("utf-8")).decode("ascii")
    return "Basic " + token


def _auth_for(url, auth):
    """只给 danbooru.donmai.us 的接口加凭据，图片 CDN 不带 Key。"""
    host = (urlparse(url).hostname or "").lower()
    if host != "danbooru.donmai.us":
        return ""
    if auth is not None:
        if isinstance(auth, (tuple, list)) and len(auth) >= 2:
            return _basic_header(auth[0], auth[1])
        return ""
    try:
        from .config import load_settings
        settings = load_settings()
    except Exception:
        return ""
    return _basic_header(settings.get("danbooru_username"), settings.get("danbooru_api_key"))


def _raw(method, url, params, timeout, data=None, auth=None):
    from curl_cffi import requests as cr

    ua, cookies, impersonate = _load_store()
    if not impersonate:
        impersonate = _impersonate_for_ua(ua)
    headers = {
        "Accept": "application/json,image/avif,image/webp,image/*,*/*;q=0.8",
        "Referer": "https://danbooru.donmai.us/",
    }
    auth_header = _auth_for(url, auth)
    if auth_header:
        headers["Authorization"] = auth_header
    if ua:
        headers["User-Agent"] = ua
    proxies = _proxies() or None
    if isinstance(timeout, (tuple, list)):
        timeout = timeout[-1] if timeout else 30
    kw = dict(
        params=params,
        headers=headers,
        cookies=cookies or None,
        proxies=proxies,
        impersonate=impersonate or "chrome",
        timeout=timeout or 30,
    )
    if data is not None:
        kw["data"] = data
    return cr.request(method or "GET", url, allow_redirects=False, **kw)


async def _cdp(ws, msg_id, method, params=None):
    await ws.send_json({"id": msg_id, "method": method, "params": params or {}})
    while True:
        msg = await ws.receive_json()
        if msg.get("id") == msg_id:
            return msg


def _cookie_map(raw):
    cookies = {}
    for item in raw or []:
        name = item.get("name")
        value = item.get("value")
        domain = (item.get("domain") or "")
        if name and value and "donmai.us" in domain:
            cookies[name] = value
    return cookies


async def _read_clearance(port, pid=0, start_url=""):
    import aiohttp

    start_url = start_url or "https://danbooru.donmai.us/posts?tags=rating:g"
    deadline = time.time() + 20
    pages = None
    async with aiohttp.ClientSession() as sess:
        while time.time() < deadline:
            try:
                async with sess.get(f"http://127.0.0.1:{port}/json/list", timeout=2) as resp:
                    pages = await resp.json()
                if pages:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.25)
        if not pages:
            return "", {}
        page = next((p for p in pages if "donmai.us" in (p.get("url") or "") and p.get("webSocketDebuggerUrl")), None)
        if page is None:
            page = next((p for p in pages if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
        if not page:
            return "", {}
        try:
            async with sess.get(f"http://127.0.0.1:{port}/json/version", timeout=2) as resp:
                version = await resp.json()
        except Exception:
            version = {}
        async with sess.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=8 * 1024 * 1024) as ws:
            try:
                await _cdp(ws, 1, "Page.bringToFront")
            except Exception:
                pass
            if "donmai.us" not in (page.get("url") or ""):
                try:
                    await _cdp(ws, 50, "Page.navigate", {"url": start_url})
                except Exception:
                    pass
            ua = ""
            cookies = {}
            for i in range(160):
                cookie_msg = await _cdp(
                    ws,
                    i + 10,
                    "Network.getCookies",
                    {"urls": ["https://danbooru.donmai.us/", "https://cdn.donmai.us/", "https://donmai.us/"]},
                )
                cookies = _cookie_map((cookie_msg.get("result") or {}).get("cookies"))
                if not cookies.get("cf_clearance"):
                    try:
                        async with sess.ws_connect(version["webSocketDebuggerUrl"], max_msg_size=4 * 1024 * 1024) as bws:
                            browser_msg = await _cdp(bws, 1, "Storage.getCookies")
                            cookies = _cookie_map((browser_msg.get("result") or {}).get("cookies")) or cookies
                    except Exception:
                        pass
                if cookies.get("cf_clearance"):
                    ua_msg = await _cdp(
                        ws,
                        9000,
                        "Runtime.evaluate",
                        {"expression": "navigator.userAgent", "returnByValue": True},
                    )
                    ua = ((ua_msg.get("result") or {}).get("result") or {}).get("value") or ""
                    return ua, cookies
                await asyncio.sleep(0.45)
            return ua, cookies


async def _click_turnstile(ws, msg_id):
    expr = (
        "(() => {"
        "var list = document.querySelectorAll('iframe');"
        "for (var i = 0; i < list.length; i++) {"
        "  var src = list[i].src || '';"
        "  if (src.indexOf('challenges.cloudflare.com') < 0 && src.indexOf('turnstile') < 0) continue;"
        "  var r = list[i].getBoundingClientRect();"
        "  if (r.width < 8 || r.height < 8) continue;"
        "  return {x: r.left + Math.min(30, r.width / 2), y: r.top + r.height / 2};"
        "}"
        "return null;"
        "})()"
    )
    msg = await _cdp(ws, msg_id, "Runtime.evaluate", {"expression": expr, "returnByValue": True})
    pos = ((msg.get("result") or {}).get("result") or {}).get("value")
    if not isinstance(pos, dict):
        return
    try:
        x = float(pos.get("x"))
        y = float(pos.get("y"))
    except Exception:
        return
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        await _cdp(ws, msg_id + 1, "Input.dispatchMouseEvent", {
            "type": kind,
            "x": x,
            "y": y,
            "button": "left",
            "clickCount": 1,
        })


def _family_pids(root):
    root = int(root or 0)
    if root <= 0:
        return set()
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
        TH32CS_SNAPPROCESS = 0x00000002

        class PE(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return {root}
        edges = []
        try:
            pe = PE()
            pe.dwSize = ctypes.sizeof(PE)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                edges.append((int(pe.th32ProcessID), int(pe.th32ParentProcessID)))
                ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            kernel32.CloseHandle(snap)
        children = {}
        for pid, parent in edges:
            children.setdefault(parent, []).append(pid)
        found = set()
        stack = [root]
        while stack:
            cur = stack.pop()
            if cur in found:
                continue
            found.add(cur)
            stack.extend(children.get(cur, []))
        return found or {root}
    except Exception:
        return {root}


_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_PROFILE_MARK = "danbooru_anima_cf_profile"


def _profile_chrome_pids():
    """Only the clearance Chrome. Never the user's everyday browser."""
    if os.name != "nt":
        return set()
    try:
        out = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                "Where-Object { $_.CommandLine -and $_.CommandLine.Contains('" + _PROFILE_MARK + "') } | "
                "ForEach-Object { $_.ProcessId }",
            ],
            stderr=subprocess.DEVNULL,
            timeout=12,
            creationflags=_CREATE_NO_WINDOW,
            text=True,
        )
    except Exception:
        return None
    pids = set()
    for line in str(out or "").split():
        if line.isdigit():
            pids.add(int(line))
    return pids


def _kill_profile_chrome():
    pids = _profile_chrome_pids() or []
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                timeout=8,
            )
        except Exception:
            pass


def _mark_profile_clean():
    """Clear the crash flag so the next open goes to Danbooru, not Restore pages."""
    default = os.path.join(_PROFILE, "Default")
    try:
        os.makedirs(default, exist_ok=True)
    except Exception:
        return
    pref_path = os.path.join(default, "Preferences")
    data = {}
    if os.path.isfile(pref_path):
        try:
            with open(pref_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    profile = data.get("profile")
    if not isinstance(profile, dict):
        profile = {}
        data["profile"] = profile
    profile["exit_type"] = "Normal"
    profile["exited_cleanly"] = True
    session = data.get("session")
    if not isinstance(session, dict):
        session = {}
        data["session"] = session
    session["restore_on_startup"] = 5
    try:
        tmp = pref_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, pref_path)
    except Exception:
        pass
    folders = [default]
    sessions = os.path.join(default, "Sessions")
    if os.path.isdir(sessions):
        folders.append(sessions)
    for folder in folders:
        try:
            names = os.listdir(folder)
        except Exception:
            continue
        for name in names:
            if name in ("Last Session", "Last Tabs", "Current Session", "Current Tabs") or name.startswith("Session_") or name.startswith("Tabs_"):
                try:
                    os.remove(os.path.join(folder, name))
                except Exception:
                    pass


def _close_debug_browser(port):
    async def _run():
        import aiohttp
        async with aiohttp.ClientSession() as sess:
            async with sess.get(f"http://127.0.0.1:{port}/json/version", timeout=2) as resp:
                version = await resp.json()
            ws_url = (version or {}).get("webSocketDebuggerUrl") or ""
            if not ws_url:
                return
            async with sess.ws_connect(ws_url, max_msg_size=1024 * 1024) as ws:
                await _cdp(ws, 1, "Browser.close")

    try:
        asyncio.run(asyncio.wait_for(_run(), timeout=3))
    except Exception:
        pass


def _raise_chrome(pids, steal_focus=False):
    """Bring the clearance window forward. The callback must stay referenced."""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return False
    wanted = set()
    for pid in pids or []:
        try:
            num = int(pid or 0)
        except Exception:
            num = 0
        if num > 0:
            wanted |= _family_pids(num)
    if not wanted:
        return False
    user32 = ctypes.windll.user32
    found = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if int(owner.value) not in wanted:
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        area = max(0, int(rect.right) - int(rect.left)) * max(0, int(rect.bottom) - int(rect.top))
        if area >= 80 * 60:
            found.append((area, hwnd))
        return True

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    callback = enum_proc(_cb)
    user32.EnumWindows(callback, 0)
    if not found:
        return False
    hwnd = max(found)[1]
    HWND_TOPMOST = -1
    SWP_SHOWWINDOW = 0x0040
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    if steal_focus:
        user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint, ctypes.c_void_p]
        user32.keybd_event(0x12, 0, 0, None)
    try:
        user32.ShowWindow(hwnd, 9)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 40, 40, 980, 720, SWP_SHOWWINDOW)
        if steal_focus:
            user32.SetForegroundWindow(hwnd)
    finally:
        if steal_focus:
            user32.keybd_event(0x12, 0, 2, None)
    return True


_CONCEAL_PIDS = {"t": 0.0, "key": None, "pids": set()}


def _conceal_chrome(pids):
    """Keep the real Chrome off-screen and out of the taskbar."""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return
    roots = []
    for pid in pids or []:
        try:
            num = int(pid or 0)
        except Exception:
            num = 0
        if num > 0:
            roots.append(num)
    if not roots:
        return
    key = tuple(roots)
    now = time.monotonic()
    if _CONCEAL_PIDS["key"] == key and now - _CONCEAL_PIDS["t"] < 2.5:
        wanted = _CONCEAL_PIDS["pids"]
    else:
        wanted = set()
        for num in roots:
            wanted |= _family_pids(num)
        _CONCEAL_PIDS["t"] = now
        _CONCEAL_PIDS["key"] = key
        _CONCEAL_PIDS["pids"] = wanted
    if not wanted:
        return
    user32 = ctypes.windll.user32
    found = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if int(owner.value) in wanted:
            found.append(hwnd)
        return True

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    callback = enum_proc(_cb)
    user32.EnumWindows(callback, 0)
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    for hwnd in found:
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        user32.ShowWindow(hwnd, 0)


def _park_chrome(pids):
    """Minimize the clearance window once the page is already usable."""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return
    wanted = set()
    for pid in pids or []:
        try:
            num = int(pid or 0)
        except Exception:
            num = 0
        if num > 0:
            wanted |= _family_pids(num)
    if not wanted:
        return
    user32 = ctypes.windll.user32
    found = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if int(owner.value) not in wanted:
            return True
        found.append(hwnd)
        return True

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    callback = enum_proc(_cb)
    user32.EnumWindows(callback, 0)
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    for hwnd in found:
        user32.ShowWindow(hwnd, 6)


_CLEARANCE_ACTIVE = False
_CLEARANCE_HINT = "会弹出一个 Chrome 窗口。里面如果是勾选或者「请稍候」，就在那个窗口里做完，不要关掉。做完以后窗口里会出现图，这里会自己继续。如果窗口里已经是一排图，不用点。"
_NO_WINDOW_HINT = "验证用的 Chrome 没有留在屏幕上。请再搜一次。不要点「恢复页面」，那个窗口跟这次搜索对不上。"


def clearance_active():
    return bool(_CLEARANCE_ACTIVE)


def _refresh_clearance():
    global _CLEARANCE_ACTIVE
    chrome = _chrome_path()
    if not chrome:
        raise DonmaiBlocked("本机没有找到 Chrome，过不了 Danbooru 现在的 Cloudflare 验证。")
    _kill_profile_chrome()
    time.sleep(0.4)
    _mark_profile_clean()
    port = _free_port()
    os.makedirs(_PROFILE, exist_ok=True)
    url = "https://danbooru.donmai.us/posts?tags=rating:g"
    args = [
        chrome,
        "--user-data-dir=" + _PROFILE,
        "--profile-directory=Default",
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        "--disable-quic",
        "--no-first-run",
        "--no-default-browser-check",
        "--noerrdialogs",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-features=CalculateNativeWinOcclusion",
        "--new-window",
        "--window-position=40,40",
        "--window-size=980,720",
        url,
    ]
    proxy = _proxy_server()
    if proxy:
        args.insert(-1, "--proxy-server=" + proxy)
    print("[DanbooruAnima] Cloudflare 拦住了请求，正在打开 Chrome 让用户通过验证…")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 5
    _CLEARANCE_ACTIVE = True
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=startup)
    time.sleep(0.8)
    holder = {}

    def _run():
        try:
            holder["result"] = asyncio.run(_read_clearance(port, proc.pid, url))
        except Exception as exc:
            holder["error"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    opened = time.time()
    saw = False
    last_scan = 0.0
    cached_pids = set()
    deadline = opened + 90
    ua = ""
    cookies = {}
    try:
        while worker.is_alive() and time.time() < deadline:
            now = time.time()
            scanned = None
            if now - last_scan > 2:
                scanned = _profile_chrome_pids()
                last_scan = now
                if scanned is not None:
                    cached_pids = scanned
            pids = set(cached_pids)
            pids.add(proc.pid)
            if _raise_chrome(pids, steal_focus=not saw):
                saw = True
            if proc.poll() is not None and scanned is not None and not scanned and now > opened + 6:
                holder["gone"] = True
                break
            worker.join(0.6)
        worker.join(2)
        if holder.get("error"):
            raise holder["error"]
        ua, cookies = holder.get("result") or ("", {})
    finally:
        _CLEARANCE_ACTIVE = False
        _close_debug_browser(port)
        time.sleep(0.3)
        _kill_profile_chrome()
        time.sleep(0.3)
        _mark_profile_clean()
    if holder.get("gone") and not cookies.get("cf_clearance"):
        raise DonmaiBlocked(_NO_WINDOW_HINT)
    if not cookies.get("cf_clearance"):
        if not saw:
            raise DonmaiBlocked(_NO_WINDOW_HINT)
        raise DonmaiBlocked(_CLEARANCE_HINT)
    if not ua:
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
    _save_store(ua, cookies, _impersonate_for_ua(ua))
    print("[DanbooruAnima] Cloudflare 验证已通过")


class _BridgeResponse:
    def __init__(self, status, content, content_type):
        self.status_code = int(status or 0)
        self.content = content or b""
        try:
            self.text = self.content.decode("utf-8")
        except Exception:
            self.text = self.content.decode("utf-8", "replace")
        self.headers = {"Content-Type": content_type or ""}

    def json(self):
        return json.loads(self.text or "null")


_BRIDGE = {"proc": None, "port": 0, "gen": 0}
_CONCEAL_STARTED = False
_DIRECT_BLOCKED_UNTIL = 0.0


def _keep_concealed():
    while True:
        time.sleep(1.0)
        try:
            if _CLEARANCE_ACTIVE:
                continue
            proc = _BRIDGE.get("proc")
            if proc is None or proc.poll() is not None:
                continue
            _conceal_chrome([proc.pid])
        except Exception:
            pass


def _start_concealer():
    global _CONCEAL_STARTED
    if _CONCEAL_STARTED:
        return
    _CONCEAL_STARTED = True
    threading.Thread(target=_keep_concealed, daemon=True).start()


def _debug_open(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%s/json/version" % int(port), timeout=1) as resp:
            return getattr(resp, "status", 200) == 200
    except Exception:
        return False


def _with_query(url, params):
    if not params:
        return url
    joiner = "&" if "?" in url else "?"
    return url + joiner + urlencode(params, doseq=True)


def _ensure_bridge():
    proc = _BRIDGE.get("proc")
    port = int(_BRIDGE.get("port") or 0)
    if proc is not None and proc.poll() is None and port and _debug_open(port):
        return port
    _kill_profile_chrome()
    time.sleep(0.4)
    _mark_profile_clean()
    chrome = _chrome_path()
    if not chrome:
        raise DonmaiBlocked("本机没有找到 Chrome，过不了 Danbooru 现在的 Cloudflare 验证。")
    port = _free_port()
    os.makedirs(_PROFILE, exist_ok=True)
    args = [
        chrome,
        "--user-data-dir=" + _PROFILE,
        "--profile-directory=Default",
        "--remote-debugging-port=%s" % port,
        "--remote-allow-origins=*",
        "--disable-quic",
        "--no-first-run",
        "--no-default-browser-check",
        "--noerrdialogs",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-features=CalculateNativeWinOcclusion",
        "--new-window",
        "--window-position=-32000,-32000",
        "--window-size=980,720",
        "https://danbooru.donmai.us/posts?tags=rating:g",
    ]
    proxy = _proxy_server()
    if proxy:
        args.insert(-1, "--proxy-server=" + proxy)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=startup)
    deadline = time.time() + 20
    while time.time() < deadline:
        if _debug_open(port):
            _BRIDGE["proc"] = proc
            _BRIDGE["port"] = port
            _start_concealer()
            for _ in range(8):
                _conceal_chrome([proc.pid])
                time.sleep(0.15)
            return port
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    raise DonmaiBlocked(_NO_WINDOW_HINT)


async def _bridge_call(port, method, url, headers, body, timeout):
    import aiohttp

    global _CLEARANCE_ACTIVE
    deadline = time.time() + max(int(timeout or 30), 20)
    async with aiohttp.ClientSession() as sess:
        page = None
        while time.time() < deadline and page is None:
            try:
                async with sess.get("http://127.0.0.1:%s/json/list" % port, timeout=2) as resp:
                    pages = await resp.json()
                page = next((p for p in pages if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
            except Exception:
                page = None
            if page is None:
                await asyncio.sleep(0.25)
        if not page:
            return {"fail": "nowindow"}
        async with sess.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=16 * 1024 * 1024) as ws:
            state_expr = (
                "(() => {"
                "var title = document.title || '';"
                "var text = (document.body && document.body.innerText || '').slice(0, 240);"
                "var href = location.href || '';"
                "var blob = title + ' ' + text + ' ' + href;"
                "var challenge = /just a moment/i.test(blob) || blob.indexOf('请稍候') >= 0 || href.indexOf('cdn-cgi/challenge') >= 0;"
                "var ready = href.indexOf('donmai.us') >= 0 && !challenge && text.length > 20;"
                "return {challenge: challenge, ready: ready};"
                "})()"
            )
            job = json.dumps({"url": url, "method": method or "GET", "headers": headers or {}, "body": body or ""}, ensure_ascii=False)
            fetch_expr = (
                "(async () => {"
                "const job = @@JOB@@;"
                "const opt = {method: job.method, credentials: 'include', redirect: 'error', headers: job.headers};"
                "if (job.body) opt.body = job.body;"
                "const r = await fetch(job.url, opt);"
                "const t = await r.text();"
                "return {status: r.status, ctype: r.headers.get('content-type') || '', text: t};"
                "})()"
            ).replace("@@JOB@@", job)
            msg_id = 10
            saw_challenge = False
            while time.time() < deadline:
                msg_id += 1
                state_msg = await _cdp(ws, msg_id, "Runtime.evaluate", {"expression": state_expr, "returnByValue": True})
                state = ((state_msg.get("result") or {}).get("result") or {}).get("value") or {}
                if state.get("challenge"):
                    saw_challenge = True
                    _CLEARANCE_ACTIVE = True
                    _raise_chrome([(_BRIDGE.get("proc").pid if _BRIDGE.get("proc") is not None else 0)], steal_focus=True)
                    await asyncio.sleep(0.6)
                    continue
                if not state.get("ready"):
                    await asyncio.sleep(0.3)
                    continue
                _CLEARANCE_ACTIVE = False
                _conceal_chrome([(_BRIDGE.get("proc").pid if _BRIDGE.get("proc") is not None else 0)])
                msg_id += 1
                fetched = await _cdp(ws, msg_id, "Runtime.evaluate", {"expression": fetch_expr, "awaitPromise": True, "returnByValue": True})
                value = ((fetched.get("result") or {}).get("result") or {}).get("value")
                if not isinstance(value, dict):
                    await asyncio.sleep(0.4)
                    continue
                text = value.get("text") or ""
                if int(value.get("status") or 0) == 403 and _is_challenge_text(text):
                    saw_challenge = True
                    _CLEARANCE_ACTIVE = True
                    _raise_chrome([(_BRIDGE.get("proc").pid if _BRIDGE.get("proc") is not None else 0)], steal_focus=True)
                    await asyncio.sleep(0.6)
                    continue
                return value
            return {"fail": "challenge" if saw_challenge else "nowindow"}


def _is_challenge_text(text):
    sample = (text or "")[:2500].lower()
    return "just a moment" in sample or "请稍候" in sample or "cdn-cgi/challenge" in sample or "turnstile" in sample


def _browser_request(method, url, params, timeout, data, auth):
    global _CLEARANCE_ACTIVE
    port = _ensure_bridge()
    headers = {
        "Accept": "application/json,image/avif,image/webp,image/*,*/*;q=0.8",
        "Referer": "https://danbooru.donmai.us/",
    }
    auth_header = _auth_for(url, auth)
    if auth_header:
        headers["Authorization"] = auth_header
    body = ""
    if data is not None:
        if isinstance(data, dict):
            body = urlencode(data, doseq=True)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif isinstance(data, bytes):
            body = data.decode("utf-8", "replace")
        else:
            body = str(data)
    try:
        result = asyncio.run(_bridge_call(port, method, _with_query(url, params), headers, body, timeout))
    finally:
        _CLEARANCE_ACTIVE = False
    if not isinstance(result, dict) or result.get("fail"):
        if result and result.get("fail") == "challenge":
            raise DonmaiBlocked(_CLEARANCE_HINT)
        raise DonmaiBlocked(_NO_WINDOW_HINT)
    text = result.get("text") or ""
    return _BridgeResponse(result.get("status") or 0, text.encode("utf-8"), result.get("ctype") or "")


def _page_can_fetch(url):
    """页面里的 fetch 只能读 danbooru.donmai.us 的接口。

    cdn.donmai.us 的图被浏览器跨域拦住。帖子接口一旦被拦，
    后面 10 分钟的请求都会改走这个页面。缩略图若也走这条路，
    每张图都占着同一把锁空转到超时，画廊就只剩占位符。
    """
    host = (urlparse(url).hostname or "").lower()
    if host == "cdn.donmai.us" or host.startswith("cdn."):
        return False
    path = (urlparse(url).path or "").lower()
    return not path.endswith((
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".mp4", ".webm", ".zip",
    ))


def get(url, params=None, timeout=30, method="GET", data=None, auth=None, auth_fallback=True):
    """GET/POST a donmai.us URL. A challenged API call is fetched inside Chrome.

    auth 为 (登录名, API Key) 时用这对凭据；为 None 时读 settings.json。
    凭据被 D 站拒绝（401）时，搜索仍退回匿名，避免填错把画廊打空。
    """
    host = (urlparse(url).hostname or "").lower()
    from .security_policy import require_https
    require_https(url, ("donmai.us",))

    def _fetch(auth_value):
        global _DIRECT_BLOCKED_UNTIL
        # Official authenticated JSON API, without browser impersonation or
        # challenge automation. Credentials are sent only to the exact API host.
        if host == "danbooru.donmai.us" and urlparse(url).path.endswith(".json"):
            from .config import load_settings
            settings = load_settings()
            user_id = str(settings.get("danbooru_user_id", "")).strip()
            header = _auth_for(url, auth_value)
            if header:
                if not user_id.isascii() or not user_id.isdigit() or int(user_id) <= 0:
                    raise DonmaiBlocked("Danbooru User ID is required for authenticated API access.")
                import requests
                seconds = timeout[-1] if isinstance(timeout, (tuple, list)) else timeout
                response = requests.request(
                    method or "GET", url, params=params, data=data,
                    headers={"Authorization": header, "User-Agent":
                             "ComfyUI-Anima-Prompt/1.0 (user #" + user_id + ")",
                             "Accept": "application/json"},
                    proxies=_proxies() or None, timeout=seconds or 30,
                    allow_redirects=False,
                )
                if _is_challenge(response):
                    raise DonmaiBlocked("Danbooru rejected the authenticated API request (Cloudflare challenge).")
                return response
        if not _page_can_fetch(url):
            try:
                return _raw(method, url, params, timeout, data, auth_value)
            except ImportError as exc:
                raise DonmaiBlocked("缺少 curl_cffi，没法带着浏览器指纹访问 Danbooru。") from exc
        if time.monotonic() < _DIRECT_BLOCKED_UNTIL:
            with _LOCK:
                return _browser_request(method, url, params, timeout, data, auth_value)
        try:
            resp = _raw(method, url, params, timeout, data, auth_value)
        except ImportError as exc:
            raise DonmaiBlocked("缺少 curl_cffi，没法带着浏览器指纹访问 Danbooru。") from exc
        if not _is_challenge(resp):
            return resp
        _DIRECT_BLOCKED_UNTIL = time.monotonic() + 600
        with _LOCK:
            return _browser_request(method, url, params, timeout, data, auth_value)

    resp = _fetch(auth)
    if auth_fallback and getattr(resp, "status_code", 0) == 401 and _auth_for(url, auth) and not (host == "danbooru.donmai.us" and urlparse(url).path.endswith(".json")):
        resp = _fetch(("", ""))
    return resp
