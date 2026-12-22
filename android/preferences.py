"""Native AyuGram preferences. The chat only reads a snapshot when the panel opens."""
from ui.settings import Divider, Header, Selector, Switch as SettingSwitch, Text


_RECENT_COUNTS = (1, 3, 5, 10, 0)
_HISTORY_COUNTS = (20, 50, 100, 250, 500, 1000)
_DRAFT_MODES = ("menu", "rewrite", "extend", "ask")
_NOTICE_SECONDS = (8, 15, 30, 0)
_RECENT_TITLES = ("Последнее сообщение", "Последние 3 сообщения", "Последние 5 сообщений",
                  "Последние 10 сообщений", "Все сообщения на экране")
_PICKERS = {
    "button_action": ("Если поле пустое", 0, ("Сразу ответ", "С экрана", "Вопрос",
                                     "История чата", "Без выбора", "Панель")),
    "draft_action": ("Если есть текст", 0, ("Выбрать действие", "Переписать", "Дополнить", "Попросить Суфлёра")),
    "notice": ("Кнопки после вставки", 0, ("8 секунд", "15 секунд", "30 секунд", "Только уведомление")),
    "start": ("Первая вкладка", 0, tuple(_TABS.values())),
    "recent": ("Выбор с экрана", 2, ("1 сообщение", "3 сообщения", "5 сообщений", "10 сообщений", "Весь экран")),
    "history": ("Объём истории", 2, tuple(f"{n} сообщений" for n in _HISTORY_COUNTS)),
    "effort": ("Глубина рассуждений", 0, ("Лёгкая", "Средняя", "Глубокая", "Очень глубокая", "Максимальная")),
    "tone": ("Тон", 0, ("По ситуации", "Дружелюбный", "Спокойный", "Деловой", "Прямой",
                      "С юмором", "Сдержанный", "С лёгкой иронией", "Поддерживающий")),
    "length": ("Длина", 0, ("По ситуации", "Одна фраза", "Пара предложений", "Подробно")),
    "language": ("Язык реплики", 0, ("Как в чате", "Русский", "Английский", "Как в моих примерах")),
    "address": ("Обращение", 0, ("Как в чате", "На ты", "На вы", "Без обращения")),
    "emoji": ("Эмодзи", 0, ("Как в чате", "Без эмодзи", "Не больше одного", "Уместны")),
    "format": ("Оформление", 0, ("Как обычно", "С маленькой буквы", "Без точки в конце",
                                 "Строчными и без точки", "Стандартная пунктуация")),
    "analysis": ("Подробность разбора", 0, ("Кратко", "Подробно")),
}
_TOOLS = (
    ("short", "Короче", True), ("soft", "Мягче", True), ("direct", "Прямее", True),
    ("detail", "Подробнее", False), ("friendly", "Дружелюбнее", False),
    ("formal", "Деловее", False), ("proof", "Исправить ошибки", False),
)
_FLAGS = {
    "style": True, "review": False, "pause": False, "voice": True, "button": True, "restyle": True,
    "adaptive": True, "memory": True, "rank": True, "learn_edits": True, "draft_context": True,
    **{"tool_" + key: enabled for key, _, enabled in _TOOLS},
}


def _pref_key(name):
    return "ui_v1_" + name


def _setting_index(plugin, name):
    _, default, items = _PICKERS[name]
    raw = plugin.get_setting(_pref_key(name), default)
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        return default
    return value if 0 <= value < len(items) else default


def _setting_enabled(plugin, name):
    default = _FLAGS[name]
    raw = str(plugin.get_setting(_pref_key(name), default)).strip().lower()
    return {"true": True, "false": False, "1": True, "0": False}.get(raw, default)


def _selector(name):
    text, default, items = _PICKERS[name]
    return Selector(key=_pref_key(name), text=text, default=default, items=list(items))


def _flag(name, label, detail=""):
    return SettingSwitch(key=_pref_key(name), text=label, default=_FLAGS[name], subtext=detail)


_STYLE_AXES = ("tone", "length", "address", "emoji", "format", "language")


def _writing_page(plugin):
    return [
        Text(text="Сохранённые стили", subtext="Свои, Работа и ваши варианты", icon="msg_edit",
             on_click=lambda *_: plugin.open_panel({}, presets_only=True)),
        Divider(),
        Header(text="Базовый стиль"),
        *[_selector(key) for key in _STYLE_AXES],
        Divider(text="Эти значения действуют для стиля «Базовый». Пожелания в чате имеют приоритет."),
        _flag("style", "Учитывать мои примеры", "Применять примеры и личные правила при подготовке реплик."),
        _flag("rank", "Выбирать лучший ответ", "При нажатии ✦ сравнивать до трёх формулировок из одного ответа GPT. Это увеличивает объём ответа."),
        SettingSwitch(key=_pref_key("learn_edits"), text="Учиться на правках", default=True,
                      subtext="Учитывать правки и выбор другого варианта, только если вы отправили его. Проверка при следующем нажатии ✦.",
                      on_change=lambda enabled: None if enabled else _clear_recommendations(plugin)),
        Divider(),
        _selector("analysis"),
        Divider(text="В подробном разборе больше цитат и объяснений по каждому аргументу."),
    ]


def _tools_page():
    return [
        Header(text="Под готовым ответом"),
        *[_flag("tool_" + key, title) for key, title, _ in _TOOLS],
        _flag("restyle", "Сменить стиль"),
        Divider(text="Можно скрыть все кнопки. Ручная правка и вставка в черновик останутся."),
    ]


def _settings_page(plugin):
    def button_changed(enabled):
        if enabled:
            run_on_ui_thread(lambda: _attach_composer(plugin), 100)
        else:
            run_on_ui_thread(lambda: _remove_composer(plugin))
    def memory_changed(enabled):
        if not enabled:
            _drop_channel()
            slot = getattr(plugin, "composer_slot", None)
            if slot is not None:
                _cancel_quick(slot)
            _clear_recommendations(plugin)
    return [
        Text(text="Подписка ChatGPT", subtext="Вход, проверка ответа и лимиты", icon="msg_link",
             on_click=lambda *_: plugin.open_panel({}, account_only=True)),
        Text(text="Мой стиль", subtext="Правила, примеры и правки", icon="msg_edit",
             on_click=lambda *_: plugin.open_panel({}, style_only=True)),
        Divider(),
        Header(text="Быстрый доступ"),
        SettingSwitch(key=_pref_key("button"), text="Кнопка в строке ввода", default=_FLAGS["button"],
                      subtext="Нажмите ✦ для ответа или работы с набранным текстом. Удерживайте для подробной настройки.",
                      on_change=button_changed),
        _selector("button_action"),
        _selector("draft_action"),
        _selector("notice"),
        _selector("history"),
        _selector("effort"),
        _flag("adaptive", "Стиль диалога", "Подстраивать ответ под ваши реплики в этом чате."),
        _flag("voice", "Расшифровки голосовых", "Только готовый текст из AyuGram. Аудио остаётся в чате."),
        Divider(),
        Header(text="В чате"),
        _selector("start"), _selector("recent"),
        Text(text="Как отвечать", subtext="Стили, тон, длина, язык и разбор", icon="msg_discussion",
             create_sub_fragment=lambda: _writing_page(plugin)),
        Text(text="Кнопки правки", subtext="Выберите действия под ответом", icon="msg_reorder",
             create_sub_fragment=_tools_page),
        _flag("draft_context", "Учитывать чат с моим текстом",
              "Добавлять переписку при работе с набранным текстом. В Избранном история по умолчанию выключена."),
        Divider(),
        Header(text="Память и контроль"),
        SettingSwitch(key=_pref_key("memory"), text="Запоминать диалоги", default=True,
                      subtext="Сводка и стиль хранятся на телефоне. Повторный запрос учитывает новые реплики.",
                      on_change=memory_changed),
        Text(text="Очистить память чатов", icon="msg_delete",
             on_click=lambda *_: plugin.open_panel({}, clear_only=True)),
        _flag("review", "Проверять каждый запрос", "Показывать текст перед отправкой в OpenAI, даже при правке."),
        _flag("pause", "Приостановить подсказки", "Временно скрыть кнопку «Подсказать» во всех чатах."),
        Divider(text="Подсказки включаются отдельно в каждом чате через меню ⋯ в Суфлёре. "
                     "Сообщения не отправляются собеседникам автоматически."),
    ]


class _Preferences:
    def __init__(self, plugin):
        self.start = tuple(_TABS)[_setting_index(plugin, "start")]
        recent = _setting_index(plugin, "recent")
        self.limit, self.recent_title = _RECENT_COUNTS[recent], _RECENT_TITLES[recent]
        self.history_limit = _HISTORY_COUNTS[_setting_index(plugin, "history")]
        self.effort = _REASONING_EFFORTS[_setting_index(plugin, "effort")]
        self.voice = _setting_enabled(plugin, "voice")
        self.memory = _setting_enabled(plugin, "memory")
        self.adaptive = _setting_enabled(plugin, "adaptive")
        self.rank = _setting_enabled(plugin, "rank")
        self.learn_edits = (self.rank and self.adaptive and self.memory
                            and _setting_enabled(plugin, "learn_edits"))
        self.style = _setting_enabled(plugin, "style")
        self.review = _setting_enabled(plugin, "review")
        self.tools = tuple(title for key, title, _ in _TOOLS if _setting_enabled(plugin, "tool_" + key))
        self.restyle = _setting_enabled(plugin, "restyle")
        self.brief = _setting_index(plugin, "analysis") == 0
        self.axes = {key: _setting_index(plugin, key) for key in _STYLE_AXES}
        self.writing = _style_descriptions(self.axes)

    def instructions(self, mode, rules, writing=None):
        if mode == "question":
            return rules
        if mode == "analysis" and self.brief:
            rules += (" Весь разбор до готовых реплик уложи в 80–120 слов. "
                      "Под каждым заголовком оставь только главные выводы с короткими опорами на переписку.")
        if writing is None:
            writing = self.writing
        if writing:
            rules += (" Только для готовых реплик используй эти предпочтения, если задание пользователя "
                      "не уточняет иначе. " + ". ".join(writing) + ".")
        return rules
