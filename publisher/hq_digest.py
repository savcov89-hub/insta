#!/usr/bin/env python3
"""Вечерняя сводка сквозной аналитики в Telegram через @bro_klod_bot.

Читает stats/{reels,account,site,vk,youtube}.json и отправляет компактную сводку
за последние 24ч / 7 дней + итоги теста спроса /start/ (с 2026-12-10).
Уважает тихий режим notify/quiet_until.
"""
import datetime as dt
import html
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATS = ROOT / "stats"
QUIET = ROOT / "notify" / "quiet_until"
NSK = dt.timezone(dt.timedelta(hours=7), "Новосибирск")
CHAT_ID = os.environ.get("CHAT_ID", "270722409").strip()
DASHBOARD_URL = os.environ.get("HQ_URL", "https://savcov89-hub.github.io/insta/hq.html").strip()
TEST_START = "2026-12-10"
DRY = os.environ.get("DRY_RUN") == "1"


def read_json(name):
    p = STATS / name
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def is_quiet(now_utc):
    if not QUIET.exists():
        return False
    lines = [l.strip() for l in QUIET.read_text(encoding="utf-8").splitlines() if l.strip() and not l.strip().startswith("#")]
    for l in lines:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", l)
        if m:
            h1, m1, h2, m2 = map(int, m.groups())
            t = now_utc.astimezone(NSK)
            cur, a, b = t.hour * 60 + t.minute, h1 * 60 + m1, h2 * 60 + m2
            if (a <= cur < b) if a <= b else (cur >= a or cur < b):
                return True
        else:
            try:
                until = dt.datetime.fromisoformat(l.replace("Z", "+00:00"))
                if not until.tzinfo:
                    until = until.replace(tzinfo=NSK)
                if now_utc < until:
                    return True
            except ValueError:
                pass
    return False


def fmt(n):
    return "—" if n is None else f"{int(round(n)):,}".replace(",", " ")


def signed(n):
    if n is None:
        return ""
    n = int(round(n))
    return f"+{fmt(n)}" if n > 0 else (f"−{fmt(abs(n))}" if n < 0 else "0")


def sum_site(days_map, since_date):
    visits = users = 0
    goals = {}
    for d, row in (days_map or {}).items():
        if d < since_date:
            continue
        visits += row.get("visits", 0)
        users += row.get("users", 0)
        for k, v in (row.get("goals") or {}).items():
            goals[k] = goals.get(k, 0) + v
    return visits, users, goals


def build_message(now=None):
    now = now or dt.datetime.now(NSK)
    today = now.date()
    d7 = (today - dt.timedelta(days=6)).isoformat()
    today_s = today.isoformat()
    yest_s = (today - dt.timedelta(days=1)).isoformat()

    reels = read_json("reels.json")
    account = read_json("account.json")
    site = read_json("site.json")
    vk = read_json("vk.json")
    tt = read_json("tiktok.json")
    yt = read_json("youtube.json")

    lines = [f"<b>Штаб @fitness_savtsov · {today:%d.%m.%Y}</b>"]

    # 1. Главная воронка /racion/ (A/B 490 vs 1 490, тест с 14.12)
    rac = site.get("racion") or {}
    if rac.get("days") or (rac.get("ab") or {}).get("ok"):
        r_start = rac.get("start_date") or "2026-12-14"
        rv_all, ru_all, _ = sum_site(rac.get("days"), r_start)
        rv_today = ((rac.get("days") or {}).get(today_s) or {}).get("visits", 0)
        rch = rac.get("channels") or {}
        rig = sum_site(rch.get("ig"), r_start)[0]
        rvk = sum_site(rch.get("vk"), r_start)[0]
        rtt = sum_site(rch.get("tt"), r_start)[0]
        rsr = sum_site(rch.get("search"), r_start)[0]
        tt_part = f" · TT {fmt(rtt)}" if rtt else ""
        lines.append("")
        lines.append("<b>Воронка /racion/ (A/B 490 vs 1 490, с 14.12):</b>")
        lines.append(
            f"• Визиты (Метрика): <b>{fmt(rv_all)}</b> (сегодня +{fmt(rv_today)}) · "
            f"IG {fmt(rig)} · VK {fmt(rvk)}{tt_part} · Поиск {fmt(rsr)}"
        )
        ab = rac.get("ab") or {}
        if ab.get("ok"):
            tot = ab.get("total") or {}
            v490 = (ab.get("variants") or {}).get("490") or {}
            v1490 = (ab.get("variants") or {}).get("1490") or {}
            lines.append(
                f"• Живые (D1): просм. <b>{fmt(tot.get('view', 0))}</b> → квиз {fmt(tot.get('quiz_start', 0))} → "
                f"расчёт {fmt(tot.get('calc', 0))} → бот {fmt(tot.get('bot_open', 0))} → "
                f"оффер {fmt(tot.get('offer_open', 0))} → оплата <b>{fmt(tot.get('paid', 0))}</b> ({fmt(tot.get('rev', 0))} ₽)"
            )
            lines.append(
                f"• Сплит: 490 ₽ ({fmt(v490.get('view', 0))} просм. / {fmt(v490.get('paid', 0))} опл.) vs "
                f"1 490 ₽ ({fmt(v1490.get('view', 0))} просм. / {fmt(v1490.get('paid', 0))} опл.)"
            )

    # 2. Доп. воронка /start/ (с 10.12) и общие визиты сайта
    if site.get("days"):
        tv, tu, tg = sum_site(site["days"], TEST_START)
        _, _, tg_today = sum_site(site["days"], today_s)
        sv = tg.get("start_view", 0)
        tg_total = tg.get("tg_audit", 0) + tg.get("tg_club", 0) + tg.get("tg_trainers", 0) + tg.get("tg_coaching", 0)
        lines.append("")
        lines.append(f"<b>Воронка /start/ (с 10.12):</b>")
        lines.append(f"• Открыли /start/: <b>{fmt(sv)}</b> (сегодня +{fmt(tg_today.get('start_view', 0))}) · Переходы в TG: <b>{fmt(tg_total)}</b>")
        arch_clicks = tg.get('click_audit', 0) + tg.get('click_club', 0) + tg.get('click_trainers', 0)
        arch_part = f" · архив 10–14.12: {fmt(arch_clicks)}" if arch_clicks else ""
        lines.append(
            f"• Выбор: Ведение {fmt(tg.get('click_coaching', 0))} · Статьи {fmt(tg.get('click_articles', 0))}{arch_part}"
        )

        # Источники за 7 дней
        v7, u7, _ = sum_site(site["days"], d7)
        ch = site.get("channels") or {}
        ig_v7 = sum_site(ch.get("ig"), d7)[0]
        vk_v7 = sum_site(ch.get("vk"), d7)[0]
        sr_v7 = sum_site(ch.get("search"), d7)[0]
        lines.append("")
        lines.append(f"<b>Сайт (7 дн):</b> {fmt(v7)} виз. ({fmt(u7)} уник.) · IG {fmt(ig_v7)} · VK {fmt(vk_v7)} · Поиск {fmt(sr_v7)}")

    # 2. Instagram
    if account.get("days") or reels:
        ig_days = {k: v for k, v in (account.get("days") or {}).items() if k >= d7}
        ig_views7 = sum((v.get("views") or 0) for v in ig_days.values())
        ig_pv7 = sum((v.get("profile_views") or 0) for v in ig_days.values())
        ig_fol = (reels.get("account") or {}).get("followers_count") or reels.get("followers_count")
        ig_yest = (account.get("days") or {}).get(yest_s) or {}
        lines.append(
            f"<b>Instagram (7 дн):</b> {fmt(ig_views7)} просм. · в профиль {fmt(ig_pv7)} · "
            f"подписчиков {fmt(ig_fol)}" + (f" (вчера {fmt(ig_yest.get('views'))} просм.)" if ig_yest.get("views") else "")
        )

    # 3. ВКонтакте
    if vk.get("group"):
        g = vk["group"]
        mh = vk.get("members_history") or {}
        keys = sorted(k for k in mh if k >= d7)
        delta = (mh[keys[-1]] - mh[keys[0]]) if len(keys) >= 2 else None
        vk_days7 = {k: v for k, v in (vk.get("days") or {}).items() if k >= d7}
        vk_reach7 = sum((v.get("reach") or 0) for v in vk_days7.values()) if vk_days7 else None
        part = f"<b>ВК (savtsov_m):</b> {fmt(g.get('members_count'))} подп."
        if delta is not None:
            part += f" ({signed(delta)} за 7 дн)"
        if vk_reach7 is not None:
            part += f" · охват {fmt(vk_reach7)}"
        lines.append(part)

    # 4. TikTok
    if tt and tt.get("followers") is not None:
        td = tt.get("days") or {}
        tkeys = sorted(k for k in td if k >= d7)
        tdelta = (td[tkeys[-1]].get("followers", 0) - td[tkeys[0]].get("followers", 0)) if len(tkeys) >= 2 else None
        uname = (tt.get("profile") or {}).get("username") or "trener_savtsov"
        tpart = f"<b>TikTok (@{html.escape(uname)}):</b> {fmt(tt.get('followers'))} подп."
        if tdelta is not None:
            tpart += f" ({signed(tdelta)} за 7 дн)"
        tpart += f" · {fmt(tt.get('hearts'))} лайков · {fmt(tt.get('videos_count'))} видео"
        lines.append(tpart)

    # 5. YouTube
    if yt:
        if yt.get("status") == "active":
            lines.append(f"<b>YouTube:</b> {fmt(yt.get('subscribers'))} подп. · {fmt(yt.get('views_total'))} просм.")
        else:
            lines.append(f"<b>YouTube:</b> ждём апелляцию ({html.escape(yt.get('appeal_case', ''))})")

    return "\n".join(lines)


def send_telegram(text, token):
    params = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
        "reply_markup": json.dumps({"inline_keyboard": [[{"text": "Открыть сквозной дашборд", "url": DASHBOARD_URL}]]}),
    }
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        res = json.loads(e.read().decode("utf-8", errors="replace") or "{}")
    if not res.get("ok"):
        raise RuntimeError(f"Telegram API error: {res.get('description')}")


def main():
    msg = build_message()
    if DRY:
        print(msg)
        return 0
    if os.environ.get("FORCE_SEND") != "1" and is_quiet(dt.datetime.now(dt.timezone.utc)):
        print("[digest] тихий режим — пропуск отправки")
        return 0
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("[digest] TELEGRAM_BOT_TOKEN не задан — пропуск отправки")
        return 0
    send_telegram(msg, token)
    print("[digest] сводка отправлена")
    return 0


if __name__ == "__main__":
    sys.exit(main())
