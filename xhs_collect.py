#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xhs_collect.py — 用 jackwener/xiaohongshu-cli 只读采集小红书笔记。

做三件事：
  1. 按关键词搜索（可多关键词、多页）；
  2. 对每条不重复的笔记读取详情（标题、正文、作者、互动数等）；
  3. 可选抓取评论（首页 / CLI --all 最多 20 页）。

只调用 `xhs search / read / comments` 三个只读命令，不点赞、不评论、不发帖。
依赖：本机已安装 jackwener/xiaohongshu-cli 并已登录（xhs status 为 ok:true）。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

CST = timezone(timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent
COMMENT_MODE_RANK = {"none": 0, "top": 1, "all": 2}
FATAL_CODES = {"not_authenticated", "verification_required", "ip_blocked", "signature_error"}

NOTES_CSV_FIELDS = [
    "note_id", "title", "desc", "note_type", "author_id", "author_name",
    "liked_count", "collected_count", "comment_count", "share_count",
    "publish_date", "publish_time_ms", "ip_location", "tags", "image_count",
    "url", "xsec_token", "keywords", "detail_fetched", "comments_fetched",
    "first_seen_at", "last_updated_at",
]
COMMENTS_CSV_FIELDS = [
    "comment_id", "note_id", "root_comment_id", "parent_comment_id",
    "reply_to_comment_id", "is_reply", "content", "like_count",
    "sub_comment_count", "sub_comment_has_more", "ip_location",
    "create_time_ms", "create_time_iso", "author_id", "author_name", "fetched_at",
]


class XhsCallError(RuntimeError):
    """xhs CLI 返回 ok:false、超时或输出不是 JSON。"""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def now_local() -> datetime:
    return datetime.now(CST)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_local()).isoformat(timespec="seconds")


def ms_to_iso(value: Any) -> str:
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    try:
        return datetime.fromtimestamp(n / 1000, CST).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


def slugify(text: str, max_len: int = 32) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(text), flags=re.UNICODE)
    s = s.strip("-_")[:max_len].strip("-_")
    return s or "keyword"


def find_xhs_bin() -> str:
    candidates: list[str] = []
    from_env = os.environ.get("XHS_BIN")
    if from_env:
        candidates.append(from_env)
    found = shutil.which("xhs")
    if found:
        candidates.append(found)
    home = Path.home()
    if os.name == "nt":
        candidates.append(str(home / ".local" / "bin" / "xhs.exe"))
        found_exe = shutil.which("xhs.exe")
        if found_exe:
            candidates.append(found_exe)
    else:
        candidates.append(str(home / ".local" / "bin" / "xhs"))
    for c in candidates:
        if c and Path(c).expanduser().is_file():
            return str(Path(c).expanduser())
    raise SystemExit(
        "找不到 xhs 可执行文件。请先运行 `uv tool install xiaohongshu-cli`，"
        "或把环境变量 XHS_BIN 设为 xhs 的完整路径。"
    )


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _csv_safe(value: Any) -> str:
    """转成 CSV 单元格，并避免被 Excel 当作公式执行（CSV 注入）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set)):
        value = "; ".join(str(x) for x in value)
    s = str(value)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        s = "'" + s
    return s


def _write_csv(path: Path, fields: list[str], rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({k: _csv_safe(row.get(k)) for k in fields})
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# 调用 xhs
# ---------------------------------------------------------------------------

def call_xhs_once(xhs_bin: str, argv: list[str], timeout: float) -> dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            [xhs_bin, *argv, "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired:
        raise XhsCallError("timeout", f"xhs 调用超时（{timeout:.0f}s）: {' '.join(argv)}")

    stdout = (proc.stdout or "").strip()
    start = stdout.find("{")
    if start == -1:
        tail = (proc.stderr or "").strip().replace("\n", " ")[:300]
        raise XhsCallError("bad_output", f"xhs 没有输出 JSON（exit {proc.returncode}）: {stdout[:200]!r} {tail}")
    try:
        payload = json.loads(stdout[start:])
    except json.JSONDecodeError as e:
        raise XhsCallError("bad_output", f"xhs 输出无法解析为 JSON: {e}; 开头={stdout[:200]!r}")
    if not isinstance(payload, dict):
        raise XhsCallError("bad_output", "xhs 输出不是 JSON 对象")

    if not payload.get("ok"):
        err = payload.get("error") or {}
        code = str(err.get("code") or "error")
        message = str(err.get("message") or "").strip()
        raise XhsCallError(code, message)
    return payload


def call_with_retry(xhs_bin: str, argv: list[str], *, retries: int, delay: float, timeout: float = 180) -> dict[str, Any]:
    attempt = 0
    while True:
        try:
            return call_xhs_once(xhs_bin, argv, timeout)
        except XhsCallError as e:
            if e.code in FATAL_CODES or attempt >= retries:
                raise
            wait = max(delay, 2.0) * (attempt + 1)
            print(f"  ! {e.code}: {e.message[:180]} -> {wait:.1f}s 后重试", file=sys.stderr)
            time.sleep(wait)
            attempt += 1


# ---------------------------------------------------------------------------
# 数据归一化
# ---------------------------------------------------------------------------

def note_url(note_id: str, xsec_token: str) -> str:
    base = f"https://www.xiaohongshu.com/explore/{note_id}"
    if xsec_token:
        return f"{base}?xsec_token={quote(xsec_token, safe='=')}&xsec_source=pc_search"
    return base


def _first(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        v = d.get(k)
        if v is not None and v != "":
            return v
    return ""


def _publish_text(card: dict[str, Any]) -> str:
    for tag in card.get("corner_tag_info") or []:
        if isinstance(tag, dict) and tag.get("type") == "publish_time":
            return str(tag.get("text") or "")
    return ""


def _initial_note(note_id: str, ts: str) -> dict[str, Any]:
    return {
        "note_id": note_id,
        "xsec_token": "",
        "title": "",
        "desc": "",
        "note_type": "",
        "author_id": "",
        "author_name": "",
        "liked_count": "",
        "collected_count": "",
        "comment_count": "",
        "share_count": "",
        "publish_date": "",
        "publish_time_ms": "",
        "ip_location": "",
        "tags": [],
        "image_count": 0,
        "url": note_url(note_id, ""),
        "keywords": [],
        "detail_fetched": False,
        "comments_fetched": "none",
        "first_seen_at": ts,
        "last_updated_at": ts,
    }


def note_from_search(item: dict[str, Any], keyword: str, ts: str) -> dict[str, Any]:
    card = item.get("note_card") or {}
    note_id = str(item.get("id") or card.get("note_id") or "")
    rec = _initial_note(note_id, ts)
    user = card.get("user") or {}
    interact = card.get("interact_info") or {}
    token = str(item.get("xsec_token") or "")
    rec.update({
        "xsec_token": token,
        "title": str(card.get("display_title") or card.get("title") or ""),
        "note_type": str(card.get("type") or ""),
        "author_id": str(user.get("user_id") or ""),
        "author_name": str(user.get("nickname") or user.get("nick_name") or ""),
        "liked_count": str(_first(interact, "liked_count")),
        "collected_count": str(_first(interact, "collected_count")),
        "comment_count": str(_first(interact, "comment_count")),
        "share_count": str(_first(interact, "shared_count", "share_count")),
        "publish_date": _publish_text(card),
        "image_count": len(card.get("image_list") or []),
        "url": note_url(note_id, token),
        "keywords": [keyword],
    })
    return rec


def merge_search(rec: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    if rec is None:
        return incoming
    # search 里没有正文：只更新 search 能提供的字段，不覆盖 detail 的 desc/tags 等。
    for k in (
        "xsec_token", "title", "note_type", "author_id", "author_name",
        "liked_count", "collected_count", "comment_count", "share_count",
        "publish_date", "url",
    ):
        v = incoming.get(k)
        if v:
            rec[k] = v
    if incoming.get("image_count"):
        rec["image_count"] = incoming["image_count"]
    for kw in incoming.get("keywords") or []:
        if kw not in rec.setdefault("keywords", []):
            rec["keywords"].append(kw)
    rec["last_updated_at"] = incoming.get("last_updated_at") or rec.get("last_updated_at") or ""
    return rec


def merge_detail(rec: dict[str, Any], card: dict[str, Any], ts: str) -> dict[str, Any]:
    rec["title"] = str(card.get("title") or rec.get("title") or "")
    rec["desc"] = str(card.get("desc") or "")
    rec["note_type"] = str(card.get("type") or rec.get("note_type") or "")

    user = card.get("user") or {}
    if user.get("user_id"):
        rec["author_id"] = str(user.get("user_id"))
    if user.get("nickname") or user.get("nick_name"):
        rec["author_name"] = str(user.get("nickname") or user.get("nick_name"))

    interact = card.get("interact_info") or {}
    # 搜索结果是精确数字；详情里常是“10万+”这类约数，所以仅在缺失时用详情值。
    for field, detail_keys in (
        ("liked_count", ("liked_count",)),
        ("collected_count", ("collected_count",)),
        ("comment_count", ("comment_count",)),
        ("share_count", ("share_count", "shared_count")),
    ):
        if not rec.get(field):
            v = _first(interact, *detail_keys)
            if v != "":
                rec[field] = str(v)

    raw_time = card.get("time")
    if raw_time is not None and str(raw_time).strip() != "":
        try:
            ms = int(float(raw_time))
            rec["publish_time_ms"] = ms
            date_str = datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d")
            if not rec.get("publish_date") or len(str(rec.get("publish_date"))) != 10:
                rec["publish_date"] = date_str
        except (TypeError, ValueError, OverflowError, OSError):
            pass

    rec["ip_location"] = str(card.get("ip_location") or rec.get("ip_location") or "")
    tags = []
    for t in card.get("tag_list") or []:
        if isinstance(t, dict) and t.get("name"):
            name = str(t["name"])
            if name not in tags:
                tags.append(name)
    rec["tags"] = tags

    images = card.get("image_list")
    if isinstance(images, list):
        rec["image_count"] = len(images)

    rec["detail_fetched"] = True
    rec["last_updated_at"] = ts
    return rec


def extract_detail_card(raw: dict[str, Any], note_id: str) -> dict[str, Any]:
    items = (raw.get("data") or {}).get("items") or []
    for item in items:
        if not isinstance(item, dict):
            continue
        card = item.get("note_card") or {}
        if str(item.get("id") or card.get("note_id") or "") == note_id and card:
            return card
    for item in items:
        if isinstance(item, dict) and item.get("note_card"):
            return item["note_card"]
    raise XhsCallError("empty_detail", f"read 返回里没有 note_card（note_id={note_id}）")


def _normalize_comment(c: dict[str, Any], note_id: str, ts: str, *, parent_id: str = "", root_id: str = "") -> dict[str, Any]:
    cid = str(c.get("id") or "")
    user = c.get("user_info") or {}
    target = c.get("target_comment") or {}
    if not isinstance(target, dict):
        target = {}
    raw_time = c.get("create_time")
    try:
        create_ms: Any = int(float(raw_time)) if raw_time not in (None, "") else ""
    except (TypeError, ValueError):
        create_ms = ""
    return {
        "comment_id": cid,
        "note_id": str(c.get("note_id") or note_id),
        "root_comment_id": root_id or (parent_id if parent_id else cid),
        "parent_comment_id": parent_id,
        "reply_to_comment_id": str(target.get("id") or ""),
        "is_reply": bool(parent_id),
        "content": str(c.get("content") or ""),
        "like_count": str(c.get("like_count") or ""),
        "sub_comment_count": str(c.get("sub_comment_count") or ""),
        "sub_comment_has_more": bool(c.get("sub_comment_has_more")),
        "ip_location": str(c.get("ip_location") or ""),
        "create_time_ms": create_ms,
        "create_time_iso": ms_to_iso(create_ms),
        "author_id": str(user.get("user_id") or ""),
        "author_name": str(user.get("nickname") or user.get("nick_name") or ""),
        "fetched_at": ts,
    }


def flatten_comments(data: dict[str, Any], note_id: str, ts: str) -> list[dict[str, Any]]:
    """把 comments 响应里的楼中楼 sub_comments 展开成同构的一行一条。"""
    out: list[dict[str, Any]] = []
    for c in data.get("comments") or []:
        if not isinstance(c, dict):
            continue
        top = _normalize_comment(c, note_id, ts)
        if top["comment_id"]:
            out.append(top)
        for sub in c.get("sub_comments") or []:
            if not isinstance(sub, dict):
                continue
            row = _normalize_comment(sub, note_id, ts, parent_id=top["comment_id"], root_id=top["comment_id"])
            if row["comment_id"]:
                out.append(row)
    return out


def merge_comment(store: dict[str, dict[str, Any]], incoming: dict[str, Any]) -> bool:
    """插入/更新一条评论；返回是否为新增。"""
    cid = incoming["comment_id"]
    existing = store.get(cid)
    if existing is None:
        store[cid] = incoming
        return True
    # 以已有的楼层关系为准（同一条回复可能在别的分页里重复出现），更新可能变化的字段。
    for k in ("content", "like_count", "sub_comment_count", "sub_comment_has_more", "ip_location", "fetched_at"):
        if incoming.get(k) not in (None, ""):
            existing[k] = incoming[k]
    return False


class Store:
    """累计数据集：notes.jsonl / comments.jsonl + CSV 快照，按 id 去重。"""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.notes: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, dict[str, Any]] = {}
        self.load_warnings: list[str] = []

    def load(self) -> None:
        for fname, target, key in (
            ("notes.jsonl", self.notes, "note_id"),
            ("comments.jsonl", self.comments, "comment_id"),
        ):
            path = self.out_dir / fname
            if not path.exists():
                continue
            with open(path, "r", encoding="utf-8") as f:
                for ln, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        self.load_warnings.append(f"{fname}:{ln} 不是合法 JSON，已跳过")
                        continue
                    if isinstance(row, dict) and row.get(key):
                        target[str(row[key])] = row

    def save(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        _write_jsonl(self.out_dir / "notes.jsonl", self.notes.values())
        _write_jsonl(self.out_dir / "comments.jsonl", self.comments.values())
        _write_csv(self.out_dir / "notes.csv", NOTES_CSV_FIELDS, self.notes.values())
        _write_csv(self.out_dir / "comments.csv", COMMENTS_CSV_FIELDS, self.comments.values())


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xhs_collect.py",
        description="用 xhs CLI 只读采集小红书笔记：搜索 -> 详情 -> 评论，落成 JSONL/CSV。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python xhs_collect.py \"AI工具\" --pages 2 --sort popular --comments top\n"
            "  python xhs_collect.py \"副业\" \"效率工具\" --pages 1 --max-notes 20 --comments all --delay 3\n"
        ),
    )
    p.add_argument("keywords", nargs="+", help="一个或多个搜索关键词")
    p.add_argument("--pages", type=int, default=1, help="每个关键词翻几页搜索结果（默认 1）")
    p.add_argument("--sort", choices=["general", "popular", "latest"], default="general", help="搜索排序（默认 general）")
    p.add_argument("--type", dest="note_type", choices=["all", "video", "image"], default="all", help="笔记类型过滤（默认 all）")
    p.add_argument("--max-notes", type=int, default=0, help="本轮最多纳入多少条不重复笔记；0=不限（默认 0）")
    p.add_argument("--no-detail", action="store_true", help="只采搜索结果，不调用 read")
    p.add_argument("--comments", choices=["none", "top", "all"], default="none",
                   help="评论抓取：none=不抓；top=首页（约 10 条 + 少量楼中楼）；all=CLI --all，最多 20 页")
    p.add_argument("--refresh", action="store_true", help="忽略已采标记，重新拉取详情和评论")
    p.add_argument("--delay", type=float, default=2.0, help="每次 API 调用后的等待秒数（默认 2，建议 >=2）")
    p.add_argument("--retries", type=int, default=1, help="非致命错误重试次数（默认 1）")
    p.add_argument("--out", default=str(SCRIPT_DIR / "data"), help="数据目录（默认 脚本目录/data）")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = build_parser().parse_args(argv)
    if args.pages < 1:
        raise SystemExit("--pages 必须 >= 1")
    if args.max_notes < 0:
        raise SystemExit("--max-notes 必须 >= 0")
    if args.delay < 0:
        raise SystemExit("--delay 必须 >= 0")
    if args.retries < 0:
        raise SystemExit("--retries 必须 >= 0")

    xhs_bin = find_xhs_bin()
    out_dir = Path(args.out).expanduser().resolve()
    started = now_local()
    started_ts = iso(started)
    run_id = started.strftime("%Y%m%d-%H%M%S") + "-" + slugify(args.keywords[0])
    runs_root = out_dir / "runs"
    run_dir = runs_root / run_id
    n = 1
    while run_dir.exists():
        n += 1
        run_dir = runs_root / f"{run_id}-{n}"
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    store = Store(out_dir)
    store.load()
    for w in store.load_warnings:
        print(f"  ! {w}", file=sys.stderr)

    failures: list[dict[str, Any]] = []
    fatal: dict[str, Any] | None = None
    counters = {
        "search_calls": 0, "search_items": 0, "detail_fetched": 0,
        "detail_skipped": 0, "comments_fetched_notes": 0,
        "comments_skipped": 0, "comments_added": 0,
    }
    touched_notes: set[str] = set()
    touched_comments: set[str] = set()
    found_in_run: dict[str, str] = {}  # note_id -> 最新 xsec_token
    status = "ok"
    started_monotonic = time.monotonic()

    def record_failure(stage: str, exc: XhsCallError, **context: Any) -> None:
        item: dict[str, Any] = {"stage": stage, "code": exc.code, "message": exc.message[:1000]}
        item.update({k: v for k, v in context.items() if v})
        failures.append(item)
        print(f"  ! {stage} 失败: [{exc.code}] {exc.message[:200]}", file=sys.stderr)

    try:
        # ---------------- 1) 搜索 ----------------
        stop = False
        for kw in args.keywords:
            if stop or fatal:
                break
            kw_slug = slugify(kw)
            for page in range(1, args.pages + 1):
                ts = iso()
                try:
                    raw = call_with_retry(
                        xhs_bin,
                        ["search", kw, "--sort", args.sort, "--type", args.note_type, "--page", str(page)],
                        retries=args.retries, delay=args.delay, timeout=180,
                    )
                except XhsCallError as e:
                    record_failure("search", e, keyword=kw, page=page)
                    if e.code in FATAL_CODES:
                        fatal = {"stage": "search", "keyword": kw, "code": e.code, "message": e.message[:500]}
                        stop = True
                    break
                _write_json(raw_dir / f"search_{kw_slug}_p{page}.json", raw)
                counters["search_calls"] += 1
                data = raw.get("data") or {}
                items = data.get("items") or []
                counters["search_items"] += len(items)

                for item in items:
                    if not isinstance(item, dict):
                        continue
                    card = item.get("note_card") or {}
                    nid = str(item.get("id") or card.get("note_id") or "")
                    if not nid or not card:
                        continue
                    if nid not in found_in_run:
                        if args.max_notes and len(found_in_run) >= args.max_notes:
                            stop = True
                            break
                        incoming = note_from_search(item, kw, ts)
                        store.notes[nid] = merge_search(store.notes.get(nid), incoming)
                        found_in_run[nid] = str(item.get("xsec_token") or store.notes[nid].get("xsec_token") or "")
                    else:
                        rec = store.notes[nid]
                        incoming = note_from_search(item, kw, ts)
                        store.notes[nid] = merge_search(rec, incoming)
                        if item.get("xsec_token"):
                            found_in_run[nid] = str(item.get("xsec_token"))
                    touched_notes.add(nid)

                if args.delay:
                    time.sleep(args.delay)
                if args.max_notes and len(found_in_run) >= args.max_notes:
                    stop = True
                    break
                if not data.get("has_more"):
                    break

        # ---------------- 2) 详情 + 评论 ----------------
        for nid, token in found_in_run.items():
            if fatal:
                break
            rec = store.notes[nid]
            token = token or str(rec.get("xsec_token") or "")

            if not args.no_detail and (args.refresh or not rec.get("detail_fetched")):
                ts = iso()
                argv = ["read", nid]
                if token:
                    argv += ["--xsec-token", token]
                try:
                    raw = call_with_retry(xhs_bin, argv, retries=args.retries, delay=args.delay, timeout=180)
                    _write_json(raw_dir / f"note_{nid}.json", raw)
                    card = extract_detail_card(raw, nid)
                    store.notes[nid] = merge_detail(rec, card, ts)
                    rec = store.notes[nid]
                    counters["detail_fetched"] += 1
                except XhsCallError as e:
                    record_failure("detail", e, note_id=nid)
                    if e.code in FATAL_CODES:
                        fatal = {"stage": "detail", "note_id": nid, "code": e.code, "message": e.message[:500]}
                        break
                if args.delay:
                    time.sleep(args.delay)
            elif not args.no_detail:
                counters["detail_skipped"] += 1

            mode = args.comments
            if mode == "none":
                continue
            have_rank = COMMENT_MODE_RANK.get(str(rec.get("comments_fetched") or "none"), 0)
            if not args.refresh and COMMENT_MODE_RANK[mode] <= have_rank:
                counters["comments_skipped"] += 1
                continue

            ts = iso()
            argv = ["comments", nid]
            if token:
                argv += ["--xsec-token", token]
            if mode == "all":
                argv.append("--all")
            try:
                raw = call_with_retry(xhs_bin, argv, retries=args.retries, delay=args.delay, timeout=900)
                _write_json(raw_dir / f"comments_{nid}_{mode}.json", raw)
                rows = flatten_comments(raw.get("data") or {}, nid, ts)
                added = 0
                for row in rows:
                    if merge_comment(store.comments, row):
                        added += 1
                    touched_comments.add(row["comment_id"])
                rec["comments_fetched"] = mode
                rec["last_updated_at"] = ts
                counters["comments_added"] += added
                counters["comments_fetched_notes"] += 1
            except XhsCallError as e:
                record_failure("comments", e, note_id=nid)
                if e.code in FATAL_CODES:
                    fatal = {"stage": "comments", "note_id": nid, "code": e.code, "message": e.message[:500]}
                    break
            if args.delay:
                time.sleep(args.delay)

    except KeyboardInterrupt:
        status = "interrupted"
        print("\n收到中断，正在保存已采集到的数据…", file=sys.stderr)
    except Exception as exc:  # 保留已采集数据并写明原因
        status = "failed"
        fatal = {"stage": "unexpected", "code": type(exc).__name__, "message": str(exc)[:1000]}
        print(f"意外错误: {type(exc).__name__}: {exc}", file=sys.stderr)

    if status == "ok":
        if fatal:
            status = "failed"
        elif failures:
            status = "partial"

    finished = now_local()
    finished_ts = iso(finished)
    store.save()

    run_notes = [store.notes[i] for i in touched_notes if i in store.notes]
    run_comments = [store.comments[i] for i in touched_comments if i in store.comments]
    _write_csv(run_dir / "notes.csv", NOTES_CSV_FIELDS, run_notes)
    _write_csv(run_dir / "comments.csv", COMMENTS_CSV_FIELDS, run_comments)

    args_record = {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()}
    run_info = {
        "run_id": run_dir.name,
        "status": status,
        "started_at": started_ts,
        "finished_at": finished_ts,
        "elapsed_seconds": round(time.monotonic() - started_monotonic, 1),
        "xhs_bin": xhs_bin,
        "out_dir": str(out_dir),
        "args": args_record,
        "counts": {
            **counters,
            "unique_notes_this_run": len(found_in_run),
            "touched_notes": len(touched_notes),
            "touched_comments": len(touched_comments),
            "notes_total": len(store.notes),
            "comments_total": len(store.comments),
            "failures": len(failures),
        },
        "failures": failures,
        "fatal_error": fatal,
    }
    _write_json(run_dir / "run.json", run_info)

    print("")
    print(f"采集结束: {status}")
    print(f"  搜索: {counters['search_calls']} 次调用 / {counters['search_items']} 条结果 -> 本轮 {len(found_in_run)} 条不重复笔记")
    print(f"  详情: +{counters['detail_fetched']} 篇（跳过已采 {counters['detail_skipped']} 篇）")
    print(f"  评论: {counters['comments_fetched_notes']} 篇（+{counters['comments_added']} 条新评论，跳过 {counters['comments_skipped']} 篇）")
    print(f"  失败: {len(failures)} 条" + (f"（fatal: {fatal['code']}）" if fatal else ""))
    print(f"  本轮产物: {run_dir}")
    print(f"  累计数据: {out_dir / 'notes.jsonl'} ({len(store.notes)} 篇), {out_dir / 'comments.jsonl'} ({len(store.comments)} 条)")
    print(f"  表格快照: {out_dir / 'notes.csv'}, {out_dir / 'comments.csv'}")
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
