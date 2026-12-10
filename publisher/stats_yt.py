#!/usr/bin/env python3
"""Сборщик YouTube (канал UC-WLQm8foSSQ_RWp2qGdE6Q) → stats/youtube.json.

Пока канал ждёт ответа на апелляцию (кейс 8-8914000042603) или не задан YT_API_KEY,
аккуратно пишет статус `appeal_pending`. Как только канал восстановят и появится YT_API_KEY,
автоматически начнёт собирать подписчиков, просмотры, подневную динамику и последние ролики/Shorts.
"""
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATS = ROOT / "stats"
NSK = dt.timezone(dt.timedelta(hours=7), "Новосибирск")

CHANNEL_ID = os.environ.get("YT_CHANNEL_ID", "UC-WLQm8foSSQ_RWp2qGdE6Q").strip()
APPEAL_CASE = "8-8914000042603"
APPEAL_THREAD = "https://support.google.com/youtube/thread/480880508"
DRY = os.environ.get("DRY_RUN") == "1"


def scrub(text):
    text = str(text)
    tok = os.environ.get("YT_API_KEY", "").strip()
    if len(tok) > 8:
        text = text.replace(tok, "***").replace(urllib.parse.quote(tok, safe=""), "***")
    return text


def log(msg):
    now = dt.datetime.now(NSK)
    print(f"[{now:%d.%m %H:%M:%S}] [yt] {scrub(msg)}", flush=True)


def yt_get(endpoint, api_key, **params):
    q = dict(params)
    q["key"] = api_key
    url = f"https://www.googleapis.com/youtube/v3/{endpoint}?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(url, timeout=25) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def load_existing():
    p = STATS / "youtube.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def collect(api_key=""):
    now = dt.datetime.now(NSK)
    today = now.date().isoformat()
    prev = load_existing()
    days = dict(prev.get("days") or {})

    base = {
        "schema": 1,
        "updated_at": now.isoformat(timespec="seconds"),
        "channel_id": CHANNEL_ID,
        "appeal_case": APPEAL_CASE,
        "appeal_thread": APPEAL_THREAD,
        "status": "appeal_pending",
        "title": prev.get("title") or "Михаил Савцов (YouTube)",
        "subscribers": prev.get("subscribers"),
        "views_total": prev.get("views_total"),
        "videos_count": prev.get("videos_count"),
        "days": days,
        "videos": prev.get("videos") or [],
    }

    if not api_key:
        return base

    try:
        ch = yt_get("channels", api_key, part="snippet,statistics,contentDetails", id=CHANNEL_ID)
        items = ch.get("items") or []
        if not items:
            base["status"] = "appeal_pending"
            base["note"] = "Канал пока не возвращается YouTube API (ждём разблокировку)"
            return base
        it = items[0]
        st = it.get("statistics") or {}
        sn = it.get("snippet") or {}
        subs = int(st["subscriberCount"]) if "subscriberCount" in st else None
        views = int(st["viewCount"]) if "viewCount" in st else None
        vcount = int(st["videoCount"]) if "videoCount" in st else None
        if subs is not None or views is not None:
            days[today] = {"subscribers": subs, "views_total": views, "videos_count": vcount}

        videos = []
        uploads = ((it.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if uploads:
            pl = yt_get("playlistItems", api_key, part="contentDetails", playlistId=uploads, maxResults=25)
            vids_ids = [x["contentDetails"]["videoId"] for x in pl.get("items", []) if x.get("contentDetails", {}).get("videoId")]
            if vids_ids:
                vd = yt_get("videos", api_key, part="snippet,statistics,contentDetails", id=",".join(vids_ids))
                for v in vd.get("items", []):
                    vs = v.get("statistics") or {}
                    vsn = v.get("snippet") or {}
                    videos.append({
                        "id": v["id"],
                        "title": (vsn.get("title") or "")[:140],
                        "published_at": vsn.get("publishedAt", ""),
                        "views": int(vs.get("viewCount") or 0),
                        "likes": int(vs.get("likeCount") or 0),
                        "comments": int(vs.get("commentCount") or 0),
                        "duration": (v.get("contentDetails") or {}).get("duration", ""),
                        "url": f"https://www.youtube.com/watch?v={v['id']}",
                    })

        base.update({
            "status": "active",
            "title": sn.get("title") or base["title"],
            "subscribers": subs,
            "views_total": views,
            "videos_count": vcount,
            "days": dict(sorted(days.items())),
            "videos": videos,
            "note": "",
        })
        log(f"канал активен: подписчиков={subs}, просмотров={views}, роликов={len(videos)}")
        return base
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        log(f"ошибка YouTube API: {e}")
        base["note"] = scrub(f"Ошибка опроса API: {type(e).__name__}")
        return base


def main():
    api_key = os.environ.get("YT_API_KEY", "").strip()
    data = collect(api_key)
    if DRY:
        log(f"DRY_RUN: status={data['status']}")
        return 0
    STATS.mkdir(parents=True, exist_ok=True)
    out = STATS / "youtube.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"записано {out.relative_to(ROOT)} (status={data['status']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
