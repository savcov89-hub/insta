"""Тесты сборщиков сквозной аналитики (stats_site, stats_vk, stats_yt, hq_digest) без реальных сетевых вызовов."""
import datetime as dt
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "publisher"))

import hq_digest  # noqa: E402
import stats_site  # noqa: E402
import stats_tt  # noqa: E402
import stats_vk  # noqa: E402
import stats_yt  # noqa: E402


class TestSiteStats(unittest.TestCase):
    def test_row_to_bucket_and_scrub(self):
        with mock.patch.dict(os.environ, {"YANDEX_TOKEN": "super_secret_token_12345"}):
            self.assertNotIn("super_secret_token_12345", stats_site.scrub("err super_secret_token_12345"))
        # 2 base metrics + 11 goals
        metrics = [10.0, 8.0, 3.0, 1.0, 2.0, 0.0, 0.0, 1.0, 0.0, 0.0, 2.0, 1.0, 0.0]
        b = stats_site._row_to_bucket(metrics)
        self.assertEqual(b["visits"], 10)
        self.assertEqual(b["users"], 8)
        self.assertEqual(b["goals"]["start_view"], 3)
        self.assertEqual(b["goals"]["tg_audit"], 1)
        self.assertNotIn("click_trainers", b["goals"])

    def test_webmaster_host_not_loaded(self):
        def fake_http(url, token, params=None):
            if url.endswith("/user"):
                return {"user_id": 123}
            if url.endswith("/hosts"):
                return {"hosts": [{"host_id": "https:fitness-savtsov.ru:443", "verified": True, "ascii_host_url": "https://fitness-savtsov.ru/"}]}
            if url.endswith("/summary"):
                raise stats_site.APIError(404, "not loaded", "HOST_NOT_LOADED")
            raise AssertionError(url)

        with mock.patch.object(stats_site, "http_json", side_effect=fake_http):
            wm = stats_site.fetch_webmaster("tok")
        self.assertEqual(wm["status"], "waiting_index")
        self.assertTrue(wm["verified"])

    def test_ig_channel_filters_include_explicit_tags(self):
        url_flt = stats_site.CHANNEL_FILTERS["ig"][1]
        for token in ("fbclid", "s=ig", "utm_source=instagram", "utm_source=ig"):
            self.assertIn(token, url_flt)
        vk_flt = stats_site.CHANNEL_FILTERS["vk"][1]
        self.assertIn("s=vk", vk_flt)
        self.assertIn("utm_source=vk", vk_flt)
        tt_flt = stats_site.CHANNEL_FILTERS["tt"][0]
        self.assertIn("s=tt", tt_flt)
        self.assertIn("utm_source=tiktok", tt_flt)

    def test_racion_stats_collects_metrika_and_ab(self):
        def fake_simple(token, d1, d2, flt=None):
            if flt == "ym:s:startURL=@'/racion'":
                return {"2026-12-13": {"visits": 10, "users": 7}}
            if "/racion/a" in (flt or ""):
                return {"2026-12-13": {"visits": 6, "users": 4}}
            if "/racion/b" in (flt or ""):
                return {"2026-12-13": {"visits": 4, "users": 3}}
            if "s=vk" in (flt or ""):
                return {"2026-12-13": {"visits": 2, "users": 2}}
            return {}

        fake_ab = {"ok": True, "total": {"view": 4, "calc": 1, "paid": 0, "rev": 0}}
        with mock.patch.object(stats_site, "fetch_metrika_simple_daily", side_effect=fake_simple), \
             mock.patch.object(stats_site, "fetch_racion_ab", return_value=fake_ab):
            res = stats_site.fetch_racion_stats("tok", "2026-12-13", "2026-12-14")
        self.assertEqual(res["days"]["2026-12-13"]["visits"], 10)
        self.assertEqual(res["variants_metrika"]["490"]["2026-12-13"]["visits"], 6)
        self.assertEqual(res["variants_metrika"]["1490"]["2026-12-13"]["visits"], 4)
        self.assertEqual(res["channels"]["vk"]["2026-12-13"]["visits"], 2)
        self.assertTrue(res["ab"]["ok"])


class TestVKStats(unittest.TestCase):
    def test_group_token_mode_falls_back_gracefully(self):
        def fake_vk(method, token, **params):
            if method == "groups.getById":
                return {"groups": [{"id": 153032433, "screen_name": "savtsov_m", "name": "Test", "members_count": 225, "site": "https://fitness-savtsov.ru/start/?s=vk"}]}
            raise stats_vk.VKError(27, "Group authorization failed")

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(stats_vk, "STATS", pathlib.Path(td)), \
                 mock.patch.object(stats_vk, "vk_call", side_effect=fake_vk):
                data = stats_vk.collect("group_tok")
        self.assertEqual(data["group"]["members_count"], 225)
        self.assertEqual(data["token_mode"], "group")
        self.assertFalse(data["capabilities"]["stats"])
        self.assertEqual(len(data["members_history"]), 1)

    def test_user_token_mode_collects_stats_wall_and_clips(self):
        def fake_vk(method, token, **params):
            if method == "groups.getById":
                return {"groups": [{"id": 153032433, "screen_name": "savtsov_m", "name": "Test", "members_count": 230}]}
            if method == "stats.get":
                return [{"period_from": 1796835600, "visitors": {"views": 50, "visitors": 40}, "reach": {"reach": 300, "reach_subscribers": 80}, "activity": {"likes": 12, "subscribed": 3, "unsubscribed": 1}}]
            if method == "wall.get":
                return {"items": [{"id": 375, "date": 1796835600, "text": "Пост", "views": {"count": 120}, "likes": {"count": 5}, "reposts": {"count": 1}, "comments": {"count": 2}}]}
            if method == "video.get":
                return {"items": [{"id": 99, "date": 1796835600, "title": "Клип 1", "views": 800, "likes": {"count": 20}, "reposts": {"count": 4}, "comments": 3, "duration": 62, "type": "short_video"}]}
            raise AssertionError(method)

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(stats_vk, "STATS", pathlib.Path(td)), \
                 mock.patch.object(stats_vk, "vk_call", side_effect=fake_vk):
                data = stats_vk.collect("", "user_tok")
        self.assertEqual(data["token_mode"], "user")
        self.assertTrue(data["capabilities"]["stats"])
        self.assertTrue(data["capabilities"]["clips"])
        self.assertEqual(len(data["posts"]), 1)
        self.assertEqual(data["clips"][0]["url"], "https://vk.ru/clip-153032433_99")


class TestTTStats(unittest.TestCase):
    def test_parse_and_collect_tiktok(self):
        fake_payload = {
            "__DEFAULT_SCOPE__": {
                "webapp.user-detail": {
                    "statusCode": 0,
                    "userInfo": {
                        "user": {"id": "7588568458784146454", "uniqueId": "trener_savtsov", "nickname": "Михаил Савцов", "signature": "Про тренировки"},
                        "stats": {"followerCount": 3, "followingCount": 2, "heartCount": 122, "videoCount": 1},
                    },
                }
            }
        }
        fake_html = f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(fake_payload)}</script></html>'
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(stats_tt, "STATS", pathlib.Path(td)), \
                 mock.patch.object(stats_tt, "fetch_profile_html", return_value=fake_html):
                data = stats_tt.collect("trener_savtsov")
        self.assertEqual(data["status"], "active")
        self.assertEqual(data["followers"], 3)
        self.assertEqual(data["hearts"], 122)
        self.assertEqual(data["videos_count"], 1)
        self.assertEqual(len(data["days"]), 1)


class TestYTStats(unittest.TestCase):
    def test_pending_when_no_key(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(stats_yt, "STATS", pathlib.Path(td)):
                data = stats_yt.collect("")
        self.assertEqual(data["status"], "appeal_pending")
        self.assertEqual(data["appeal_case"], "8-8914000042603")


class TestDigest(unittest.TestCase):
    def test_build_message(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td)
            (p / "site.json").write_text(json.dumps({
                "days": {"2026-12-10": {"visits": 15, "users": 12, "goals": {"start_view": 4, "click_audit": 2, "tg_audit": 1}}},
                "channels": {"ig": {"2026-12-10": {"visits": 8, "users": 7}}, "vk": {"2026-12-10": {"visits": 3, "users": 3}}, "search": {"2026-12-10": {"visits": 2, "users": 2}}},
                "racion": {
                    "start_date": "2026-12-14",
                    "days": {"2026-12-14": {"visits": 10, "users": 8}},
                    "channels": {"ig": {"2026-12-14": {"visits": 6, "users": 5}}, "vk": {"2026-12-14": {"visits": 4, "users": 3}}},
                    "ab": {"ok": True, "total": {"view": 5, "quiz_start": 2, "calc": 1, "bot_open": 1, "offer_open": 1, "paid": 1, "rev": 490},
                           "variants": {"490": {"view": 3, "paid": 1}, "1490": {"view": 2, "paid": 0}}},
                },
            }), encoding="utf-8")
            (p / "reels.json").write_text(json.dumps({"followers_count": 3200}), encoding="utf-8")
            (p / "account.json").write_text(json.dumps({"days": {"2026-12-09": {"views": 2341, "profile_views": 14}}}), encoding="utf-8")
            (p / "vk.json").write_text(json.dumps({"group": {"members_count": 224}, "members_history": {"2026-12-10": 224}}), encoding="utf-8")
            (p / "tiktok.json").write_text(json.dumps({"profile": {"username": "trener_savtsov"}, "followers": 3, "hearts": 122, "videos_count": 1, "days": {"2026-12-13": {"followers": 3, "hearts": 122, "videos_count": 1}}}), encoding="utf-8")
            (p / "youtube.json").write_text(json.dumps({"status": "appeal_pending", "appeal_case": "8-8914000042603"}), encoding="utf-8")
            with mock.patch.object(hq_digest, "STATS", p):
                msg = hq_digest.build_message(dt.datetime(2026, 12, 13, 21, 17, tzinfo=hq_digest.NSK))
        self.assertIn("Воронка /racion/", msg)
        self.assertIn("490 ₽", msg)
        self.assertIn("Воронка /start/", msg)
        self.assertIn("Переходы в TG: <b>1</b>", msg)
        self.assertIn("224", msg)
        self.assertIn("TikTok (@trener_savtsov)", msg)
        self.assertIn("122", msg)
        self.assertIn("8-8914000042603", msg)


if __name__ == "__main__":
    unittest.main()
