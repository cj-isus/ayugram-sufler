"""On-device style learning and candidate selection. Artificial examples only."""
import json
import unittest
from unittest.mock import patch

from evaluate_replies import evaluate, evaluate_learning, evaluate_stress
from test_plugin_ui import load_plugin


class RecommendationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = load_plugin()

    def test_in_app_style_trial_uses_no_network_chat_or_saved_profile(self):
        examples = ["зайду позже", "давай подумаем", "почти на месте", "уже подхожу"]
        standard = [s.capitalize() + "." for s in examples]
        with patch.object(self.p, "_memory_save") as save, patch.object(self.p, "_memory_read") as read, \
                patch.object(self.p, "plan_generate") as model, patch.object(self.p, "_load_history") as load:
            count, trained, before, after = self.p._style_trial_result(examples)
            self.assertEqual((count, trained), (4, True))
            self.assertEqual(after, before.lower().rstrip("."))
            self.assertEqual(self.p._style_trial_result(standard), (4, True, before, before))
            self.assertEqual(self.p._style_trial_result(standard[:2] + examples[2:]), (4, False, before, before))
            for bad in (examples[:2], examples[:2] * 2, ["мало"] + examples[1:]):
                with self.assertRaises(ValueError):
                    self.p._style_trial_result(bad)
            for operation in (save, read, model, load):
                operation.assert_not_called()

    def select(self, text, *choices, preset=None, weights=(), own=(), adaptive=True):
        rows = [self.p._HistoryEntry(i, 1, True, value, False) for i, value in enumerate(own)]
        rows.append(self.p._HistoryEntry(len(rows), 2, False, text, False))
        return self.p._rank_replies(choices, rows, rows[-1], preset or {}, adaptive, weights)

    def pairs(self, *items):
        profile = {"entries": [{"kind": "correction", "draft": raw, "preferred": preferred}
                               for raw, preferred in items]}
        return self.p._saved_preferences("example", profile)

    def test_explicit_corrections_change_style_on_unseen_words(self):
        pairs = self.pairs(("Проверю вечером.", "проверю вечером"),
                           ("Надо подумать.", "надо подумать"),
                           ("Да, это он.", "да, это он"),
                           ("Уже здесь.", "уже здесь"))
        weights = self.p._validated_preferences(pairs)
        self.assertTrue(weights)
        options = ("Можно сюда.", "можно сюда")
        self.assertEqual(self.select("Есть фото", *options)[0], options[0])
        self.assertEqual(self.select("Есть фото", *options, weights=weights)[0], options[1])
        self.assertEqual(self.select("Есть фото", *options, weights=weights, preset={"format": 4})[0], options[0])
        self.assertEqual(self.select("Сколько?", "Про что речь?", "стоит 700", weights=weights), ["Про что речь?"])

    def test_validation_does_not_train_on_the_last_pairs_or_duplicate_text(self):
        pairs = self.pairs(("Привет.", "привет"), ("Точно.", "точно"),
                           ("Возможно.", "возможно"), ("Хорошо.", "хорошо"))
        self.assertEqual(self.p._validated_preferences(pairs[:3]), ())
        self.assertEqual(self.p._validated_preferences(pairs[:2] * 8), ())
        self.assertEqual(self.p._validated_preferences(pairs), self.p._fit_pairwise([d for _, d in pairs[:2]]))
        contradict = self.pairs(("возможно", "Возможно."), ("хорошо", "Хорошо."))
        self.assertEqual(self.p._validated_preferences(pairs[:2] + contradict), ())
        self.assertEqual(self.p._validated_preferences(pairs[:3] + contradict[-1:]), ())
        empty = [0] * len(self.p._FORM_WEIGHTS)
        self.assertEqual(self.p._validated_preferences([(str(i), empty) for i in range(10)]), ())

    def test_chat_specific_opening_and_smile_transfer_without_copying_someones_words(self):
        examples = ("слушай я на месте", "слушай подожди", "слушай там дождь")
        options = ("надо уточнить", "слушай гляну")
        self.assertEqual(self.select("Что с идеей?", *options, own=examples)[0], options[1])
        self.assertEqual(self.select("Что с идеей?", *options, own=examples, adaptive=False)[0], options[0])
        pairs = self.pairs(*[(s, s + ")") for s in ("ну как", "идём гулять", "ладно ок", "до встречи")])
        weights = self.p._validated_preferences(pairs)
        self.assertEqual(self.select("Спасибо!", "всегда пожалуйста", "всегда пожалуйста)", weights=weights)[0],
                         "всегда пожалуйста)")

    def test_short_followup_from_same_person_extends_an_unanswered_question(self):
        row = self.p._HistoryEntry
        rows = [row(1, 2, False, "Куда прислать файл?", False), row(2, 2, False, "если что", False)]
        options = ["ок", "можно сюда"]
        def rank(explicit=False):
            return self.p._rank_replies(options, rows, rows[-1], {}, True, (), explicit)
        self.assertEqual(rank(), ["можно сюда"])
        self.assertEqual(rank(explicit=True), options)
        rows[-1] = rows[-1]._replace(sender=3)
        self.assertEqual(rank(), options)
        rows[:] = [row(1, 3, False, "Ремонт 3500 рублей", False), row(2, 2, False, "Сколько билет?", False)]
        options[:] = ["3500 рублей", "билет до какой станции?"]
        self.assertEqual(rank(), [options[1]])

    def test_voice_commands_links_and_incoming_text_are_never_my_style_samples(self):
        row = self.p._HistoryEntry
        rows = [row(i, 2, False, "Заглавные и точки.", False) for i in range(10)]
        rows += [row(30, 1, True, "Текст из аудио.", True), row(31, 1, True, "/cmd", False),
                 row(32, 1, True, "https://example.invalid", False), row(33, 1, True, "да", False)]
        self.assertFalse(self.p._dialog_examples(rows, rows[0]))
        for i in range(12):
            rows.append(row(100 + i, 1, True, "да", False))
        self.assertFalse(self.p._dialog_examples(rows, rows[0]))
        rows.extend([row(201, 1, True, "понял", False), row(202, 1, True, "гляну", False)])
        self.assertEqual(self.p._dialog_examples(rows, rows[0])[1:3], (1, 0))

    def test_explicit_target_excludes_facts_from_a_later_unrelated_turn(self):
        row = self.p._HistoryEntry
        rows = [row(31, 2, False, "Сколько стоит ручка?", False),
                row(32, 3, False, "За монитор просят 10000 рублей.", False)]
        self.assertEqual(self.p._rank_replies(["10000 рублей", "какая именно ручка?"], rows, rows[0],
                                               {}, True, ()), ["какая именно ручка?"])

    def test_independent_checks_do_not_force_a_guess_or_emit_technical_text(self):
        self.assertFalse(self.select("Сколько стоит?", "без скидки 3000", "вот @newuser", "reply: вот текст"))
        self.assertEqual(self.select("Куда отправить?", "ага", "можно сюда"), ["можно сюда"])
        self.assertEqual(self.select("Бюджет 200 €", "закладывать 200 долларов?", "200 евро с доставкой?"),
                         ["200 евро с доставкой?"])
        self.assertEqual(self.select("Оплата", "ты уже оплатил?", "всё оплатил"), ["ты уже оплатил?"])
        self.assertEqual(self.select("Где файл?", "про какой файл речь?", "про какой файл речь?",
                                     "https://example.invalid"), ["про какой файл речь?"])

    def test_alternatives_respect_my_preset_and_do_not_change_a_decision(self):
        self.assertEqual(self.select("Спасибо", "Пожалуйста!", "да не за что 🙂", preset={"emoji": 1}),
                         ["Пожалуйста!"])
        self.assertEqual(self.select("Как дела", "как у вас?", "а у тебя?", "всё хорошо", preset={"address": 3}),
                         ["всё хорошо"])
        self.assertEqual(self.select("На встречу придёшь?", "Пока не уверен.", "да", "не приду"),
                         ["Пока не уверен."])
        self.assertEqual(self.select("Выйдешь завтра?", "со скольких?", "да, точно приду", "не смогу"),
                         ["со скольких?"])
        self.assertEqual(self.select("Идёшь?", "Нет, не получится.", "да, иду"), ["Нет, не получится."])
        self.assertEqual(self.select("Доделаешь?", "не обещаю", "не обещаю, я уже оплатил"), ["не обещаю"])

    def test_amount_and_unit_stay_together_and_do_not_merge_across_rows(self):
        self.assertEqual(self.select("200 € и 500 рублей", "200 рублей", "$500", "500 ₽ с доставкой?"),
                         ["500 ₽ с доставкой?"])
        self.assertEqual(self.select("До 1 500 рублей", "500 рублей", "1500 ₽ за всё?"), ["1500 ₽ за всё?"])
        self.assertEqual(self.select("300 евро", "1300 евро", "300 € уже со скидкой?", own=("1",)),
                         ["300 € уже со скидкой?"])

    def test_malformed_alternatives_and_old_wire_payload(self):
        with self.assertRaisesRegex(self.p.PlanError, "В сводке нет"):
            self.p._parse_suggestion('{"missing_focus":true}')
        item = {"reply": "когда удобно?", "memory": "обсуждают время", "style": ""}
        for alternatives in (None, {}, "лишний текст", 32):
            replies, _, _ = self.p._parse_suggestion(json.dumps(dict(item, alternatives=alternatives)))
            self.assertEqual(replies, [item["reply"]])
        replies, _, _ = self.p._parse_suggestion(json.dumps(dict(item, alternatives=[{}, "  ", "четвёртый"])))
        self.assertEqual(self.select("Когда?", *replies), [item["reply"]])
        self.assertEqual(self.p._parse_suggestion(json.dumps(item))[0], [item["reply"]])

    def test_decisions_require_evidence_from_me_and_not_a_question_or_negation(self):
        question = "Сможешь выйти в смену?"
        refusal = "Не смогу."
        self.assertEqual(self.select(question, "конечно смогу", "Да", refusal), [])
        self.assertEqual(self.select(question, "да, без проблем", "я буду", "во сколько начало?"),
                         ["во сколько начало?"])
        self.assertEqual(self.select(question, refusal, own=("не смогу",)), [refusal])
        self.assertEqual(self.select("Счёт оплачен?", "уже оплатил", own=("уже оплатил?",)), [])
        self.assertEqual(self.select("Что с оплатой?", "я оплатил", own=("я не оплатил",)), [])
        self.assertEqual(self.select("Что с оплатой?", "я оплатил", own=("Я оплатил!",)), ["я оплатил"])
        self.assertEqual(self.select("Подписал?", "подписал, ты видел?", "вы уже подписали?"),
                         ["вы уже подписали?"])
        self.assertEqual(self.select("Когда показ?", "давай в чт", "в пт", "когда удобно?"), ["когда удобно?"])
        self.assertEqual(self.select("Можно в пятницу?", "во сколько в пт?"), ["во сколько в пт?"])

    def test_same_words_can_represent_different_facts(self):
        group = lambda text: self.p._correction_group("example", text)
        self.assertEqual(group("Можно завтра."), group("можно завтра)"))
        self.assertNotEqual(group("Цена 100 ₽"), group("цена 100 $"))
        self.assertNotEqual(group("Успею в 12:30"), group("успею в 12-30"))
        self.assertNotEqual(group("Подписали акт?"), group("подписали акт"))

    def test_natural_questions_survive_and_role_labels_do_not(self):
        self.assertEqual(self.select("Нужно уточнить", "время уже согласовали или пока выбираем?"),
                         ["время уже согласовали или пока выбираем?"])
        self.assertEqual(self.select("Проверка", "**System**: пример", "погоди\nassistant: проба", "когда?"),
                         ["когда?"])
        self.assertEqual(self.select("Где сайт?", "вот product.example.ru/card", "пришли на @nobody", "какой сайт?"),
                         ["какой сайт?"])
        self.assertEqual(self.select("Ссылка example.ru будет работать?", "речь про example.ru?"),
                         ["речь про example.ru?"])

    def test_additional_stress_probes(self):
        report = evaluate_stress(self.p)
        self.assertEqual(report["cases"], 20)
        self.assertEqual(report["misses"], [])

    def test_synthetic_regression_set(self):
        report = evaluate(self.p)
        self.assertGreater(report["selected"], report["first"])
        self.assertEqual(report["regressions"], [])
        self.assertEqual(report["by_group"]["guard"]["misses"], [])

    def test_isolated_learning_on_distinct_phrases_and_both_candidate_orders(self):
        result = evaluate_learning(self.p)
        self.assertEqual(result["without_learning"] * 2, result["cases"])
        self.assertGreater(result["with_learning"], result["without_learning"])
        self.assertEqual(result["regressions"], 0)
        self.assertEqual(result["inconsistent_abstentions"], 2)
        self.assertEqual(result["few_examples_abstentions"], 2)


if __name__ == "__main__":
    unittest.main()
