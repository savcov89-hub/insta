#!/usr/bin/env python3
"""Собирает статистику ВКонтакте (паблик vk.ru/savtsov_m, club153032433) → stats/vk.json.

Работает в двух режимах автоматически:
- Ключ сообщества (VK_TOKEN из Настроек сообщества): собирает число подписчиков и копит подневную историю.
- Пользовательский токен (VK_USER_TOKEN или VK_TOKEN с правами stats,wall,video,groups): дополнительно
  собирает дневные охваты/просмотры/подписки-отписки (stats.get), посты (wall.get) и VK Клипы (video.get).

Только стандартная библиотека Python. Токены никогда не печатаются в логах.
"""
import datetime as dt
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATS = ROOT / "stats"
NSK = dt.timezone(dt.timedelta(hours=7), "Новосибирск")

GROUP_ID = os.environ.get("VK_GROUP_ID", "153032433").strip()
API_VERSION = "5.199"
DRY = os.environ.get("DRY_RUN") == "1"


def scrub(text):
    text = str(text)
    for k in ("VK_TOKEN", "VK_USER_TOKEN"):
        t = os.environ.get(k, "").strip()
        if len(t) > 8:
            text = text.replace(t, "***").replace(urllib.parse.quote(t, safe=""), "***")
    return text


def log(msg):
    now = dt.datetime.now(NSK)
    print(f"[{now:%d.%m %H:%M:%S}] [vk] {scrub(msg)}", flush=True)


class VKError(Exception):
    def __init__(self, code, msg):
        super().__init__(scrub(f"code={code}: {msg}"))
        self.code = code


def vk_call(method, token, **params):
    q = dict(params)
    q["access_token"] = token
    q["v"] = API_VERSION
    url = f"https://api.vk.com/method/{method}?" + urllib.parse.urlencode(q)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=25) as r:
                body = json.loads(r.read().decode("utf-8") or "{}")
            if "error" in body:
                err = body["error"]
                if err.get("error_code") == 6 and attempt < 2:  # Too many requests per second
                    time.sleep(1.2)
                    continue
                raise VKError(err.get("error_code"), err.get("error_msg", "unknown"))
            return body.get("response")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise VKError(0, f"сеть: {type(e).__name__}") from None


def load_existing():
    p = STATS / "vk.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def collect(group_token, user_token=""):
    now = dt.datetime.now(NSK)
    today = now.date().isoformat()
    prev = load_existing()

    primary = user_token or group_token
    info_resp = vk_call("groups.getById", primary, group_id=GROUP_ID, fields="members_count,counters,site")
    groups = info_resp.get("groups", []) if isinstance(info_resp, dict) else (info_resp or [])
    g = groups[0] if groups else {}

    members = g.get("members_count")
    members_history = dict(prev.get("members_history") or {})
    if members is not None:
        members_history[today] = int(members)

    days = dict(prev.get("days") or {})
    posts = list(prev.get("posts") or [])
    clips = list(prev.get("clips") or [])
    token_mode = "group"
    capabilities = {"members": True, "stats": False, "wall": False, "clips": False}
    note = ""

    # Пробуем расширенные методы (сработают с user-токеном; с group-токеном вернут code=27 или 5)
    try:
        st = vk_call("stats.get", primary, group_id=GROUP_ID, interval="day", intervals_count=30)
        if isinstance(st, list):
            token_mode = "user"
            capabilities["stats"] = True
            for item in st:
                ts = item.get("period_from")
                if not ts:
                    continue
                day = dt.datetime.fromtimestamp(ts, NSK).date().isoformat()
                vis = item.get("visitors") or {}
                reach = item.get("reach") or {}
                act = item.get("activity") or {}
                days[day] = {
                    "views": int(vis.get("views") or 0),
                    "visitors": int(vis.get("visitors") or 0),
                    "reach": int(reach.get("reach") or 0),
                    "reach_subscribers": int(reach.get("reach_subscribers") or 0),
                    "likes": int(act.get("likes") or 0),
                    "comments": int(act.get("comments") or 0),
                    "copies": int(act.get("copies") or 0),
                    "subscribed": int(act.get("subscribed") or 0),
                    "unsubscribed": int(act.get("unsubscribed") or 0),
                }
            log(f"stats.get: {len(st)} дней")
    except VKError as e:
        if e.code in (5, 7, 15, 27):
            note = "Ключ сообщества отдаёт подписчиков; для охватов, постов и VK Клипов нужен пользовательский токен VK."
        else:
            log(f"stats.get ошибка: {e}")

    try:
        wall = vk_call("wall.get", primary, owner_id=f"-{GROUP_ID}", count=30)
        if isinstance(wall, dict) and "items" in wall:
            capabilities["wall"] = True
            token_mode = "user"
            posts = []
            for it in wall["items"]:
                ts = it.get("date")
                posts.append({
                    "id": it.get("id"),
                    "date": dt.datetime.fromtimestamp(ts, NSK).isoformat(timespec="seconds") if ts else "",
                    "text": (it.get("text") or "").strip()[:140],
                    "views": int((it.get("views") or {}).get("count") or 0),
                    "likes": int((it.get("likes") or {}).get("count") or 0),
                    "reposts": int((it.get("reposts") or {}).get("count") or 0),
                    "comments": int((it.get("comments") or {}).get("count") or 0),
                    "url": f"https://vk.ru/wall-{GROUP_ID}_{it.get('id')}",
                })
            log(f"wall.get: {len(posts)} постов")
    except VKError as e:
        if e.code not in (5, 7, 15, 27):
            log(f"wall.get ошибка: {e}")

    try:
        vids = vk_call("video.get", primary, owner_id=f"-{GROUP_ID}", count=40)
        if isinstance(vids, dict) and "items" in vids:
            capabilities["clips"] = True
            token_mode = "user"
            clips = []
            for v in vids["items"]:
                ts = v.get("date")
                clips.append({
                    "id": v.get("id"),
                    "date": dt.datetime.fromtimestamp(ts, NSK).isoformat(timespec="seconds") if ts else "",
                    "title": (v.get("title") or "").strip()[:140],
                    "views": int(v.get("views") or 0),
                    "likes": int((v.get("likes") or {}).get("count") or 0),
                    "reposts": int((v.get("reposts") or {}).get("count") or 0),
                    "comments": int(v.get("comments") or 0),
                    "duration": int(v.get("duration") or 0),
                    "is_clip": v.get("type") == "short_video",
                    "url": f"https://vk.ru/clip-{GROUP_ID}_{v.get('id')}" if v.get("type") == "short_video" else f"https://vk.ru/video-{GROUP_ID}_{v.get('id')}",
                })
            log(f"video.get: {len(clips)} видео/клипов")
    except VKError as e:
        if e.code not in (5, 7, 15, 27):
            log(f"video.get ошибка: {e}")

    return {
        "schema": 1,
        "updated_at": now.isoformat(timespec="seconds"),
        "group": {
            "id": int(GROUP_ID),
            "screen_name": g.get("screen_name", "savtsov_m"),
            "name": g.get("name", "Михаил Савцов | Тренировки без мифов"),
            "members_count": members,
            "site": g.get("site", ""),
        },
        "token_mode": token_mode,
        "capabilities": capabilities,
        "note": note,
        "members_history": dict(sorted(members_history.items())),
        "days": dict(sorted(days.items())),
        "posts": posts,
        "clips": clips,
    }


def main():
    gt = os.environ.get("VK_TOKEN", "").strip()
    ut = os.environ.get("VK_USER_TOKEN", "").strip()
    if not gt and not ut:
        log("VK_TOKEN не задан — пропускаю сбор ВК")
        return 0
    data = collect(gt, ut)
    if DRY:
        log(f"DRY_RUN: подписчиков={data['group']['members_count']}, режим={data['token_mode']}, дней={len(data['days'])}")
        return 0
    STATS.mkdir(parents=True, exist_ok=True)
    out = STATS / "vk.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"записано {out.relative_to(ROOT)} (подписчиков={data['group']['members_count']}, режим={data['token_mode']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
