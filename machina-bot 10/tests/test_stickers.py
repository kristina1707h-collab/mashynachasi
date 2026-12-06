"""Тести стікерпаку: файли, мапінг подій, вибір file_id, створення паку (з фейковим ботом). Запуск: python tests/test_stickers.py"""
import asyncio
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("BOT_TOKEN", "1:test")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from PIL import Image  # noqa: E402  (Pillow є у dev-середовищі; у проді не потрібен)
from aiogram import Bot  # noqa: E402
from aiogram.exceptions import TelegramBadRequest  # noqa: E402
from aiogram.methods import TelegramMethod  # noqa: E402
from aiogram.types import Chat, Message, Sticker, StickerSet, User  # noqa: E402

from app import stickers as SK  # noqa: E402
from app import texts as T  # noqa: E402
from app.common import send_sticker_for  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.services import set_setting  # noqa: E402


def test_files():
    for s in SK.CATALOG:
        p = SK.ASSETS / "stickers" / s.file
        assert p.exists(), p
        im = Image.open(p)
        assert im.size == (512, 512) and im.mode == "RGBA", (s.file, im.size, im.mode)
        assert p.stat().st_size < 512 * 1024, s.file
    assert (SK.ASSETS / "icon_100.png").exists()
    print("ok test_files")


def test_mapping():
    assert len(SK.CATALOG) == 13 and len({s.key for s in SK.CATALOG}) == 13
    used = set(SK.EVENT_STICKER.values())
    assert used == {s.key for s in SK.CATALOG}, f"не використано: {{s.key for s in SK.CATALOG}} - used"   # кожен стікер десь працює
    assert set(T.STICKER_EVENTS) == set(SK.EVENT_STICKER)
    assert SK.pack_name("Machina_Bot") == "mashyna_chasiv_gotit_by_machina_bot"
    assert len(SK.pack_name("x" * 30)) <= 64
    print("ok test_mapping")


class FakeBot(Bot):
    """Бот без мережі: запам'ятовує виклики й повертає правдоподібні відповіді."""
    def __init__(self):
        super().__init__("1:test")
        self.calls: list[tuple[str, dict]] = []
        self.sets: dict[str, int] = {}

    async def __call__(self, method: TelegramMethod, request_timeout=None):
        name = type(method).__name__
        data = method.model_dump(exclude_none=True)
        self.calls.append((name, data))
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="M", username="Machina_Bot")
        if name == "GetStickerSet":
            if method.name not in self.sets:
                raise TelegramBadRequest(method, "STICKERSET_INVALID")
            return StickerSet(name=method.name, title="t", sticker_type="regular",
                              stickers=[Sticker(file_id=f"FID{i}", file_unique_id=f"u{i}", type="regular", width=512,
                                                height=512, is_animated=False, is_video=False)
                                        for i in range(self.sets[method.name])])
        if name == "CreateNewStickerSet":
            self.sets[method.name] = len(method.stickers)
            return True
        if name == "SendSticker":
            return Message(message_id=1, date=datetime.now(), chat=Chat(id=method.chat_id, type="private"))
        return True


async def _run():
    await init_db()
    bot = FakeBot()
    async with SessionLocal() as s:
        # пак ще не створено → стікера нема, send нічого не шле
        await send_sticker_for(bot, s, 5, "welcome")
        assert not any(n == "SendSticker" for n, _ in bot.calls)
        # створення
        name, n, status = await SK.create_pack(bot, s, 777)
        assert (name, n, status) == ("mashyna_chasiv_gotit_by_machina_bot", 13, "created")
        create = next(d for nm, d in bot.calls if nm == "CreateNewStickerSet")
        assert len(create["stickers"]) == 13 and create["stickers"][0]["emoji_list"] == ["👋"]
        assert any(nm == "SetStickerSetThumbnail" for nm, _ in bot.calls)
        # повторний виклик — «already», без повторного створення
        assert (await SK.create_pack(bot, s, 777))[2] == "already"
        assert sum(1 for nm, _ in bot.calls if nm == "CreateNewStickerSet") == 1
        # стікер приходить за замовчуванням
        await send_sticker_for(bot, s, 5, "welcome")
        sent = [d for nm, d in bot.calls if nm == "SendSticker"]
        assert sent and sent[-1]["sticker"] == "FID0" and sent[-1]["protect_content"] is True
        await send_sticker_for(bot, s, 5, "quiz_high")
        assert [d for nm, d in bot.calls if nm == "SendSticker"][-1]["sticker"] == "FID5"   # mission_complete
        # ручне перевизначення важливіше
        await set_setting(s, "sticker:welcome", "CUSTOM")
        await send_sticker_for(bot, s, 5, "welcome")
        assert [d for nm, d in bot.calls if nm == "SendSticker"][-1]["sticker"] == "CUSTOM"
        # вимкнення
        await set_setting(s, "stickers_off", "1")
        before = sum(1 for nm, _ in bot.calls if nm == "SendSticker")
        await send_sticker_for(bot, s, 5, "welcome")
        assert sum(1 for nm, _ in bot.calls if nm == "SendSticker") == before
        # startup_sync на вже існуючому паку
        await SK.startup_sync(bot, s)
        assert (await SK.pack_status(s))[0] == 13
    print("ok test_pack_flow")


if __name__ == "__main__":
    test_files()
    test_mapping()
    asyncio.run(_run())
