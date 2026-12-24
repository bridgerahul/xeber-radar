#!/bin/zsh
# Fürsət radarı — bir dəfəlik quraşdırma. İşə sal: ./setup.sh
cd "$(dirname "$0")"
PY=.venv/bin/python

echo ""
echo "=== 1/3  Telegram bot tokeni ==="
echo "@BotFather-in verdiyi tokeni yapışdır (Cmd+V) və Enter bas."
echo "(Yazanda ekranda heç nə görünməyəcək — bu normaldır.)"
while true; do
  read -rs "TOK?Token: "; echo
  if curl -sf "https://api.telegram.org/bot${TOK}/getMe" >/dev/null; then
    echo "✅ Token düzgündür."; break
  fi
  echo "❌ Token işləmədi. Yenidən yapışdır."
done

echo ""
echo "=== 2/3  Chat ID ==="
echo "İndi Telegram-da öz botunu aç və ona 'salam' yaz. Yazdıqdan sonra burada Enter bas."
read -r "?Enter..."
while true; do
  CHAT_ID=$(curl -s "https://api.telegram.org/bot${TOK}/getUpdates" | grep -oE '"chat":\{"id":-?[0-9]+' | tail -1 | grep -oE -- '-?[0-9]+$')
  if [ -n "$CHAT_ID" ]; then echo "✅ Chat ID tapıldı."; break; fi
  echo "❌ Mesaj tapılmadı. Bota 'salam' yaz, sonra Enter bas."
  read -r "?Enter..."
done

echo ""
echo "=== 3/3  Claude API açarı ==="
echo "platform.claude.com-dan kopyaladığın sk-ant-... açarını yapışdır və Enter bas."
while true; do
  read -rs "KEY?API açarı: "; echo
  case "$KEY" in sk-ant-*) break;; esac
  echo "❌ Açar sk-ant- ilə başlamalıdır. Yenidən yapışdır."
done

echo ""
echo "GitHub-a yadda saxlanılır..."
gh secret set TELEGRAM_BOT_TOKEN --body "$TOK" && \
gh secret set TELEGRAM_CHAT_ID --body "$CHAT_ID" && \
gh secret set ANTHROPIC_API_KEY --body "$KEY" || { echo "❌ GitHub-a yazmaq alınmadı."; exit 1; }

curl -s "https://api.telegram.org/bot${TOK}/sendMessage" \
  --data-urlencode "chat_id=${CHAT_ID}" \
  --data-urlencode "text=📡 Fürsət radarı qoşuldu! İlk xəbərlər tezliklə gələcək." >/dev/null

echo ""
echo "🎉 Hazırdır! Telegram-a sınaq mesajı göndərildi. Claude Code-a 'hazır' yaz."
