#!/usr/bin/env python3
"""Собирает сквозную статистику сайта fitness-savtsov.ru:
- Яндекс Метрика (счётчик 113764360): визиты, посетители, все 11 целей воронки /start/,
  подневная разбивка по каналам (IG, VK, YouTube, Поиск Яндекс/Google, Прямые) и топ страниц входа.
- Яндекс Вебмастер: статус индексации, ИКС, поисковые показы/клики и популярные запросы.

Итог пишется в stats/site.json. Только стандартная библиотека Python.
Токен YANDEX_TOKEN никогда не печатается в логах.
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

COUNTER_ID = os.environ.get("METRIKA_COUNTER_ID", "113764360").strip()
SITE_HOST = os.environ.get("WEBMASTER_HOST", "fitness-savtsov.ru").strip()
START_DATE = os.environ.get("SITE_START_DATE", "2026-10-20").strip()
DRY = os.environ.get("DRY_RUN") == "1"

METRIKA_API = "https://api-metrika.yandex.net/stat/v1/data"
WEBMASTER_API = "https://api.webmaster.yandex.net/v4"
AB_SUMMARY_URL = os.environ.get("RACION_AB_URL", "https://savtsov-ab-stats.savcov89.workers.dev/ab-summary").strip()
RACION_START_DATE = os.environ.get("RACION_START_DATE", "2026-12-14").strip()

# 11 целей воронки /start/ (порядок важен — используется при парсинге metrics[])
GOALS = [
    ("start_view", 729282347),
    ("click_audit", 729283676),
    ("click_club", 729284716),
    ("click_trainers", 729285585),
    ("click_articles", 729286577),
    ("tg_audit", 729287756),
    ("tg_club", 729289031),
    ("tg_trainers", 729290522),
    ("home_hero", 729291816),
    ("article_cta", 729293145),
    ("article_mid", 729294604),
]

# Фильтры каналов в Яндекс Метрике (однородные фильтры, чтобы не срабатывал порог скрытия строк по дням).
# Для IG и VK дополнительно проверяем URL-метки (?fbclid / ?s=ig / utm_source=instagram / ?s=vk) отдельным запросом и берём максимум за день.
CHANNEL_FILTERS = {
    "ig": [
        "ym:s:lastsignSourceEngine=='social.instagram' OR ym:s:lastsignSourceEngine=='social.facebook'",
        "ym:s:startURL=@'fbclid' OR ym:s:startURL=@'s=ig' OR ym:s:startURL=@'utm_source=instagram' OR ym:s:startURL=@'utm_source=ig'",
    ],
    "vk": [
        "ym:s:lastsignSourceEngine=='social.vkontakte'",
        "ym:s:startURL=@'s=vk' OR ym:s:startURL=@'utm_source=vk'",
    ],
    "tt": [
        "ym:s:startURL=@'s=tt' OR ym:s:startURL=@'utm_source=tiktok' OR ym:s:startURL=@'utm_source=tt'",
        "ym:s:referer=@'tiktok.com'",
    ],
    "yt": [
        "ym:s:startURL=@'s=yt'",
        "ym:s:referer=@'youtube.com'",
    ],
    "search": ["ym:s:lastsignTrafficSource=='organic'"],
    "search_yandex": ["ym:s:lastsignSourceEngine=='organic.yandex'"],
    "search_google": ["ym:s:lastsignSourceEngine=='organic.google'"],
    "direct": ["ym:s:lastsignTrafficSource=='direct'"],
    "referral": ["ym:s:lastsignTrafficSource=='referral'"],
}


def scrub(text):
    text = str(text)
    tok = os.environ.get("YANDEX_TOKEN", "").strip()
    if len(tok) > 8:
        text = text.replace(tok, "***").replace(urllib.parse.quote(tok, safe=""), "***")
    return text


def log(msg):
    now = dt.datetime.now(NSK)
    print(f"[{now:%d.%m %H:%M:%S}] [site] {scrub(msg)}", flush=True)


class APIError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(scrub(message))
        self.status = status
        self.code = code


def http_json(url, token, params=None, retries=2):
    if params:
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(params, doseq=True)
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"Authorization": f"OAuth {token}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            code = None
            msg = f"HTTP {e.code}"
            try:
                body = json.loads(raw)
                code = body.get("error_code") or (body.get("errors", [{}])[0].get("error_type") if body.get("errors") else None)
                msg = body.get("error_message") or body.get("message") or msg
            except ValueError:
                pass
            if e.code >= 500 and attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise APIError(e.code, msg, code) from None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise APIError(0, f"сеть: {type(e).__name__}") from None


def _goal_metrics_str():
    return "ym:s:visits,ym:s:users," + ",".join(f"ym:s:goal{gid}reaches" for _, gid in GOALS)


def _row_to_bucket(metrics):
    out = {
        "visits": int(round(metrics[0] or 0)),
        "users": int(round(metrics[1] or 0)),
    }
    goals = {}
    for idx, (name, _) in enumerate(GOALS, start=2):
        val = int(round(metrics[idx] or 0)) if idx < len(metrics) else 0
        if val:
            goals[name] = val
    if goals:
        out["goals"] = goals
    return out


def fetch_metrika_daily(token, date1, date2, flt=None):
    params = {
        "ids": COUNTER_ID,
        "date1": date1,
        "date2": date2,
        "metrics": _goal_metrics_str(),
        "dimensions": "ym:s:date",
        "sort": "ym:s:date",
        "limit": "1000",
        "accuracy": "full",
    }
    if flt:
        params["filters"] = flt
    d = http_json(METRIKA_API, token, params)
    days = {}
    for row in d.get("data", []):
        day = row["dimensions"][0].get("name")
        if not day:
            continue
        bucket = _row_to_bucket(row.get("metrics", []))
        if bucket["visits"] or bucket["users"] or bucket.get("goals"):
            days[day] = bucket
    return days


def fetch_metrika_sources(token, date1, date2):
    params = {
        "ids": COUNTER_ID,
        "date1": date1,
        "date2": date2,
        "metrics": "ym:s:visits,ym:s:users,ym:s:goal729282347reaches,ym:s:goal729287756reaches,ym:s:goal729289031reaches,ym:s:goal729290522reaches",
        "dimensions": "ym:s:lastsignTrafficSource,ym:s:lastsignSourceEngine",
        "sort": "-ym:s:visits",
        "limit": "30",
        "accuracy": "full",
    }
    d = http_json(METRIKA_API, token, params)
    out = []
    for row in d.get("data", []):
        dims = row.get("dimensions", [])
        m = row.get("metrics", [])
        tg = int(round((m[3] or 0) + (m[4] or 0) + (m[5] or 0)))
        out.append({
            "source_id": dims[0].get("id") if len(dims) > 0 else None,
            "source": dims[0].get("name") if len(dims) > 0 else "",
            "engine_id": dims[1].get("id") if len(dims) > 1 else None,
            "engine": dims[1].get("name") if len(dims) > 1 else None,
            "visits": int(round(m[0] or 0)),
            "users": int(round(m[1] or 0)),
            "start_view": int(round(m[2] or 0)),
            "tg_clicks": tg,
        })
    return out


def fetch_metrika_pages(token, date1, date2):
    params = {
        "ids": COUNTER_ID,
        "date1": date1,
        "date2": date2,
        "metrics": (
            "ym:s:visits,ym:s:users,"
            "ym:s:goal729282347reaches,"
            "ym:s:goal729291816reaches,ym:s:goal729293145reaches,ym:s:goal729294604reaches,"
            "ym:s:goal729287756reaches,ym:s:goal729289031reaches,ym:s:goal729290522reaches"
        ),
        "dimensions": "ym:s:startURLPathFull",
        "sort": "-ym:s:visits",
        "limit": "40",
        "accuracy": "full",
    }
    d = http_json(METRIKA_API, token, params)
    out = []
    for row in d.get("data", []):
        path = row["dimensions"][0].get("name") or "/"
        m = row.get("metrics", [])
        out.append({
            "path": path,
            "visits": int(round(m[0] or 0)),
            "users": int(round(m[1] or 0)),
            "start_view": int(round(m[2] or 0)),
            "cta_clicks": int(round((m[3] or 0) + (m[4] or 0) + (m[5] or 0))),
            "tg_clicks": int(round((m[6] or 0) + (m[7] or 0) + (m[8] or 0))),
        })
    return out


def fetch_metrika_simple_daily(token, date1, date2, flt=None):
    params = {
        "ids": COUNTER_ID,
        "date1": date1,
        "date2": date2,
        "metrics": "ym:s:visits,ym:s:users",
        "dimensions": "ym:s:date",
        "sort": "ym:s:date",
        "limit": "1000",
        "accuracy": "full",
    }
    if flt:
        params["filters"] = flt
    d = http_json(METRIKA_API, token, params)
    days = {}
    for row in d.get("data", []):
        day = row["dimensions"][0].get("name")
        m = row.get("metrics", [])
        if not day:
            continue
        v, u = int(round(m[0] or 0)), int(round(m[1] or 0))
        if v or u:
            days[day] = {"visits": v, "users": u}
    return days


def fetch_racion_ab():
    if not AB_SUMMARY_URL:
        return {"ok": False, "error": "RACION_AB_URL empty"}
    req = urllib.request.Request(
        AB_SUMMARY_URL,
        headers={"User-Agent": "fitness-savtsov-hq/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except Exception as e:
        log(f"racion ab-summary ошибка: {type(e).__name__}: {e}")
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def fetch_racion_stats(token, date1, date2):
    base_flt = "ym:s:startURL=@'/racion'"
    try:
        days = fetch_metrika_simple_daily(token, date1, date2, base_flt)
    except APIError as e:
        log(f"метрика racion all: {e}")
        days = {}
    r_channels = {}
    for key, flts in CHANNEL_FILTERS.items():
        merged = {}
        for flt in flts:
            try:
                part = fetch_metrika_simple_daily(token, date1, date2, f"({flt}) AND ({base_flt})")
            except APIError as e:
                log(f"метрика racion {key}: {e}")
                continue
            for day, b in part.items():
                cur = merged.get(day)
                if not cur or b["visits"] > cur["visits"]:
                    merged[day] = b
        r_channels[key] = dict(sorted(merged.items()))
    variants_m = {}
    for var_key, url_part in (("490", "/racion/a"), ("1490", "/racion/b")):
        try:
            variants_m[var_key] = fetch_metrika_simple_daily(token, date1, date2, f"ym:s:startURL=@'{url_part}'")
        except APIError as e:
            log(f"метрика racion {var_key}: {e}")
            variants_m[var_key] = {}
    ab = fetch_racion_ab()
    log(f"racion: метрика {sum(x['visits'] for x in days.values())} виз., D1 ok={ab.get('ok')}")
    return {
        "url": f"https://{SITE_HOST}/racion/",
        "start_date": date1,
        "days": days,
        "channels": r_channels,
        "variants_metrika": variants_m,
        "ab": ab,
    }


def fetch_webmaster(token):
    out = {"status": "error", "host": SITE_HOST}
    try:
        user = http_json(f"{WEBMASTER_API}/user", token)
        uid = user.get("user_id")
        if not uid:
            out["note"] = "Не удалось определить user_id Вебмастера"
            return out
        hosts = http_json(f"{WEBMASTER_API}/user/{uid}/hosts", token).get("hosts", [])
        host = next((h for h in hosts if SITE_HOST in (h.get("ascii_host_url") or "")), hosts[0] if hosts else None)
        if not host:
            out["status"] = "not_found"
            return out
        hid = host["host_id"]
        out["host_id"] = hid
        out["verified"] = bool(host.get("verified"))
        try:
            summary = http_json(f"{WEBMASTER_API}/user/{uid}/hosts/{hid}/summary", token)
        except APIError as e:
            if e.code == "HOST_NOT_LOADED":
                out["status"] = "waiting_index"
                out["note"] = "Сайт подтверждён, ждёт первичной прогрузки данных в Яндекс Вебмастере"
                return out
            if e.status == 403:
                out["status"] = "no_permission"
                out["note"] = "Нужно право webmaster:verify в OAuth-токене"
                return out
            raise
        out["status"] = "ok"
        out["sqi"] = summary.get("sqi")
        out["searchable_pages"] = summary.get("searchable_pages_count")
        out["excluded_pages"] = summary.get("excluded_pages_count")
        out["site_problems"] = summary.get("site_problems")

        # История показов/кликов за последние 60 дней
        today = dt.datetime.now(NSK).date()
        date_from = (today - dt.timedelta(days=60)).isoformat()
        date_to = today.isoformat()
        try:
            qh = http_json(
                f"{WEBMASTER_API}/user/{uid}/hosts/{hid}/search-queries/all/history",
                token,
                {
                    "date_from": date_from,
                    "date_to": date_to,
                    "query_indicator": ["TOTAL_SHOWS", "TOTAL_CLICKS", "AVG_SHOW_POSITION"],
                },
            )
            ind = qh.get("indicators", {})
            by_day = {}
            for key, field in [("TOTAL_SHOWS", "shows"), ("TOTAL_CLICKS", "clicks"), ("AVG_SHOW_POSITION", "pos")]:
                for pt in ind.get(key, []):
                    d = str(pt.get("date", ""))[:10]
                    if d:
                        by_day.setdefault(d, {})[field] = round(pt.get("value", 0), 2) if field == "pos" else int(round(pt.get("value", 0)))
            out["history"] = by_day
        except APIError as e:
            log(f"вебмастер history: {e}")

        try:
            pop = http_json(
                f"{WEBMASTER_API}/user/{uid}/hosts/{hid}/search-queries/popular",
                token,
                {
                    "order_by": "TOTAL_SHOWS",
                    "query_indicator": ["TOTAL_SHOWS", "TOTAL_CLICKS", "AVG_SHOW_POSITION"],
                    "limit": "15",
                },
            )
            out["popular"] = [
                {
                    "query": q.get("query_text", ""),
                    "shows": int(round((q.get("indicators") or {}).get("TOTAL_SHOWS", 0))),
                    "clicks": int(round((q.get("indicators") or {}).get("TOTAL_CLICKS", 0))),
                    "pos": round((q.get("indicators") or {}).get("AVG_SHOW_POSITION", 0), 1),
                }
                for q in pop.get("queries", [])
            ]
        except APIError as e:
            log(f"вебмастер popular: {e}")
        return out
    except APIError as e:
        out["note"] = str(e)
        log(f"вебмастер ошибка: {e}")
        return out


def collect(token):
    now = dt.datetime.now(NSK)
    today = now.date().isoformat()
    d30 = (now.date() - dt.timedelta(days=29)).isoformat()

    days = fetch_metrika_daily(token, START_DATE, today)
    log(f"метрика all: {len(days)} дней с активностью")

    channels = {}
    for key, flts in CHANNEL_FILTERS.items():
        merged = {}
        for flt in flts:
            try:
                part = fetch_metrika_daily(token, START_DATE, today, flt)
            except APIError as e:
                log(f"метрика канал {key}: {e}")
                continue
            for day, b in part.items():
                cur = merged.get(day)
                if not cur or b["visits"] > cur["visits"]:
                    merged[day] = b
                elif b.get("goals"):
                    cg = cur.setdefault("goals", {})
                    for gk, gv in b["goals"].items():
                        if gv > cg.get(gk, 0):
                            cg[gk] = gv
        channels[key] = dict(sorted(merged.items()))

    sources_30d = fetch_metrika_sources(token, d30, today)
    sources_all = fetch_metrika_sources(token, START_DATE, today)
    pages_30d = fetch_metrika_pages(token, d30, today)
    pages_all = fetch_metrika_pages(token, START_DATE, today)
    racion = fetch_racion_stats(token, RACION_START_DATE, today)
    webmaster = fetch_webmaster(token)
    log(f"вебмастер: {webmaster.get('status')}")

    return {
        "schema": 2,
        "updated_at": now.isoformat(timespec="seconds"),
        "counter_id": COUNTER_ID,
        "host": SITE_HOST,
        "goals_map": {name: gid for name, gid in GOALS},
        "days": days,
        "channels": channels,
        "racion": racion,
        "sources_30d": sources_30d,
        "sources_all": sources_all,
        "pages_30d": pages_30d,
        "pages_all": pages_all,
        "webmaster": webmaster,
    }


def main():
    token = os.environ.get("YANDEX_TOKEN", "").strip()
    if not token:
        log("YANDEX_TOKEN не задан — пропускаю сбор сайта")
        return 0
    data = collect(token)
    if DRY:
        total_v = sum(d["visits"] for d in data["days"].values())
        log(f"DRY_RUN: визитов всего={total_v}, каналов={len(data['channels'])}, вебмастер={data['webmaster']['status']}")
        return 0
    STATS.mkdir(parents=True, exist_ok=True)
    out = STATS / "site.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"записано {out.relative_to(ROOT)} ({len(data['days'])} дней)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
