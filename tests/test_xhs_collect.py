# -*- coding: utf-8 -*-
"""纯函数/落盘逻辑的离线单测（不访问网络、不读取任何 Cookie）。"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import refresh_cookies as rc  # noqa: E402
import xhs_collect as xc  # noqa: E402

CST = timezone(timedelta(hours=8))


def make_search_item(
    note_id: str = "n1",
    token: str = "tok-1",
    title: str = "标题",
    liked: str = "100",
    collected: str = "20",
    comments: str = "5",
    shared: str = "7",
) -> dict:
    return {
        "id": note_id,
        "xsec_token": token,
        "model_type": "note",
        "note_card": {
            "note_id": note_id,
            "display_title": title,
            "type": "video",
            "user": {"user_id": "u1", "nickname": "作者"},
            "interact_info": {
                "liked_count": liked,
                "collected_count": collected,
                "comment_count": comments,
                "shared_count": shared,
            },
            "corner_tag_info": [{"type": "publish_time", "text": "2024-01-02"}],
            "image_list": ["img1", "img2"],
        },
    }


def make_detail_card() -> dict:
    return {
        "title": "详情标题",
        "desc": "正文 #效率",
        "type": "normal",
        "user": {"user_id": "u1", "nickname": "作者二号"},
        "interact_info": {
            "liked_count": "10万+",
            "collected_count": "30万+",
            "comment_count": "999",
            "share_count": "10万+",
        },
        "time": 1704153600123,
        "ip_location": "上海",
        "tag_list": [{"id": "1", "name": "效率"}, {"id": "2", "name": "AI"}, {"name": "效率"}],
        "image_list": ["img1", "img2", "img3"],
    }


class HelperTests(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(xc.slugify("AI 工具 / 测试?"), "AI-工具-测试")
        self.assertEqual(xc.slugify("///"), "keyword")
        self.assertEqual(xc.slugify("a" * 80), "a" * 32)

    def test_ms_to_iso(self):
        expected = datetime.fromtimestamp(1703768444, CST).isoformat(timespec="seconds")
        self.assertEqual(xc.ms_to_iso("1703768444000"), expected)
        self.assertEqual(xc.ms_to_iso(1703768444000), expected)
        self.assertEqual(xc.ms_to_iso(0), "")
        self.assertEqual(xc.ms_to_iso(-5), "")
        self.assertEqual(xc.ms_to_iso("not-a-number"), "")
        self.assertEqual(xc.ms_to_iso(None), "")

    def test_note_url(self):
        self.assertEqual(
            xc.note_url("abc", ""),
            "https://www.xiaohongshu.com/explore/abc",
        )
        self.assertEqual(
            xc.note_url("abc", "tok"),
            "https://www.xiaohongshu.com/explore/abc?xsec_token=tok&xsec_source=pc_search",
        )
        self.assertIn("xsec_token=a%2Bb", xc.note_url("abc", "a+b"))

    def test_csv_safe(self):
        self.assertEqual(xc._csv_safe("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(xc._csv_safe("+1"), "'+1")
        self.assertEqual(xc._csv_safe("-1"), "'-1")
        self.assertEqual(xc._csv_safe("@cmd"), "'@cmd")
        self.assertEqual(xc._csv_safe("正常文本"), "正常文本")
        self.assertEqual(xc._csv_safe(True), "true")
        self.assertEqual(xc._csv_safe(False), "false")
        self.assertEqual(xc._csv_safe(None), "")
        self.assertEqual(xc._csv_safe(["a", "b"]), "a; b")


class NoteNormalizationTests(unittest.TestCase):
    def test_note_from_search(self):
        rec = xc.note_from_search(make_search_item(), "AI工具", "2026-01-01T00:00:00+08:00")
        self.assertEqual(rec["note_id"], "n1")
        self.assertEqual(rec["xsec_token"], "tok-1")
        self.assertEqual(rec["title"], "标题")
        self.assertEqual(rec["liked_count"], "100")
        self.assertEqual(rec["collected_count"], "20")
        self.assertEqual(rec["comment_count"], "5")
        self.assertEqual(rec["share_count"], "7")
        self.assertEqual(rec["publish_date"], "2024-01-02")
        self.assertEqual(rec["image_count"], 2)
        self.assertEqual(rec["keywords"], ["AI工具"])
        self.assertIn("xsec_token=tok-1", rec["url"])
        self.assertFalse(rec["detail_fetched"])

    def test_merge_search_keeps_precise_counts_and_accumulates_keywords(self):
        rec = xc.note_from_search(make_search_item(), "关键词A", "2026-01-01T00:00:00+08:00")
        rec2 = xc.note_from_search(
            make_search_item(liked="101", collected="21", comments="6", shared="8"),
            "关键词B", "2026-01-02T00:00:00+08:00",
        )
        merged = xc.merge_search(rec, rec2)
        self.assertEqual(merged["liked_count"], "101")
        self.assertEqual(merged["collected_count"], "21")
        self.assertEqual(merged["comment_count"], "6")
        self.assertEqual(merged["share_count"], "8")
        self.assertEqual(merged["keywords"], ["关键词A", "关键词B"])
        self.assertEqual(merged["last_updated_at"], "2026-01-02T00:00:00+08:00")
        self.assertIs(xc.merge_search(None, rec), rec)

    def test_merge_detail_keeps_search_exact_counts_and_fills_fields(self):
        rec = xc.note_from_search(make_search_item(), "AI工具", "2026-01-01T00:00:00+08:00")
        merged = xc.merge_detail(rec, make_detail_card(), "2026-01-02T00:00:00+08:00")
        # 搜索结果是精确数字；详情里的 10万+ 不应覆盖它
        self.assertEqual(merged["liked_count"], "100")
        self.assertEqual(merged["collected_count"], "20")
        self.assertEqual(merged["comment_count"], "5")
        self.assertEqual(merged["share_count"], "7")
        self.assertEqual(merged["title"], "详情标题")
        self.assertEqual(merged["desc"], "正文 #效率")
        self.assertEqual(merged["note_type"], "normal")
        self.assertEqual(merged["author_name"], "作者二号")
        self.assertEqual(merged["ip_location"], "上海")
        self.assertEqual(merged["tags"], ["效率", "AI"])
        self.assertEqual(merged["image_count"], 3)
        self.assertEqual(merged["publish_time_ms"], 1704153600123)
        self.assertEqual(merged["publish_date"], "2024-01-02")
        self.assertTrue(merged["detail_fetched"])
        self.assertEqual(merged["last_updated_at"], "2026-01-02T00:00:00+08:00")

    def test_merge_detail_uses_detail_counts_when_search_counts_missing(self):
        rec = xc._initial_note("n1", "2026-01-01T00:00:00+08:00")
        merged = xc.merge_detail(rec, make_detail_card(), "2026-01-02T00:00:00+08:00")
        self.assertEqual(merged["liked_count"], "10万+")
        self.assertEqual(merged["collected_count"], "30万+")
        self.assertEqual(merged["comment_count"], "999")
        self.assertEqual(merged["share_count"], "10万+")
        # 搜索没给日期时，由详情毫秒时间戳补出日期
        self.assertEqual(merged["publish_date"], datetime.fromtimestamp(1704153600123 / 1000, CST).strftime("%Y-%m-%d"))

    def test_extract_detail_card(self):
        raw = {"data": {"items": [{"id": "other", "note_card": {"title": "别拿错"}}, {"id": "n1", "note_card": {"title": "对的"}}]}}
        self.assertEqual(xc.extract_detail_card(raw, "n1")["title"], "对的")
        with self.assertRaises(xc.XhsCallError):
            xc.extract_detail_card({"data": {"items": []}}, "n1")


class CommentTests(unittest.TestCase):
    def sample(self):
        return {
            "cursor": "c-next",
            "has_more": True,
            "comments": [
                {
                    "id": "c1", "note_id": "n1", "content": "顶层评论", "like_count": "9",
                    "sub_comment_count": "1", "sub_comment_has_more": True,
                    "create_time": "1704153600000", "ip_location": "北京",
                    "user_info": {"user_id": "u1", "nickname": "甲"},
                    "sub_comments": [
                        {
                            "id": "c2", "note_id": "n1", "content": "楼中楼", "like_count": "3",
                            "create_time": "1704153700000", "ip_location": "上海",
                            "user_info": {"user_id": "u2", "nickname": "乙"},
                            "target_comment": {"id": "c1"},
                        }
                    ],
                },
                {
                    "id": "c3", "note_id": "n1", "content": "第二条", "like_count": "0",
                    "sub_comment_count": "0", "sub_comment_has_more": False,
                    "create_time": "1704153800000",
                    "user_info": {"user_id": "u3", "nickname": "丙"},
                },
            ],
        }

    def test_flatten_comments(self):
        rows = xc.flatten_comments(self.sample(), "n1", "2026-01-01T00:00:00+08:00")
        self.assertEqual([r["comment_id"] for r in rows], ["c1", "c2", "c3"])
        top, reply, second = rows
        self.assertFalse(top["is_reply"])
        self.assertEqual(top["root_comment_id"], "c1")
        self.assertEqual(top["parent_comment_id"], "")
        self.assertEqual(top["author_name"], "甲")
        self.assertTrue(top["sub_comment_has_more"])
        self.assertEqual(top["create_time_iso"], datetime.fromtimestamp(1704153600, CST).isoformat(timespec="seconds"))

        self.assertTrue(reply["is_reply"])
        self.assertEqual(reply["root_comment_id"], "c1")
        self.assertEqual(reply["parent_comment_id"], "c1")
        self.assertEqual(reply["reply_to_comment_id"], "c1")
        self.assertEqual(reply["author_name"], "乙")
        self.assertEqual(reply["like_count"], "3")
        self.assertEqual(second["root_comment_id"], "c3")
        self.assertEqual(second["root_comment_id"], second["comment_id"])

    def test_merge_comment_dedupes_and_updates(self):
        store: dict = {}
        rows = xc.flatten_comments(self.sample(), "n1", "2026-01-01T00:00:00+08:00")
        self.assertTrue(xc.merge_comment(store, rows[0]))
        self.assertFalse(xc.merge_comment(store, dict(rows[0])))
        self.assertEqual(len(store), 1)
        update = dict(rows[0], like_count="10", content="顶层评论（更新）", fetched_at="2026-01-02T00:00:00+08:00")
        self.assertFalse(xc.merge_comment(store, update))
        self.assertEqual(store["c1"]["like_count"], "10")
        self.assertEqual(store["c1"]["content"], "顶层评论（更新）")
        self.assertEqual(store["c1"]["fetched_at"], "2026-01-02T00:00:00+08:00")
        self.assertTrue(xc.merge_comment(store, rows[1]))
        self.assertEqual(len(store), 2)


class StoreTests(unittest.TestCase):
    def test_roundtrip_jsonl_and_csv(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            store = xc.Store(out)
            store.load()
            rec = xc.note_from_search(make_search_item(), "AI工具", "2026-01-01T00:00:00+08:00")
            xc.merge_detail(rec, make_detail_card(), "2026-01-01T00:00:00+08:00")
            rec["title"] = "=cmd()"  # 构造一个以公式字符开头的标题，验证 CSV 防护
            store.notes[rec["note_id"]] = rec
            rows = xc.flatten_comments(CommentTests().sample(), "n1", "2026-01-01T00:00:00+08:00")
            for row in rows:
                xc.merge_comment(store.comments, row)
            store.save()

            for name in ("notes.jsonl", "comments.jsonl", "notes.csv", "comments.csv"):
                self.assertTrue((out / name).is_file(), name)

            loaded = xc.Store(out)
            loaded.load()
            self.assertEqual(loaded.load_warnings, [])
            self.assertEqual(loaded.notes["n1"]["desc"], "正文 #效率")
            self.assertEqual(loaded.notes["n1"]["tags"], ["效率", "AI"])
            self.assertEqual(set(loaded.comments), {"c1", "c2", "c3"})
            self.assertEqual(loaded.comments["c2"]["parent_comment_id"], "c1")

            with open(out / "notes.csv", "r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                self.assertEqual(reader.fieldnames, xc.NOTES_CSV_FIELDS)
                nrows = list(reader)
            self.assertEqual(len(nrows), 1)
            self.assertTrue(nrows[0]["title"].startswith("'="))  # 防 CSV 公式注入
            self.assertEqual(nrows[0]["keywords"], "AI工具")

            with open(out / "comments.csv", "r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                self.assertEqual(reader.fieldnames, xc.COMMENTS_CSV_FIELDS)
                crows = list(reader)
            self.assertEqual(len(crows), 3)
            self.assertEqual(crows[1]["is_reply"], "true")
            self.assertEqual(crows[1]["root_comment_id"], "c1")

    def test_load_skips_bad_lines(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            (out / "notes.jsonl").write_text('{"note_id":"a","title":"ok"}\nnot-json\n', encoding="utf-8")
            store = xc.Store(out)
            store.load()
            self.assertEqual(list(store.notes), ["a"])
            self.assertEqual(len(store.load_warnings), 1)
            self.assertIn("notes.jsonl:2", store.load_warnings[0])


class RefreshCookiePickTests(unittest.TestCase):
    def test_pick_only_xiaohongshu_and_prefer_parent_domain(self):
        raw = [
            {"name": "a1", "value": "child-value", "domain": "www.xiaohongshu.com"},
            {"name": "a1", "value": "parent-value", "domain": ".xiaohongshu.com"},
            {"name": "web_session", "value": "sess", "domain": ".xiaohongshu.com"},
            {"name": "evil", "value": "x", "domain": "notxiaohongshu.com"},
            {"name": "empty", "value": "", "domain": ".xiaohongshu.com"},
            {"name": "nostr", "value": None, "domain": ".xiaohongshu.com"},
            {"name": "other", "value": "y", "domain": "example.com"},
        ]
        picked = rc.pick_xhs_cookies(raw)
        self.assertEqual(set(picked), {"a1", "web_session"})
        self.assertEqual(picked["a1"], "parent-value")
        self.assertEqual(picked["web_session"], "sess")

        # 顺序反过来也应保留父域值
        picked2 = rc.pick_xhs_cookies(list(reversed(raw)))
        self.assertEqual(picked2["a1"], "parent-value")


if __name__ == "__main__":
    unittest.main(verbosity=2)
