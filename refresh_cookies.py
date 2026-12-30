#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""refresh_cookies.py — 把 Chrome 里已登录的小红书 Cookie 同步给 xhs CLI。

背景：xhs CLI 自带的 Chrome/Edge 提取在 Windows 上会报
"This operation requires admin."，而 `xhs login --qrcode` 需要再扫一次码。
本脚本改走本机已连接的 Kimi WebBridge：在一个属于本任务的标签页里调用
CDP `Network.getCookies`，只取 xiaohongshu.com 的 Cookie，然后写入
`~/.xiaohongshu-cli/cookies.json`（xhs CLI 自己的配置位置和格式）。

原则：
  * 只读取，不打印任何 Cookie 值；输出里只有名字、数量和登录校验结果。
  * 只请求 xiaohongshu.com 的 Cookie（不是全站 Cookie 转储）。
  * 不新建浏览器进程；复用 WebBridge 会话里已有的 xhs 标签页，没有才新开。
  * 不关闭标签页（Kimi WebBridge 约定：关闭标签页由用户决定）。

用法：
    python refresh_cookies.py            # 刷新并校验
    python refresh_cookies.py --dry-run  # 只检查，不写文件

前提：Kimi WebBridge daemon 在跑、Chrome 扩展已连接、Chrome 里已登录小红书
（能打开 https://www.xiaohongshu.com/explore 且看到自己的账号）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from xhs_collect import find_xhs_bin

DEFAULT_SESSION = "xhs-cli-recon"
DEFAULT_GROUP_TITLE = "xhs CLI 调研"
EXPLORE_URL = "https://www.xiaohongshu.com/explore"
COOKIE_URLS = [
    "https://www.xiaohongshu.com/",
    "https://www.xiaohongshu.com/explore",
    "https://www.xiaohongshu.com/user/profile",
]
CONFIG_DIR = ".xiaohongshu-cli"
COOKIE_FILE = "cookies.json"


class RefreshError(RuntimeError):
    """给用户看的失败原因（不含任何 Cookie 值）。"""


def cookie_path() -> Path:
    """与 xhs_cli.cookies.get_cookie_path() 一致：~/.xiaohongshu-cli/cookies.json。"""
    return Path.home() / CONFIG_DIR / COOKIE_FILE


class WebBridge:
    def __init__(self, daemon: str, session: str, timeout: float):
        self.daemon = daemon.rstrip("/")
        self.session = session
        self.timeout = timeout
        parsed = urllib.parse.urlparse(self.daemon)
        # daemon 只在本机监听；显式禁用代理，避免系统代理把 127.0.0.1 请求带走。
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RefreshError(f"--daemon 不是合法地址：{daemon!r}")

    def _get(self, path: str, timeout: float = 15) -> Any:
        req = urllib.request.Request(self.daemon + path, method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raise RefreshError(f"Kimi WebBridge 返回 HTTP {e.code}（{path}）")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RefreshError(
                f"连不上 Kimi WebBridge（{self.daemon}）：{getattr(e, 'reason', e)}\n"
                "  请确认 Kimi WebBridge 正在运行，并且 Chrome 里的 Kimi 扩展已连接。"
            )
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            raise RefreshError(f"Kimi WebBridge 在 {path} 返回的不是 JSON")

    def command(self, action: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {"action": action, "args": args or {}, "session": self.session}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.daemon + "/command",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raise RefreshError(f"Kimi WebBridge 返回 HTTP {e.code}（action={action}）")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RefreshError(f"调用 Kimi WebBridge 失败（action={action}）：{getattr(e, 'reason', e)}")
        try:
            envelope = json.loads(body)
        except json.JSONDecodeError:
            raise RefreshError(f"Kimi WebBridge 的 {action} 响应不是 JSON")
        if not isinstance(envelope, dict):
            raise RefreshError(f"Kimi WebBridge 的 {action} 响应格式异常")
        if not envelope.get("ok"):
            err = envelope.get("error") or {}
            code = err.get("code") or "error"
            msg = str(err.get("message") or "").strip()
            raise RefreshError(f"WebBridge {action} 失败 [{code}]：{msg[:300]}")
        data_obj = envelope.get("data")
        return data_obj if isinstance(data_obj, dict) else {}

    def ensure_xhs_tab(self) -> str:
        """让会话当前标签页落在小红书：优先复用会话里已有的 xhs 标签，否则新开。"""
        tabs_data = self.command("list_tabs")
        tabs = tabs_data.get("tabs") or []
        xhs_tab: dict[str, Any] | None = None
        for t in tabs:
            if not isinstance(t, dict):
                continue
            url = str(t.get("url") or "")
            host = urllib.parse.urlparse(url).hostname or ""
            if host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com"):
                xhs_tab = t
                break
        if xhs_tab is not None:
            try:
                self.command("find_tab", {"url": str(xhs_tab.get("url") or EXPLORE_URL)})
                return f"复用已有标签页（tabId={xhs_tab.get('tabId')}）"
            except RefreshError:
                pass  # 选不中旧标签就新开一个
        result = self.command(
            "navigate",
            {"url": EXPLORE_URL, "newTab": True, "group_title": DEFAULT_GROUP_TITLE},
        )
        return f"已打开小红书标签页（tabId={result.get('tabId')}，分组「{DEFAULT_GROUP_TITLE}」）"

    def fetch_xhs_cookies(self) -> list[dict[str, Any]]:
        data = self.command(
            "cdp",
            {"method": "Network.getCookies", "params": {"urls": COOKIE_URLS}},
        )
        cookies = data.get("cookies")
        if cookies is None and isinstance(data.get("result"), dict):
            cookies = data["result"].get("cookies")
        if not isinstance(cookies, list):
            raise RefreshError("CDP Network.getCookies 的响应里没有 cookies 数组")
        return [c for c in cookies if isinstance(c, dict)]


def pick_xhs_cookies(raw: list[dict[str, Any]]) -> dict[str, str]:
    """只保留 xiaohongshu.com 域的 Cookie；同名时优先父域 .xiaohongshu.com。"""
    def domain_rank(domain: str) -> int:
        d = domain.lstrip(".").lower()
        if d == "xiaohongshu.com":
            return 3 if domain.startswith(".") else 2
        if d == "www.xiaohongshu.com":
            return 1
        return 0

    chosen: dict[str, tuple[int, str]] = {}
    for c in raw:
        name = str(c.get("name") or "")
        value = c.get("value")
        domain = str(c.get("domain") or "").lstrip(".").lower()
        if not name or not isinstance(value, str) or not value:
            continue
        if not (domain == "xiaohongshu.com" or domain.endswith(".xiaohongshu.com")):
            continue
        rank = domain_rank(str(c.get("domain") or ""))
        if name not in chosen or rank > chosen[name][0]:
            chosen[name] = (rank, value)
    return {name: chosen[name][1] for name in sorted(chosen)}


def save_cookies(cookies: dict[str, str]) -> Path:
    """原子写入与 xhs CLI 相同的格式：{...cookie name:value, "saved_at": epoch}。"""
    path = cookie_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {**cookies, "saved_at": time.time()}
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def verify_login(xhs_bin: str) -> tuple[bool, str]:
    """用 xhs status 校验刚写入的 Cookie。返回 (是否登录, 说明)。"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            [xhs_bin, "status", "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=90, env=env,
        )
    except Exception as e:  # noqa: BLE001 - 校验失败不应让刚写好的 Cookie 丢失
        return False, f"运行 xhs status 失败：{type(e).__name__}: {str(e)[:200]}"
    out = (proc.stdout or "").strip()
    start = out.find("{")
    if start == -1:
        return False, f"xhs status 没有返回 JSON（exit {proc.returncode}）"
    try:
        payload = json.loads(out[start:])
    except json.JSONDecodeError:
        return False, "xhs status 的 JSON 无法解析"
    data = payload.get("data") or {}
    if not payload.get("ok") or not data.get("authenticated"):
        err = payload.get("error") or {}
        if isinstance(err, dict) and err:
            return False, f"{err.get('code', 'error')}: {str(err.get('message') or '')[:200]}"
        return False, "xhs status 显示未登录"
    user = data.get("user") or {}
    name = str(user.get("nickname") or user.get("name") or "")
    red_id = str(user.get("red_id") or user.get("username") or "")
    uid = str(user.get("id") or "")
    who = name + (f"（{red_id}）" if red_id else "")
    return True, f"{who} · id {uid} · guest={bool(user.get('guest'))}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="refresh_cookies.py",
        description="通过 Kimi WebBridge 把 Chrome 里已登录的小红书 Cookie 同步给 xhs CLI。",
    )
    p.add_argument("--dry-run", action="store_true", help="只读取并显示结果，不写入 cookies.json，也不校验")
    p.add_argument("--daemon", default=os.environ.get("WEBBRIDGE_URL", "http://127.0.0.1:10086"),
                   help="Kimi WebBridge 地址（默认 http://127.0.0.1:10086）")
    p.add_argument("--session", default=DEFAULT_SESSION,
                   help=f"WebBridge 会话名（默认 {DEFAULT_SESSION}，同一任务复用一个会话/标签分组）")
    p.add_argument("--timeout", type=float, default=90.0, help="单次 WebBridge 命令超时秒数（默认 90）")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)

    try:
        wb = WebBridge(args.daemon, args.session, args.timeout)
        status = wb._get("/status")
        if not status.get("running"):
            raise RefreshError("Kimi WebBridge daemon 没有在运行（/status running=false）")
        if not status.get("extension_connected"):
            raise RefreshError(
                "Kimi WebBridge 已运行，但 Chrome 扩展未连接。\n"
                "  请打开 Chrome，确认 Kimi WebBridge 扩展已启用并连接后再试。"
            )
        print(f"WebBridge：daemon {status.get('version', '?')}，扩展 {status.get('extension_version', '?')} 已连接")

        print(wb.ensure_xhs_tab())

        cookies: dict[str, str] = {}
        for attempt in range(1, 7):
            raw = wb.fetch_xhs_cookies()
            cookies = pick_xhs_cookies(raw)
            if cookies.get("a1"):
                break
            if attempt < 6:
                time.sleep(2.0)

        if not cookies.get("a1"):
            raise RefreshError(
                "浏览器里没有找到小红书的 a1 Cookie，说明这个 Chrome 还没登录小红书。\n"
                "  请在 Chrome 打开 https://www.xiaohongshu.com/explore 并登录，然后重新运行本脚本。\n"
                "  （未写入任何文件）"
            )

        print(f"读到 {len(cookies)} 个 xiaohongshu.com Cookie：{', '.join(cookies)}")
        if not cookies.get("web_session"):
            print("  注意：没有 web_session，可能只是游客态；下面会用 xhs status 再校验。")

        if args.dry_run:
            print("dry-run：没有写入文件。")
            return 0

        path = save_cookies(cookies)
        saved_at = datetime.fromtimestamp(time.time()).strftime("%Y-%m-%d %H:%M:%S")
        print(f"已写入 {path}（{len(cookies)} 个 Cookie，saved_at={saved_at}，权限 0600）")

        try:
            xhs_bin = find_xhs_bin()
        except SystemExit as e:
            print(str(e), file=sys.stderr)
            print("Cookie 已保存，但找不到 xhs 可执行文件，无法校验登录。")
            return 2
        ok, detail = verify_login(xhs_bin)
        if ok:
            print(f"xhs 登录校验：通过 — {detail}")
            return 0
        print(f"xhs 登录校验：未通过 — {detail}", file=sys.stderr)
        print("  可能是 Chrome 里的小红书登录已过期。请重新登录后再运行本脚本。", file=sys.stderr)
        return 2

    except RefreshError as e:
        print(f"刷新失败：{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
