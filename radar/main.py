"""Xəbər radarı: texnologiya xəbərlərini izləyir, Claude ilə sadə Azərbaycan dilində
izah edir və Telegram-a göndərir.

Rejimlər:
  check   — yeni xəbərləri yoxla; vacib olanları dərhal göndər, qalanını icmala yığ
  digest  — yığılmış xəbərlərdən gündəlik icmal göndər

Lokal sınaq:
  python radar/main.py check --dry-run          # Telegram-a göndərmir, ekrana yazır
  python radar/main.py check --dry-run --no-ai  # Claude-u da çağırmır (yalnız lentlər)
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import html
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import certifi
import feedparser
import yaml

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
SEEN_FILE = STATE_DIR / "seen.json"
PENDING_FILE = STATE_DIR / "pending.json"
ALERTED_FILE = STATE_DIR / "alerted.json"
LAST_DIGEST_FILE = STATE_DIR / "last_digest.json"

MODEL = "claude-opus-5-6"
USER_AGENT = "Mozilla/5.0 (compatible; news-radar/1.0)"
BAKU = timezone(timedelta(hours=4))
SSL_CTX = ssl.create_default_context(cafile=certifi.where())

CATEGORY_LABELS = {
    "ai_models": "🤖 Yeni AI modellər",
    "china": "🇨🇳 Çin",
    "usa": "🇺🇸 ABŞ",
    "startups": "💰 Startap və investisiya",
    "people": "🗣 Liderlər nə deyir",
    "other": "📌 Digər",
}

SYSTEM_PROMPT = """Sən texnologiya xəbərlərini izah edən redaktorsan. Oxucu Azərbaycandadır, ağıllıdır, \
amma texnologiya dünyasını yaxından izləmir: şirkətləri, modelləri, adamları tanımaya bilər.

Necə yazmalı:
- Azərbaycan dilində, canlı və aydın yaz — dosta danışırmış kimi, rəsmi hesabat kimi yox.
- Oxucu heç nə bilmir deyə düşün: şirkəti, adamı, məhsulu ilk dəfə çəkəndə yarım cümlə ilə kim/nə \
olduğunu de (məs. "DeepSeek — Çinin ən güclü AI şirkətlərindən biri").
- Kontekst ver: bundan əvvəl nə olmuşdu, bu xəbər nəyi dəyişir. Hadisəni böyük mənzərəyə bağla.
- Termin lazımdırsa, mötərizədə sadə izah et.
- Boş, hər xəbərə yapışan cümlələr yazma ("bu önəmli addımdır", "maraqlı olacaq", "izləməyə dəyər"). \
Hər cümlə yeni məlumat versin.
- Oxucuya məsləhət vermə, "sən nə etməlisən" yazma. Yalnız nə baş verdiyini aydın izah et.
- Yalnız mənbədə olanı de. Rəqəm, tarix, sitat uydurma. Təsdiqlənməyibsə, açıq de: "hələlik şayiədir".
- Şişirtmə, sakit və dəqiq ol."""

ANALYZE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "relevant": {"type": "boolean"},
                    "importance": {"type": "integer"},
                    "category": {"type": "string", "enum": list(CATEGORY_LABELS)},
                    "title_az": {"type": "string"},
                    "summary_az": {"type": "string"},
                    "repeats_alerted": {"type": "boolean"},
                },
                "required": [
                    "id", "relevant", "importance", "category", "title_az",
                    "summary_az", "repeats_alerted",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

ALERT_SCHEMA = {
    "type": "object",
    "properties": {
        "title_az": {"type": "string"},
        "story_az": {"type": "string"},
        "event_date": {"type": "string"},
        "is_fresh": {"type": "boolean"},
    },
    "required": ["title_az", "story_az", "event_date", "is_fresh"],
    "additionalProperties": False,
}

DIGEST_SCHEMA = {
    "type": "object",
    "properties": {
        "tldr": {"type": "array", "items": {"type": "string"}},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": list(CATEGORY_LABELS)},
                    "entries": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "ids": {"type": "array", "items": {"type": "string"}},
                                "text_az": {"type": "string"},
                            },
                            "required": ["ids", "text_az"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["category", "entries"],
                "additionalProperties": False,
            },
        },
        "glossary": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"term": {"type": "string"}, "explain_az": {"type": "string"}},
                "required": ["term", "explain_az"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["tldr", "sections", "glossary"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------- state

def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def now_ts() -> float:
    return time.time()


# ---------------------------------------------------------------- feeds

def google_news(query: str) -> str:
    q = urllib.parse.quote_plus(f"{query} when:1d")
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def expand_feeds(cfg: dict) -> list[dict]:
    feeds = []
    for f in cfg["feeds"]:
        if f["url"] == "PEOPLE_SEARCH":
            people = cfg.get("people", [])
            for i in range(0, len(people), 6):
                chunk = people[i:i + 6]
                query = " OR ".join(f'"{p}"' for p in chunk)
                feeds.append({**f, "url": google_news(query)})
        else:
            feeds.append(f)
    return feeds


def clean_text(raw: str, limit: int = 500) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit]


def fetch_feed(feed: dict) -> list[dict]:
    req = urllib.request.Request(feed["url"], headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as resp:
        data = resp.read()
    parsed = feedparser.parse(data)
    items = []
    for e in parsed.entries:
        link = e.get("link") or ""
        title = clean_text(e.get("title", ""), 300)
        if not link or not title:
            continue
        source = feed["name"]
        if "news.google.com" in feed["url"] and " - " in title:
            # Google News başlığı "Başlıq - Naşir" şəklindədir: əsl naşiri göstər
            title, source = title.rsplit(" - ", 1)
        t = e.get("published_parsed") or e.get("updated_parsed")
        ts = calendar.timegm(t) if t else now_ts()
        items.append({
            "id": hashlib.sha1(link.encode()).hexdigest()[:10],
            "title": title,
            "link": link,
            "source": source,
            "feed": feed["name"],
            "published": ts,
            "summary": clean_text(e.get("summary", "")),
            "always": bool(feed.get("always")),
        })
    return items


def matches_keywords(item: dict, cfg: dict) -> bool:
    text = f"{item['title']} {item['summary']}"
    terms = cfg.get("keywords", []) + cfg.get("people", [])
    for term in terms:
        # Qısa sözlər (AI, GPT) üçün tam söz uyğunluğu, qalanı üçün hərf ölçüsünə həssas olmayan axtarış
        if len(term) <= 3:
            if re.search(rf"\b{re.escape(term)}\b", text):
                return True
        elif term.lower() in text.lower():
            return True
    return False


def collect_new_items(cfg: dict, seen: dict) -> list[dict]:
    first_run = not seen
    max_age = (12 if first_run else cfg.get("max_age_hours", 24)) * 3600
    cutoff = now_ts() - max_age
    found: dict[str, dict] = {}
    titles_seen: set[str] = set()
    for feed in expand_feeds(cfg):
        try:
            items = fetch_feed(feed)
        except Exception as exc:  # bir mənbə xarab olsa, qalanları davam etsin
            print(f"[xəbərdarlıq] {feed['name']}: {exc}", file=sys.stderr)
            continue
        for it in items:
            if it["id"] in seen or it["id"] in found or it["published"] < cutoff:
                continue
            norm = re.sub(r"\W+", " ", it["title"].lower()).strip()
            if norm in titles_seen:
                continue
            if not it["always"] and not matches_keywords(it, cfg):
                continue
            titles_seen.add(norm)
            found[it["id"]] = it
    # Hər lentdən növbə ilə götür ki, bir mənbə (məs. Google News) siyahını doldurmasın
    by_feed: dict[str, list[dict]] = {}
    for it in sorted(found.values(), key=lambda x: x["published"], reverse=True):
        by_feed.setdefault(it["feed"], []).append(it)
    ordered: list[dict] = []
    while any(by_feed.values()):
        for queue in by_feed.values():
            if queue:
                ordered.append(queue.pop(0))
    return ordered


# ---------------------------------------------------------------- Claude

def ask_claude(prompt: str, schema: dict, tools: list | None = None) -> dict | None:
    import anthropic

    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": prompt}]
    extra = {"tools": tools} if tools else {}
    for _ in range(4):  # server alətləri uzun işdə pause_turn qaytara bilər — davam etdiririk
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
            system=SYSTEM_PROMPT,
            messages=messages,
            **extra,
        )
        if response.stop_reason != "pause_turn":
            break
        messages = [messages[0], {"role": "assistant", "content": response.content}]
    if response.stop_reason != "end_turn":
        print(f"[xəbərdarlıq] Claude cavabı istifadə edilmədi: {response.stop_reason}", file=sys.stderr)
        return None
    text = next((b.text for b in reversed(response.content) if b.type == "text"), None)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        print("[xəbərdarlıq] Claude JSON-u oxunmadı", file=sys.stderr)
        return None


def today_baku() -> str:
    return datetime.now(BAKU).strftime("%Y-%m-%d")


def pub_date(it: dict) -> str:
    return datetime.fromtimestamp(it["published"], BAKU).strftime("%Y-%m-%d %H:%M")


def analyze(items: list[dict], cfg: dict, alerted: list[dict]) -> dict[str, dict]:
    topics = "\n".join(f"- {k}: {v}" for k, v in cfg["topics"].items())
    recent = "\n".join(f"- {a['title_az']}" for a in alerted[-60:]) or "(yoxdur)"
    news = "\n\n".join(
        f"[{it['id']}] ({it['source']}, məqalə tarixi: {pub_date(it)})\nBaşlıq: {it['title']}\nMətn: {it['summary']}"
        for it in items
    )
    prompt = f"""Bu gün: {today_baku()} (Bakı vaxtı). Aşağıdakı yeni xəbərləri dəyərləndir.

DİQQƏT: məqalənin yeni olması hadisənin yeni olması demək deyil. Çox vaxt məqalə günlər əvvəl baş vermiş \
hadisəni təkrar yazır, şərh edir və ya gec xəbər verir. Hadisə bu gündən və ya dünəndən əvvəl olubsa \
(mətndə tarix, "keçən həftə", "bir neçə gün əvvəl" və s. varsa, ya da sən onun daha əvvəl olduğunu bilirsənsə), \
importance 3-dən yüksək olmasın.
AMMA köhnə hadisə ilə bağlı bu gün/dünən baş verən YENİ inkişaf təzə hadisədir və adi qaydada qiymətləndirilir: \
yeni fakt və ya rəqəm, rəsmi cavab, dövlət qərarı, məhkəmə, geri çəkilmə, önəmli şəxsin yeni açıqlaması və ya \
fikri. Yalnız köhnəni təkrar danışan, icmal edən və ya şərh edən yazı köhnə sayılır.

Oxucunun maraq dairəsi:
{topics}

Hər xəbər üçün:
- relevant: maraq dairəsinə aiddirmi və həqiqətən YENİ hadisədirmi? Rəy yazısı, icmal, "necə istifadə etməli" \
bələdçisi, reklam, şəxsi həyat/qeybət, artıq həftələr əvvəl olmuş hadisə haqqında yazı = false
- importance 1-5:
  5 = sahəni dəyişən, bu gün baş vermiş böyük hadisə: aparıcı şirkətin yeni əsas AI modeli, böyük dövlət \
qərarı/qadağa, milyardlıq alış, sahəni sarsıdan olay. Ayda bir neçə dəfə olur, nadir ver.
  4 = çox önəmli yeni hadisə; 3 = maraqlı; 2 = kiçik; 1 = əhəmiyyətsiz
- category: ai_models | china | usa | startups | people | other
- title_az: aydın Azərbaycan dilində başlıq (nə baş verdiyini desin)
- summary_az: 1-2 cümlə, kontekstlə: kim kimdir, nə baş verdi, nə dəyişir
- repeats_alerted: bu xəbər artıq göndərilmiş xəbərlərdən birini sadəcə təkrarlayırsa true. \
Eyni mövzuda yeni inkişafdırsa (yeni fakt, cavab, qərar, açıqlama) false

Artıq göndərilmiş təcili xəbərlər:
{recent}

Xəbərlər:
{news}"""
    result = ask_claude(prompt, ANALYZE_SCHEMA)
    if result is None:
        return {}
    return {r["id"]: r for r in result.get("items", [])}


def write_alert(item: dict, a: dict) -> dict | None:
    prompt = f"""Bu gün: {today_baku()} (Bakı vaxtı). Bu xəbər haqqında Telegram üçün qısa izah yaz.

Əvvəlcə web_fetch ilə məqaləni oxu. Açılmasa (bağlıdır, yönləndirmədir), web_search ilə eyni hadisəni \
etibarlı mənbədə tap. Yazını yalnız oxuduğun faktlara əsaslandır.

- title_az: aydın başlıq, nə baş verdiyini desin
- story_az: 4-6 cümlə, bir və ya iki abzas. Kim kimdir, əvvəl nə olmuşdu, indi nə baş verdi, \
bu nəyi dəyişir. Konkret faktlar (rəqəm, ad, tarix) varsa, işlət. Siyahı və başlıqlar yox, axıcı mətn.
- event_date: bu məqalənin xəbər verdiyi ən son yeniliyin tarixi (YYYY-MM-DD), məqalənin özünün yox. \
Bilinmirsə boş.
- is_fresh: məqalədə bu gün və ya dünən baş vermiş yeni bir şey varsa true. Bu, köhnə hadisə ilə bağlı \
yeni inkişaf da ola bilər: yeni fakt, rəsmi cavab, qərar, önəmli şəxsin yeni açıqlaması və ya fikri. \
Onda story_az-da əvvəlcə köhnə hadisəni bir cümlə ilə xatırlat, sonra yeniliyi danış. \
Məqalə yalnız köhnə hadisəni təkrar danışır və ya şərh edirsə false.

Mənbə: {item['source']}
Məqalə tarixi: {pub_date(item)}
Başlıq: {item['title']}
Qısa təsvir: {item['summary']}
Link: {item['link']}"""
    tools = [
        {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 2, "max_content_tokens": 12000},
        {"type": "web_search_20260318", "name": "web_search", "max_uses": 2},
    ]
    return ask_claude(prompt, ALERT_SCHEMA, tools=tools)


def build_digest(pending: list[dict]) -> dict | None:
    news = "\n\n".join(
        f"[{p['id']}] ({p['source']}, önəm {p.get('importance', '?')})\n{p.get('title_az') or p['title']}\n"
        f"{p.get('summary_az') or p['summary']}"
        for p in pending
    )
    prompt = f"""Aşağıdakı xəbərlərdən gündəlik icmal hazırla.

- tldr: günün ən önəmli 3-5 hadisəsi, hər biri 1 sadə cümlə
- sections: kateqoriyalar üzrə qısa siyahı (tam əhatəli shortlist). Eyni hadisəni yazan bir neçə xəbəri \
birləşdir (ids-də hamısını göstər). Hər entry 1-2 aydın cümlə, kontekstlə (kim kimdir, nə dəyişir). \
Ən önəmlilər yuxarıda. Önəmi 1-2 olan, qeybət və mənasız xəbərləri at. Boş kateqoriya göstərmə.
- glossary: icmalda keçən, yeni başlayan üçün çətin 0-4 termin və sadə izahı

Xəbərlər:
{news}"""
    return ask_claude(prompt, DIGEST_SCHEMA)


# ---------------------------------------------------------------- Telegram

def esc(s: str) -> str:
    return html.escape(s or "", quote=False)


def split_message(text: str, limit: int = 3900) -> list[str]:
    parts, cur = [], ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > limit and cur:
            parts.append(cur)
            cur = ""
        cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        parts.append(cur)
    return parts


def send_telegram(text: str, dry_run: bool, preview: bool = False) -> None:
    if dry_run:
        print("=" * 60)
        print(re.sub(r"<[^>]+>", "", text))
        return
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    for part in split_message(text):
        body = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": part,
            "parse_mode": "HTML",
            "disable_web_page_preview": "false" if preview else "true",
        }).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
        with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as resp:
            resp.read()
        time.sleep(0.5)


def format_alert(item: dict, a: dict, text: dict) -> str:
    return (
        f"⚡ <b>{esc(text['title_az'])}</b>\n"
        f"<i>{CATEGORY_LABELS.get(a['category'], '')}</i>\n\n"
        f"{esc(text['story_az'])}\n\n"
        f'🔗 <a href="{esc(item["link"])}">{esc(item["source"])}</a>'
    )


def format_digest(d: dict, by_id: dict[str, dict], label: str) -> str:
    out = [f"📋 <b>Xəbər radarı — {label} icmalı</b>"]
    if d.get("tldr"):
        out.append("<b>Qısa məzmun</b>\n" + "\n".join(f"• {esc(t)}" for t in d["tldr"]))
    for sec in d.get("sections", []):
        if not sec.get("entries"):
            continue
        rows = []
        for e in sec["entries"]:
            links = [by_id[i] for i in e["ids"] if i in by_id]
            refs = " ".join(f'<a href="{esc(x["link"])}">[{esc(x["source"])}]</a>' for x in links[:3])
            rows.append(f"• {esc(e['text_az'])} {refs}".rstrip())
        out.append(f"<b>{CATEGORY_LABELS.get(sec['category'], sec['category'])}</b>\n" + "\n".join(rows))
    if d.get("glossary"):
        out.append("📖 <b>Sözlük</b>\n" + "\n".join(
            f"• <b>{esc(g['term'])}</b> — {esc(g['explain_az'])}" for g in d["glossary"]))
    return "\n\n".join(out)


# ---------------------------------------------------------------- modes

def run_check(cfg: dict, dry_run: bool, no_ai: bool, send_alerts: bool = True) -> None:
    seen = load_json(SEEN_FILE, {})
    pending = load_json(PENDING_FILE, [])
    alerted = load_json(ALERTED_FILE, [])

    items = collect_new_items(cfg, seen)
    print(f"Yeni namizəd xəbər: {len(items)}")
    limit = cfg.get("max_items_per_run", 240)
    batch, rest = items[:limit], items[limit:]
    ts = now_ts()

    # limitdən artıq olanlar ötürülür ki, xərc artmasın
    for it in rest:
        seen[it["id"]] = ts

    if no_ai:
        for it in batch:
            print(f"- [{it['source']}] {it['title']}\n  {it['link']}")
        return

    if batch:
        # Claude-a 40-lıq hissələrlə göndərilir
        results = {}
        done = []
        for i in range(0, len(batch), 40):
            part = batch[i:i + 40]
            r = analyze(part, cfg, alerted)
            if r:
                results.update(r)
                done += part
            else:
                print("Claude bu hissəyə cavab vermədi; növbəti dəfə yenidən yoxlanacaq.")
        batch = done
        sent = 0
        for it in sorted(batch, key=lambda x: -results.get(x["id"], {}).get("importance", 0)):
            seen[it["id"]] = ts
            a = results.get(it["id"])
            if not a or not a["relevant"]:
                continue
            pending.append({**it, **a})
            if (a["importance"] >= cfg.get("alert_min_importance", 4)
                    and send_alerts
                    and not a["repeats_alerted"]
                    and sent < cfg.get("max_alerts_per_run", 5)):
                text = write_alert(it, a)
                if text is None:
                    continue
                if not text["is_fresh"]:
                    print(f"Köhnə hadisə ({text['event_date'] or '?'}), göndərilmədi: {text['title_az']}")
                    alerted.append({"title_az": text["title_az"], "ts": ts})
                    continue
                send_telegram(format_alert(it, a, text), dry_run, preview=True)
                alerted.append({"title_az": text["title_az"], "ts": ts})
                sent += 1
        print(f"Göndərilən təcili xəbər: {sent}")

    # köhnə qeydləri təmizlə
    week = ts - 7 * 86400
    seen = {k: v for k, v in seen.items() if v > week}
    alerted = [a for a in alerted if a["ts"] > ts - 14 * 86400]
    pending = [p for p in pending if p["published"] > ts - 36 * 3600]
    if not dry_run:
        save_json(SEEN_FILE, seen)
        save_json(PENDING_FILE, pending)
        save_json(ALERTED_FILE, alerted)


def run_digest(dry_run: bool, label: str | None = None) -> None:
    pending = load_json(PENDING_FILE, [])
    if not pending:
        print("İcmal üçün xəbər yoxdur.")
        return
    pending.sort(key=lambda p: -p.get("importance", 0))
    pending = pending[:80]
    d = build_digest(pending)
    if d is None:
        print("İcmal hazırlanmadı; xəbərlər növbəti icmala saxlanılır.")
        return
    if label is None:
        label = "səhər" if datetime.now(BAKU).hour < 16 else "axşam"
    send_telegram(format_digest(d, {p["id"]: p for p in pending}, label), dry_run)
    if not dry_run:
        save_json(PENDING_FILE, [])


WEEKLY_SCHEMA = {
    "type": "object",
    "properties": {
        "intro_az": {"type": "string"},
        "stories": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title_az": {"type": "string"},
                    "text_az": {"type": "string"},
                    "ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title_az", "text_az", "ids"],
                "additionalProperties": False,
            },
        },
        "briefs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": list(CATEGORY_LABELS)},
                    "text_az": {"type": "string"},
                    "ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["category", "text_az", "ids"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["intro_az", "stories", "briefs"],
    "additionalProperties": False,
}


def week_items(days: int = 7) -> list[dict]:
    """Son N gündə yığılmış bütün xəbərləri git tarixçəsindən topla (icmal göndərəndə silinirlər)."""
    found: dict[str, dict] = {}
    commits = subprocess.run(
        ["git", "log", f"--since={days} days ago", "--format=%H", "--", "state/pending.json"],
        cwd=ROOT, capture_output=True, text=True,
    ).stdout.split()
    for c in commits:
        raw = subprocess.run(["git", "show", f"{c}:state/pending.json"], cwd=ROOT,
                             capture_output=True, text=True).stdout
        try:
            for it in json.loads(raw or "[]"):
                found.setdefault(it["id"], it)
        except json.JSONDecodeError:
            continue
    for it in load_json(PENDING_FILE, []):
        found.setdefault(it["id"], it)
    return list(found.values())


def run_weekly(dry_run: bool) -> None:
    items = [i for i in week_items() if i.get("importance", 0) >= 3]
    items.sort(key=lambda p: -p.get("importance", 0))
    items = items[:150]
    print(f"Həftəlik yekun üçün xəbər: {len(items)}")
    if not items:
        return
    news = "\n\n".join(
        f"[{p['id']}] ({p['source']}, önəm {p.get('importance', '?')})\n{p.get('title_az') or p['title']}\n"
        f"{p.get('summary_az') or p.get('what_az') or p['summary']}"
        for p in items
    )
    prompt = f"""Aşağıda bu həftə toplanmış texnologiya xəbərləri var. Onlardan həftənin yekununu yaz.

Oxucu bu xəbərləri izləməyib. Həftəni ona bir dostun danışdığı kimi, rahat oxunan, sadə dildə çatdır.

- intro_az: 3-4 cümlə — bu həftə ümumilikdə nə baş verdi, əsas mənzərə
- stories: həftənin ən önəmli 5-7 hadisəsi. Hər birinə aydın başlıq və 3-5 cümləlik axıcı mətn: \
kim kimdir, nə baş verdi, niyə önəmlidir. Eyni hadisəni yazan xəbərləri birləşdir (ids-də hamısı).
- briefs: qalan diqqətəlayiq xəbərlər, kateqoriya üzrə, hər biri 1 cümlə. 10-15-dən çox olmasın. \
Qeybət, təkrar və əhəmiyyətsizləri at.

Xəbərlər:
{news}"""
    d = ask_claude(prompt, WEEKLY_SCHEMA)
    if d is None:
        print("Həftəlik yekun hazırlanmadı.")
        return
    by_id = {p["id"]: p for p in items}

    def refs(ids: list[str]) -> str:
        links = [by_id[i] for i in ids if i in by_id][:2]
        return " ".join(f'<a href="{esc(x["link"])}">[{esc(x["source"])}]</a>' for x in links)

    out = ["🗓 <b>Həftənin yekunu</b>", esc(d["intro_az"])]
    for n, st in enumerate(d.get("stories", []), 1):
        out.append(f"<b>{n}. {esc(st['title_az'])}</b>\n{esc(st['text_az'])} {refs(st['ids'])}".rstrip())
    briefs: dict[str, list[str]] = {}
    for b in d.get("briefs", []):
        briefs.setdefault(b["category"], []).append(f"• {esc(b['text_az'])} {refs(b['ids'])}".rstrip())
    if briefs:
        out.append("<b>Qısaca digər xəbərlər</b>")
        for cat, rows in briefs.items():
            out.append(f"<i>{CATEGORY_LABELS.get(cat, cat)}</i>\n" + "\n".join(rows))
    send_telegram("\n\n".join(out), dry_run)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["daily", "check", "digest", "test-alert", "weekly"])
    ap.add_argument("--dry-run", action="store_true", help="Telegram-a göndərmə, state yazma")
    ap.add_argument("--no-ai", action="store_true", help="Claude-u çağırma (yalnız check)")
    args = ap.parse_args()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    if args.mode == "weekly":
        run_weekly(args.dry_run)
        return
    if args.mode == "test-alert":
        # Sınaq: yığılmış ən önəmli 2 xəbər üçün təcili mətn yaz və ekrana çıxar (Telegram-a göndərmir)
        pool = load_json(PENDING_FILE, []) or week_items()
        q = os.environ.get("TEST_QUERY", "").lower()
        if q:
            pool = [p for p in pool if q in (p.get("title", "") + p.get("source", "")).lower()]
        pending = sorted(pool, key=lambda p: -p.get("importance", 0))[:2]
        for it in pending:
            text = write_alert(it, it)
            print(f"--- {it['title']} | event_date={text and text['event_date']} is_fresh={text and text['is_fresh']}")
            print(format_alert(it, it, text) if text else "(alınmadı)")
        return
    if args.mode == "daily":
        # Gündə 2 dəfə: yeni xəbərləri yığ və icmal göndər.
        # GitHub cədvəli gecikib-düşə bildiyi üçün hər vaxta bir neçə ehtiyat cədvəl var;
        # bu vaxt üçün icmal artıq göndərilibsə, təkrar göndərilmir.
        label = "səhər" if datetime.now(timezone.utc).hour < 12 else "axşam"
        slot = f"{datetime.now(BAKU).strftime('%Y-%m-%d')} {label}"
        if load_json(LAST_DIGEST_FILE, {}).get("slot") == slot:
            print(f"{slot} icmalı artıq göndərilib.")
            return
        run_check(cfg, args.dry_run, args.no_ai, send_alerts=False)
        if args.no_ai:
            return
        run_digest(args.dry_run, label)
        if not args.dry_run:
            save_json(LAST_DIGEST_FILE, {"slot": slot})
        return
    if args.mode == "check":
        run_check(cfg, args.dry_run, args.no_ai)
    else:
        run_digest(args.dry_run)


if __name__ == "__main__":
    main()
