"""Botuna Telegram-da istənilən mesaj yaz, sonra bunu işə sal:
    TELEGRAM_BOT_TOKEN=... python radar/get_chat_id.py
Çıxan rəqəm sənin TELEGRAM_CHAT_ID-indir."""
import json, os, ssl, urllib.request
import certifi

token = os.environ["TELEGRAM_BOT_TOKEN"]
with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20, context=ssl.create_default_context(cafile=certifi.where())) as r:
    data = json.load(r)
chats = {u["message"]["chat"]["id"]: u["message"]["chat"].get("first_name", "") for u in data.get("result", []) if "message" in u}
if not chats:
    print("Mesaj tapılmadı. Əvvəlcə Telegram-da botuna 'salam' yaz, sonra yenidən işə sal.")
for cid, name in chats.items():
    print(f"TELEGRAM_CHAT_ID = {cid}   ({name})")
