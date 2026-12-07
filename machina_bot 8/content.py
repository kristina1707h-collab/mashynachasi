# -*- coding: utf-8 -*-
"""Завантаження блоків і квізів + перевірка лімітів Telegram quiz.
Запуск для перевірки:  python content.py"""
import glob
import json
import os

BASE = os.path.join(os.path.dirname(__file__), "content")
Q_MAX, OPT_MAX, EXPL_MAX = 300, 100, 200


class Content:
    def __init__(self, base=BASE):
        self.blocks = []
        self.quizzes = {}      # id пункту (напр. "1.1", "Т") -> список питань
        self.problems = []
        for path in sorted(glob.glob(os.path.join(base, "quizzes", "*.json"))):
            with open(path, encoding="utf-8") as f:
                for q in json.load(f):
                    self._check(q, path)
                    self.quizzes.setdefault(str(q["block"]), []).append(q)
        for path in sorted(glob.glob(os.path.join(base, "block*.json"))):
            with open(path, encoding="utf-8") as f:
                self.blocks.append(json.load(f))
        self.blocks.sort(key=lambda b: b["block"])
        self.lessons = {}      # no -> (block, lesson)
        for b in self.blocks:
            for les in b["lessons"]:
                self.lessons[les["no"]] = (b, les)

    def _check(self, q, path):
        name = os.path.basename(path)
        if len(q["question"]) > Q_MAX - 10:
            self.problems.append(f"{name}: питання задовге ({len(q['question'])}): {q['question'][:40]}")
        for o in q["options"]:
            if len(o) > OPT_MAX:
                self.problems.append(f"{name}: варіант задовгий: {o[:40]}")
        if len(q.get("explanation", "")) > EXPL_MAX:
            self.problems.append(f"{name}: пояснення >200, буде обрізано: {q['question'][:40]}")
        if not (0 <= q["correct_option_id"] < len(q["options"])) or len(q["options"]) < 2:
            self.problems.append(f"{name}: некоректні варіанти: {q['question'][:40]}")

    # --- доступ ---
    def ready_blocks(self):
        return [b for b in self.blocks if b.get("ready")]

    def block(self, n):
        return next((b for b in self.blocks if b["block"] == n), None)

    def lesson_quiz(self, lesson):
        out = []
        for it in lesson["items"]:
            out += self.quizzes.get(it["id"], [])
        return out

    def levelup_quiz(self, lesson):
        return self.quizzes.get(lesson["levelup"]["id"], [])

    def test_quiz(self, block):
        return self.quizzes.get(block.get("test_key", ""), [])

    def find_item(self, item_id):
        for no, (b, les) in self.lessons.items():
            for i, it in enumerate(les["items"]):
                if it["id"] == item_id:
                    return b, les, i
        return None


if __name__ == "__main__":
    c = Content()
    for b in c.blocks:
        print(f"Блок {b['block']} ready={b.get('ready')} «{b['title']}»")
        for les in b["lessons"]:
            print(f"  Урок {les['no']} «{les['title']}»: пунктів {len(les['items'])}, "
                  f"питань у квізі {len(c.lesson_quiz(les))}, level up {len(c.levelup_quiz(les))}")
        print(f"  тест: {len(c.test_quiz(b))} питань, прохідний {b['pass']}")
    print("ПРОБЛЕМИ:" if c.problems else "Перевірка лімітів Telegram: ОК")
    for p in c.problems:
        print(" -", p)
