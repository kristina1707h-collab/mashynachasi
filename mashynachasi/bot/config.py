import os

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
# Главные администраторы (числовые Telegram ID). Права проверяются только по ID.
MAIN_ADMINS = {
    int(x)
    for x in os.getenv("MAIN_ADMIN_IDS", "2008825228,1140859731").replace(" ", "").split(",")
    if x
}
PORT = int(os.getenv("PORT", "10000"))
