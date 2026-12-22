"""History pages rendered into the same Android sheet as the rest of the plugin."""


class _HistoryBrowser:
    def __init__(self, panel):
        self.panel = panel
        self.limit = panel.prefs.history_limit
        self.voice = panel.prefs.voice

    def start(self):
        panel = self.panel
        if not panel.current():
            panel.close()
            return
        ui = panel.page("История чата", panel.compose)
        ui.label(ui.body, "Сколько сообщений с текстом взять?", size=16, top=10)
        count = ui.input("amount", str(self.limit), "От 1 до 1000", minimum=1, maximum=1)
        count.setInputType(InputType.TYPE_CLASS_NUMBER)
        count.setSelectAllOnFocus(True)
        def preset(number):
            count.setText(str(number))
            count.setSelection(count.getText().length())
        ui.actions([(str(n), lambda n=n: preset(n)) for n in (50, 100, 250, 500, 1000)])
        def voice(enabled):
            self.voice = enabled
        ui.switch("Расшифровки голосовых", self.voice, voice, "Только готовый текст, без аудио")
        ui.label(ui.body, "Пропуски не входят в лимит. Если текста мало, Суфлёр поищет в более ранних сообщениях.",
                 size=14, color=ui.muted, top=10)
        go = ui.action("Загрузить из чата", self.load)
        def validate(text):
            value = text.strip()
            self.limit = int(value) if value.isdecimal() and len(value) <= 4 else 0
            valid = 1 <= self.limit <= _HISTORY_MAX
            go.setEnabled(valid)
            go.setAlpha(1.0 if valid else .45)
            go.setText("Загрузить из чата" if valid else "Введите от 1 до 1000")
        ui.watch(count, validate)
        validate(str(self.limit))

    def load(self, review=False):
        panel = self.panel
        if not panel.current():
            panel.close()
            return
        try:
            target = _history_target(panel.fragment)
        except ValueError as exc:
            panel.error(str(exc))
            return
        def work(cancelled):
            return _load_history(target, self.limit, self.voice, cancelled,
                                 lambda n, total: panel.status(cancelled, f"Загружаю из чата · {n} из {total}"))
        def show(batch):
            if not batch.entries:
                self.start()
                if batch.missing:
                    panel.error("Нет готового текста. Расшифруйте голосовые в AyuGram и загрузите историю заново.")
                else:
                    panel.error("В этом фрагменте нет доступных сообщений. Увеличьте объём или опишите ситуацию.")
                return
            if panel.material or panel.source:
                self.browse(batch, self.start)
                return
            panel.batch = batch
            if review:
                panel.review()
            else:
                panel.compose()
        panel.run("Загружаю историю…", work, show, self.start)

    def browse(self, batch, back, *, readonly=False):
        panel = self.panel
        rows = batch.selected if readonly else batch.rows
        chosen = set(batch.chosen)
        page_count = (len(rows) + _HISTORY_PAGE - 1) // _HISTORY_PAGE
        def apply():
            if not chosen or not panel.current():
                return
            panel.batch = batch.select(chosen)
            panel.source = []
            panel.material = ""
            panel.compose()

        def show(page):
            top = len(rows) - page * _HISTORY_PAGE
            bottom = max(0, top - _HISTORY_PAGE)
            ui = panel.page("Переписка" if readonly else "Выбор сообщений", back)
            if readonly:
                ui.label(ui.body, batch.summary(), color=ui.muted, size=14, top=8)
                ui.action("К запросу", back)
            else:
                summary = ui.label(ui.body, "", color=ui.muted, size=14, top=8)
                done = ui.action("Добавить", apply)
                def all_or_none():
                    if len(chosen) == len(rows):
                        chosen.clear()
                    else:
                        chosen.update(batch.entries)
                    show(page)
                select = ui.button(ui.body, "Выбрать все", all_or_none, subtle=True)
            def update():
                count = len(chosen)
                voices = sum(1 for mid in chosen if batch.entries[mid].voice)
                summary.setText(batch.summary(count, voices))
                select.setText("Снять выбор" if count == len(rows) else "Выбрать все")
                done.setText(("Заменить фрагмент" if panel.material or panel.source else "Добавить") + f" · {count}")
                done.setEnabled(count > 0)
                done.setAlpha(1.0 if count else .45)
            if not readonly:
                update()
            nav = []
            if page_count > 1:
                if page + 1 < page_count:
                    nav.append(("‹ Раньше", lambda: show(page + 1)))
                if page:
                    nav.append(("Позже ›", lambda: show(page - 1)))
                ui.history_position(page, page_count, len(rows), show)
                ui.actions(nav)
            for entry, author, text in rows[bottom:top]:
                row = ui.row(ui.body, top=8)
                ui.pad(row, 12, 10, 10, 10)
                block = ui.add(row, ui.column(), width=0, weight=1)
                label = author + (" · Голосовое" if entry.voice else "")
                detail = text[len(_VOICE_LABEL):] if entry.voice else text
                ui.label(block, label, size=13, bold=True, color=ui.link)
                if readonly:
                    ui.label(block, detail, size=15, top=4)
                    continue
                ui.label(block, detail if len(detail) <= 180 else detail[:179] + "…", size=15, top=4)
                if len(detail) > 180:
                    def inspect(title=label, body=detail):
                        sheet = panel.page(title, lambda: show(page))
                        sheet.label(sheet.body, body, size=16, top=12)
                        sheet.action("К выбору", lambda: show(page))
                    ui.button(block, "Читать полностью", inspect, subtle=True)
                ui.selection(row, entry.mid, chosen, update)
            if nav:
                ui.actions(nav)
        show(0)
