#!/usr/bin/env python3
"""Сборщик TikTok (@trener_savtsov) → stats/tiktok.json.

Читает публичный профиль TikTok (встроенный JSON __UNIVERSAL_DATA_FOR_REHYDRATION__),
собирает подписчиков, лайки (hearts), количество видео и подневную историю (days[YYYY-MM-DD]).
Если TikTok временно не отдаёт страницу (например, с IP дата-центра), сохраняет последние
валидные значения и историю без потери данных. Только стандартная библиотека Python.
"""
import datetime as dt
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATS = ROOT / "stats"
NSK = dt.timezone(dt.timedelta(hours=7), "Новосибирск")

USERNAME = os.environ.get("TT_USERNAME", "trener_savtsov").strip().lstrip("@")
DRY = os.environ.get("DRY_RUN") == "1"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def log(msg):
    now = dt.datetime.now(NSK)
    print(f"[{now:%d.%m %H:%M:%S}] [tt] {msg}", flush=True)


def load_existing():
    p = STATS / "tiktok.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def fetch_profile_html(username):
    url = f"https://www.tiktok.com/@{username}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", errors="ignore")


def parse_profile_html(html_text):
    m = re.search(
        r'<script[^>]+id=["\']__UNIVERSAL_DATA_FOR_REHYDRATION__["\'][^>]*>(.*?)</script>',
        html_text,
        re.S,
    )
    if not m:
        raise ValueError("нет блока __UNIVERSAL_DATA_FOR_REHYDRATION__")
    data = json.loads(m.group(1))
    scope = data.get("__DEFAULT_SCOPE__") or {}
    ud = scope.get("webapp.user-detail") or {}
    if ud.get("statusCode") not in (0, None) and not ud.get("userInfo"):
        raise ValueError(f"TikTok statusCode={ud.get('statusCode')}")
    ui = ud.get("userInfo") or {}
    user = ui.get("user") or {}
    st = ui.get("stats") or ui.get("statsV2") or {}
    if not user and not st:
        raise ValueError("пустой userInfo")

    def to_int(val):
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    bio_link = user.get("bioLink")
    bio_url = bio_link.get("link") if isinstance(bio_link, dict) else (bio_link or "")

    return {
        "profile": {
            "id": str(user.get("id") or ""),
            "username": user.get("uniqueId") or USERNAME,
            "nickname": user.get("nickname") or "",
            "signature": user.get("signature") or "",
            "bio_link": bio_url,
            "url": f"https://www.tiktok.com/@{user.get('uniqueId') or USERNAME}",
        },
        "followers": to_int(st.get("followerCount")),
        "following": to_int(st.get("followingCount")),
        "hearts": to_int(st.get("heartCount") if st.get("heartCount") is not None else st.get("heart")),
        "videos_count": to_int(st.get("videoCount")),
    }


def collect(username=USERNAME):
    now = dt.datetime.now(NSK)
    today = now.date().isoformat()
    prev = load_existing()
    days = dict(prev.get("days") or {})

    base = {
        "schema": 1,
        "updated_at": now.isoformat(timespec="seconds"),
        "status": prev.get("status") or "pending",
        "profile": prev.get("profile") or {
            "username": username,
            "url": f"https://www.tiktok.com/@{username}",
        },
        "followers": prev.get("followers"),
        "following": prev.get("following"),
        "hearts": prev.get("hearts"),
        "videos_count": prev.get("videos_count"),
        "days": days,
        "videos": prev.get("videos") or [],
        "note": "",
    }

    try:
        html_text = fetch_profile_html(username)
        parsed = parse_profile_html(html_text)
        followers = parsed["followers"]
        hearts = parsed["hearts"]
        videos_count = parsed["videos_count"]
        if followers is not None or hearts is not None:
            days[today] = {
                "followers": followers,
                "hearts": hearts,
                "videos_count": videos_count,
            }
        base.update({
            "status": "active",
            "profile": parsed["profile"],
            "followers": followers,
            "following": parsed["following"],
            "hearts": hearts,
            "videos_count": videos_count,
            "days": dict(sorted(days.items())),
            "note": "",
        })
        log(f"@{username}: подписчиков={followers}, лайков={hearts}, видео={videos_count}")
        return base
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, json.JSONDecodeError) as e:
        log(f"не удалось обновить @{username}: {type(e).__name__}: {e}")
        base["note"] = f"Временная ошибка опроса ({type(e).__name__}); показаны последние сохранённые данные."
        if base["followers"] is None:
            base["status"] = "unavailable"
        return base


def main():
    data = collect(USERNAME)
    if DRY:
        log(f"DRY_RUN: status={data['status']} followers={data['followers']} hearts={data['hearts']}")
        return 0
    STATS.mkdir(parents=True, exist_ok=True)
    out = STATS / "tiktok.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"записано {out.relative_to(ROOT)} (status={data['status']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
