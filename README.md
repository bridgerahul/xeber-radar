# Fürsət radarı 📡

Texnologiya dünyasında baş verənləri (yeni AI modellər, Çin, ABŞ, startaplar, liderlərin addımları) izləyir,
Claude ilə **sadə Azərbaycan dilində** izah edir və **Telegram**-a göndərir.

- ⚡ **Təcili xəbər** (önəm 4-5/5): dərhal gəlir — nə oldu, niyə önəmlidir, 💡 fürsət, mənbə linki
- 📋 **İcmal**: 08:00 və 20:00 (Bakı) — qısa məzmun + bölmələr üzrə tam shortlist + günün fürsəti + sözlük
- GitHub Actions-da hər 20 dəqiqədən bir işləyir (kompüter sönülü olsa da)

## Quraşdırma (bir dəfəlik)

1. **Telegram bot:** Telegram-da `@BotFather` → `/newbot` → ad ver → **token**-i götür.
   Sonra öz botuna "salam" yaz və chat ID-ni tap:
   ```
   TELEGRAM_BOT_TOKEN=<token> python radar/get_chat_id.py
   ```
2. **Claude API açarı:** https://platform.claude.com → API Keys → yeni açar (Billing-də balans olmalıdır).
3. **GitHub secrets:** repo → Settings → Secrets and variables → Actions → bu üçünü əlavə et:
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`
4. **Sınaq:** repo → Actions → "Fürsət radarı" → Run workflow (`check`, sonra `digest`).

## Ayarlar — `config.yaml`

- `alert_min_importance`: 5 etsən yalnız ən böyük xəbərlər dərhal gəlir
- `people`, `keywords`, `feeds`: adam, söz, mənbə əlavə et / sil

## Lokal sınaq

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python radar/main.py check --dry-run --no-ai   # yalnız lentlər
.venv/bin/python radar/main.py check --dry-run           # + Claude (ANTHROPIC_API_KEY lazımdır)
```

## Xərc

Claude Opus 5.6 yalnız yeni xəbər olanda çağırılır, bir dəfədə ən çox 40 xəbər. Təxminən gündə $1-3.
GitHub Actions: private repoda ayda 2000 dəqiqə pulsuzdur. Hər işləmə ~1 dəq çəkir, ayda ~2200 işləmə olur,
yəni limit keçilə bilər. Belə olsa, ya repo-nu public et (pulsuz və limitsiz), ya da cron-u `*/30` et.
