"""Editable writing presets are separate from examples, chat contents and one-off edits."""
_BUILTIN_STYLES = (
    {"id": "friends", "name": "Свои", "tone": 1, "length": 1, "address": 1, "format": 3, "emoji": 2},
    {"id": "work", "name": "Работа", "tone": 3, "length": 2, "address": 2, "format": 4, "emoji": 1},
)
_PRESET_LIMIT = 12


def _style_descriptions(values):
    result = []
    for key in _STYLE_AXES:
        title, _, choices = _PICKERS[key]
        index = values.get(key, 0)
        if type(index) is int and 0 < index < len(choices):
            result.append(title + " — " + choices[index].lower())
    return result


def _preset_description(item):
    values = []
    for key in _STYLE_AXES:
        if item.get(key):
            label = _PICKERS[key][2][item[key]]
            if key == "emoji":
                label = ("", "Без эмодзи", "До одного эмодзи", "С эмодзи")[item[key]]
            values.append(label)
    if item.get("note"):
        values.append("свои пожелания")
    return " · ".join(values) or "По ситуации и манере переписки"


def _read_presets(raw, axes):
    base = dict(axes, name="Базовый", id="base")
    data = json.loads(str(raw)) if raw else {}
    rows = data.get("styles", list(_BUILTIN_STYLES))
    if not isinstance(rows, list) or len(rows) > _PRESET_LIMIT:
        raise ValueError
    result = {"base": base}
    for row in rows:
        key = row["id"]
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_]{1,40}", key) or key in result:
            raise ValueError
        cleaned = {"id": key, "name": checked_text(row["name"], "Название", 24)}
        for axis in _STYLE_AXES:
            value = row.get(axis, 0)
            if type(value) is not int or not 0 <= value < len(_PICKERS[axis][2]):
                raise ValueError
            cleaned[axis] = value
        if row.get("note"):
            cleaned["note"] = checked_text(row["note"], "Пожелания", _NOTE_LIMIT)
        result[key] = cleaned
    default = data.get("default", "base")
    return result, default if default in result else "base"


class _ReplyStyles:
    def __init__(self, panel):
        self.panel = panel
        self.key = "reply_styles_v1_" + str(panel.user_id)
        self.damaged = False
        try:
            self.items, self.default = _read_presets(panel.plugin.get_setting(self.key, ""), panel.prefs.axes)
        except (ValueError, KeyError, TypeError, AttributeError):
            self.items, self.default = _read_presets("", panel.prefs.axes)
            self.damaged = True
        self.active = self.items[self.default].copy()

    def save(self, items, default):
        if self.damaged:
            raise ValueError("Не удалось прочитать сохранённые стили. Исходные данные оставлены без изменений.")
        if not self.panel.current():
            raise ValueError("Аккаунт изменился. Откройте настройки заново.")
        raw = json.dumps({"default": default, "styles": [v for k, v in items.items() if k != "base"]},
                         ensure_ascii=False)
        checked, chosen = _read_presets(raw, self.panel.prefs.axes)
        self.panel.plugin.set_setting(self.key, raw)
        self.items, self.default = checked, chosen

    def choose(self, back, apply=None):
        """A pick in chat only affects this panel. Saving is exclusive to the manager."""
        p = self.panel
        ui = p.page("Стиль ответа" if apply else "Сохранённые стили", back)
        if self.damaged:
            ui.label(ui.body, "Не удалось прочитать личные стили. Показаны стандартные.",
                     color=ui.danger, size=14, top=8)
        label = ("Только для этой панели. Остальные чаты не изменятся." if apply else
                 "Выберите стиль для новых запросов или измените его.")
        ui.label(ui.body, label, size=14, color=ui.muted, top=8)
        def reopen():
            self.choose(back, apply)
        def pick(item):
            if apply:
                apply(item.copy())
            elif item["id"] == "base":
                try:
                    self.save(self.items, "base")
                    reopen()
                except ValueError as exc:
                    p.error(str(exc))
            else:
                self.edit(item.copy(), reopen)
        selected = self.active["id"] if apply else self.default
        for item in self.items.values():
            active = item["id"] == selected
            ui.row_action(item["name"] + (" ✓" if active else ""), lambda item=item: pick(item),
                          _preset_description(item), filled=active, preview=True)
        if apply:
            ui.action("Настроить на один раз", lambda: self.edit(self.active.copy(), reopen, apply))
        elif len(self.items) <= _PRESET_LIMIT and not self.damaged:
            ui.action("Добавить стиль", lambda: self.edit(dict(p.prefs.axes, id=uuid.uuid4().hex, name=""), reopen))

    def edit(self, local, back, apply=None):
        p = self.panel
        permanent = apply is None
        key = local["id"]
        local.setdefault("default", key == self.default)
        ui = p.page("Стиль на один раз" if apply else "Настройка стиля", back)
        if permanent:
            ui.input("preset_name", local["name"], "Название, например «Учёба»", minimum=1, maximum=2)
        def remember():
            if permanent:
                local["name"] = ui.read("preset_name").strip()
            local["note"] = ui.read("preset_note").strip()
        def refresh():
            self.edit(local, back, apply)
        def change(axis):
            remember()
            title, _, choices = _PICKERS[axis]
            menu = p.page(title, refresh)
            for index, value in enumerate(choices):
                def select(idx=index):
                    local[axis] = idx
                    refresh()
                active = local[axis] == index
                menu.row_action(value + (" ✓" if active else ""), select, filled=active)
        for axis in _STYLE_AXES:
            title, _, choices = _PICKERS[axis]
            ui.option(title, choices[local[axis]], lambda a=axis: change(a))
        ui.input("preset_note", local.get("note", ""), "Свои пожелания к ответу", minimum=2, maximum=6)
        ui.label(ui.body, "Пожелания попадут в запрос к OpenAI. До 400 символов.", size=14, color=ui.muted, top=6)
        if permanent:
            ui.switch("Использовать по умолчанию", local["default"], lambda flag: local.update(default=flag))
        def finish():
            remember()
            try:
                if len(local["note"]) > _NOTE_LIMIT:
                    raise ValueError("Сократите пожелания до 400 символов.")
                if apply:
                    apply(dict(local, name="Свой", id="once"))
                    return
                name = checked_text(local["name"], "Название", 24)
                if any(k != key and v["name"].casefold() == name.casefold() for k, v in self.items.items()):
                    raise ValueError("Уже есть стиль с таким названием.")
                default = key if local["default"] else ("base" if self.default == key else self.default)
                self.save(dict(self.items, **{key: local}), default)
                back()
            except ValueError as exc:
                p.error(str(exc))
        if permanent and key in self.items:
            def confirm():
                remember()
                page = p.page("Удалить стиль?", refresh)
                page.label(page.body, self.items[key]["name"], size=17, top=12)
                def remove():
                    try:
                        self.save({k: v for k, v in self.items.items() if k != key}, self.default)
                        back()
                    except ValueError as exc:
                        p.error(str(exc))
                page.action("Удалить", remove)
            ui.button(ui.body, "Удалить стиль", confirm, color=ui.danger, subtle=True)
        ui.action("Применить" if apply else "Сохранить стиль", finish)
