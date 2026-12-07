# -*- coding: utf-8 -*-
"""Генерує content/block1.json (готовий) і content/block2.json, block3.json (заготовки).
Після правок запускати:  python build_content.py   (або правити JSON вручну)."""
import json
import os

OUT = os.path.join(os.path.dirname(__file__), "content")


def mission(item_id, pages):
    return (f"Твоя черга ✍️ Місії {item_id} A, B, C — у PDF уроку, стор. {pages}. "
            "Місії D–E — креативні, за бажанням.")


def item(item_id, title, text, pages):
    return {"id": item_id, "title": title, "text": f"{item_id} · {title}\n{text}",
            "mission": mission(item_id, pages)}


block1 = {
    "block": 1,
    "ready": True,
    "title": "Present Simple і Past Simple",
    "pass": 7,
    "test_key": "Т",
    "lessons": [
        {
            "no": 1,
            "title": "Present Simple",
            "intro": ("Урок 1 — Present Simple. Перша зупинка нашої машини часу ⏳ Спершу — коротке відео "
                      "від Валерії: що на нас чекає і як працювати. PDF уроку — нижче, збережи його собі "
                      "(або роздрукуй, якщо любиш писати від руки ✍️)."),
            "items": [
                item("1.1", "Порядок слів", "Англійське речення — це машина 🚗 Водій, двигун, пасажири. Дивись, чому «In Berlin live we» не їде.", "3–4"),
                item("1.2", "Ствердження: звідки -s", "Звідки береться загадкова -s у she works? Підказка: це соло-виступ 🎤", "5–7"),
                item("1.3", "Заперечення", "Вчимося казати «ні». Знайомся з does — помічником з рюкзаком 🎒", "8–9"),
                item("1.4", "Питання", "Do you…? Does she…? І чому Who проходить без черги 🚩", "10–11"),
                item("1.5", "To be — усе разом", "am, is, are — і найпопулярніша помилка «I am live» 💔", "12–13"),
                item("1.6", "Коли вживаємо", "Present Simple — будильник ⏰ Коли його вживати й куди ставити always.", "14–16"),
            ],
            "finish": ("Урок 1 пройдено! 🎉 Proud of you. Тримай шпаргалку уроку — одна сторінка, усе головне. "
                       "Розбір відповідей відкриється завтра о 10:00. Спершу звір себе сам(-а) 😉"),
            "levelup": {
                "id": "1.7",
                "title": "Present Simple для майбутнього",
                "text": ("1.7 · Present Simple для майбутнього\nСекрет: Present Simple вміє говорити про майбутнє. "
                         "Розклади потягів і «when I get home» — дивись відео 🔓"),
                "mission": "Твоя черга ✍️ Місії 1.7 — у PDF уроку 1, стор. 17–18.",
            },
        },
        {
            "no": 2,
            "title": "Past Simple",
            "intro": ("Ненсі прогріла двигун — їдемо в минуле! ⏳ Урок 2 — Past Simple. Хороша новина: "
                      "логіка та сама, що в уроці 1. PDF уроку — нижче."),
            "items": [
                item("2.1", "Правильні дієслова: -ed", "-ed — штамп «виконано» ✅ І лайфхак: чому не «ворк-ед», а «воркт».", "3–4"),
                item("2.2", "Неправильні дієслова", "Бунтарі, які не визнають -ed 😎 Вчимо їх бандами.", "5–7"),
                item("2.3", "Ствердження і заперечення", "Did — квиток у минуле 🎫 і правило однієї мітки.", "8–9"),
                item("2.4", "Питання в минулому", "Did you…? І знову VIP-Who без черги.", "10–11"),
                item("2.5", "Was / were", "Was — сам у човні, were — компанія 🛶", "12–13"),
                item("2.6", "Коли вживаємо Past Simple", "Past Simple — фотоальбом 📸 і слова-підказки минулого.", "14–15"),
            ],
            "finish": ("Урок 2 пройдено — і з ним увесь блок 1! 🎉 Тримай шпаргалку уроку 2. Розбір відповідей — "
                       "завтра о 10:00, а післязавтра — тест блоку, який відкриє бонусні Level up."),
            "levelup": {
                "id": "2.7",
                "title": "Used to",
                "text": ("2.7 · Used to\nUsed to — must-have для життя «до» і «після» переїзду. "
                         "Як колишні: було, але вже ні 😉"),
                "mission": "Твоя черга ✍️ Місії 2.7 — у PDF уроку 2, стор. 16–17.",
            },
        },
    ],
}


def skeleton(block_no, lesson_a, lesson_b):
    """Порожня заготовка блоку. Заповни items (скільки хочеш пунктів) і постав ready=true."""
    def lesson(no):
        return {
            "no": no,
            "title": f"Урок {no} — назва теми",
            "intro": f"Урок {no} — ... (текст відкриття уроку)",
            "items": [],   # приклад: {"id": "%d.1", "title": "...", "text": "...", "mission": "..."}
            "finish": f"Урок {no} пройдено! 🎉 Тримай шпаргалку уроку.",
            "levelup": {"id": f"{no}.7", "title": "Level up", "text": "...", "mission": "..."},
        }
    return {"block": block_no, "ready": False, "title": "Назва блоку", "pass": 7,
            "test_key": f"T{block_no}", "lessons": [lesson(lesson_a), lesson(lesson_b)]}


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for n, data in ((1, block1), (2, skeleton(2, 3, 4)), (3, skeleton(3, 5, 6))):
        path = os.path.join(OUT, f"block{n}.json")
        if n > 1 and os.path.exists(path):
            print("skip (already exists):", path)
            continue
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        print("written", path)
