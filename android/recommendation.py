"""Local ranking for quick drafts. No network, UI or file operations here."""
import math
import re
import unicodedata


_REPLY_OPTIONS = (
    " В последней части верни также alternatives — массив из двух других коротких реплик, "
    "каждая строкой. В reply оставь лучший вариант по смыслу. Дай разные естественные формулировки, "
    "не меняй факты и позицию ради разнообразия. У всех формулировок одна цель, одно отношение к "
    "предложению и одна степень уверенности. Не отвечай согласием или отказом, если моя позиция "
    "неизвестна. Моё согласие, доступность, чувства и выполненные действия подтверждаются только "
    "моими собственными репликами. Вопрос, чужие слова и твой прошлый вариант не являются подтверждением. "
    "Если в чате несколько тем, не переноси между ними суммы, условия или сроки. "
    "Не пиши номера вариантов, анализ, служебные поля "
    "или кавычки внутри реплик. Если данных не хватает, дай конкретный уточняющий вопрос, который "
    "не обещает действий и не требует додумывать факты. Не выдумывай время, цены, ссылки и контакты. "
    "Если хорошая формулировка только одна, оставь alternatives пустым массивом."
)
_EMOJI = re.compile(r"[\u2600-\u27bf\U0001f000-\U0001faff]")
_ADDRESS_TY = re.compile(r"\b(?:ты|тебе|тебя|тобой|твой|твоя|твои|твоё)\b", re.I)
_ADDRESS_VY = re.compile(r"\b(?:вы|вам|вас|вами|ваш|ваша|ваши|ваше)\b", re.I)
_WORD = re.compile(r"[^\W_]+")
_NUMBER = re.compile(r"\d+(?:[.:,/-]\d+)*")
_CONTACT = re.compile(
    r"(?:(?:https?|tg)://|www\.)[^\s<>]+|(?<![\w.+-])[\w.+-]*@[\w.-]+|"
    r"(?<![\w.-])(?:[\w-]{1,63}\.){1,5}(?:[a-zа-я]{2,20}/[^\s<>]*|com|net|org|io|ru|рф|me|app|dev|info|xyz|link|site|co)(?!\w)",
    re.I)
_CURRENCY = re.compile(r"\s*(₽|€|\$|руб\w*|р\b|доллар\w*|евро|usd\b|eur\b|rub\b|%)", re.I)
_CALENDAR = re.compile(
    r"\b(?:сегодня|завтра|послезавтра|понедельник|вторник|сред[ауые]|четверг|пятниц[ауые]|"
    r"суббот[ауые]|воскресень[ея]|пн|вт|ср|чт|пт|сб|вс|monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow)\b", re.I)
_SHORT_DAYS = {"пн": "понедельник", "вт": "вторник", "ср": "сред", "чт": "четверг",
               "пт": "пятниц", "сб": "суббот", "вс": "воскресень"}
_META_OUTPUT = re.compile(
    r"^[\s>*#\u200b\ufeff]*(?:вот (?:что можно ответить|вариант|ответ)|(?:мой |готовый )?(?:ответ|вариант)(?:\s*\d+)?\s*[:—-]|"
    r"собеседник\b|как (?:ии|языковая модель)\b|(?:я|assistant|reply|user|developer|system|tool|система)\s*\**:|"
    r"\x60{3}|\{|\[\w{10,}\s*·)|\b(?:discussion_material|previous_response_id|style_corrections|missing_focus)\b",
    re.I | re.M)
_NEW_CLAIM = re.compile(
    r"\b(?:(?<!не )обещаю|гарантирую|подтверждаю оплату|(?:точно|обязательно) (?:буду|успею|приеду|приду|смогу)|"
    r"(?:оплатил|перевел|заплатил|отправил|подписал|забронировал|перечислил)[аи]?|"
    r"(?:оплачен|подписан|забронирован|перечислен|отправлен)[аоы]?|оплачу|переведу деньги|"
    r"(?:деньги|платеж|перевод|оплата) (?:уже )?(?:ушли?|ушел|дошли|прошел|прошла|зачислены)|"
    r"(?:я|мы|уже) (?:уже )?(?:закончил|изучил|прочитал|сделал|согласовал|подтвердил)[аи]?|"
    r"(?:тебя (?:очень )?люблю|люблю тебя|я в тебя влюблен[а]?|i love you)|"
    r"(?:i|we)(?:'ve| have)? (?:already |just )?(?:promise|guarantee|paid|transferred|sent|signed|booked|approved))\b", re.I)
_DECISION_PROMPT = re.compile(
    r"\b(?:сможе(?:шь|те)|прие?де(?:шь|те)|возьме(?:шь|те)|успее(?:шь|те)|"
    r"соглас(?:ен|на|ны)|подтверди(?:те|шь)?|выручишь|подменишь|опла(?:ти|чи)\w*|подписа\w*|"
    r"перевод|платеж|can you (?:come|meet|cover)|will you|do you agree)\b", re.I)
_COMMITMENT = re.compile(
    r"\b(?:(?:не )?(?:смогу|сможем|приду|приеду|возьму|буду|согласен|согласна|согласны|успею|подтверждаю)|"
    r"i (?:can|will|agree)|i['’]ll|count me in)\b", re.I)
_DETAIL_QUESTION = re.compile(r"\b(?:когда|сколько|где|почему|зачем|куда|откуда|кто|како[йемя]|"
                              r"when|where|why|which|how much|how many|who)\b", re.I)
_BARE_ACK = re.compile(r"(?:да|нет|ага|хорошо|ладно|ок(?:ей)?|ясно|поня[лт]а?|спасибо|yes|no|ok(?:ay)?)\W*", re.I)
_FORM_WEIGHTS = (1.25, .48, .42, .32, .16, .12, .32, .32, .42, .22)
_ACCEPT = re.compile(r"^(?:(?:да|ага|ладно|хорошо|ок(?:ей)?|yes|ok(?:ay)?)\b|(?:я )?(?:за|соглас(?:ен|на)|смогу|приду|приеду)\b)")
_DECLINE = re.compile(r"^(?:(?:нет|неа|no)\b|(?:я )?(?:против|отказываюсь|не (?:согласен|согласна|смогу|подходит|получится|приду|приеду))\b)")
_UNCERTAIN = re.compile(r"\b(?:не (?:уверен[аы]?|знаю|обещаю)|пока не|уточн[юи]|зависит от|возможно|подумаю|not sure|maybe)\b")


def _reply_normal(text):
    cleaned = unicodedata.normalize("NFKC", text)
    return " ".join(cleaned.casefold().split()).replace("ё", "е")


def _reply_literals(text):
    """Sanity check for some common invented specifics, not a fact checker."""
    normalized = _reply_normal(text)
    found = {match.rstrip(".,!?;:)") for match in _CONTACT.findall(normalized)}
    for day in _CALENDAR.findall(normalized):
        day = day[:-1] if day.startswith(("сред", "пятниц", "суббот", "воскресень")) else day
        found.add(_SHORT_DAYS.get(day, day))
    normalized = re.sub(r"(?<=\d) (?=\d{3}\b)", "", normalized)
    for match in _NUMBER.finditer(normalized):
        number = match[0].replace(",", ".")
        found.add(number)
        amount = _CURRENCY.match(normalized, match.end())
        before = normalized[max(0, match.start() - 2):match.start()].rstrip()[-1:]
        symbol = amount[1] if amount else before if before in {"$", "€", "₽"} else ""
        if symbol:
            if symbol.startswith("руб") or symbol in ("₽", "р", "rub"):
                symbol = "RUB"
            elif symbol.startswith("доллар") or symbol in ("$", "usd"):
                symbol = "USD"
            elif symbol in ("евро", "€", "eur"):
                symbol = "EUR"
            # Keep amount and currency paired. A second price in the chat is not consent to swap them.
            found.add((number, symbol))
    return found


def _unverified_literals(text, evidence):
    unsupported = _reply_literals(text) - evidence
    # Asking for availability is not the same as claiming a deadline was agreed.
    if (text.endswith("?") and re.search(r"\b(?:можете|можешь|можно|удобно|получится)\b", text, re.I)
            and not re.search(r"[.!?]\s", text)):
        unsupported.discard("сегодня")
        unsupported.discard("завтра")
    return unsupported


def _reply_features(text):
    # Bounded form attributes. Never store words, topics, names or embeddings.
    first = next((c for c in text[:8] if c.isalpha()), "")
    return (min(1.0, math.log1p(len(text)) / 5.4), float(first.islower()),
            float(text.endswith(".")), float(bool(_EMOJI.search(text))),
            float("!" in text), float("\n" in text), float(bool(_ADDRESS_VY.search(text))),
            float(bool(_ADDRESS_TY.search(text))), float(text.endswith(")") and "(" not in text),
            float(text.endswith(("..", "…"))))


def _feature_difference(chosen, rejected):
    return [round(x - y, 3) for x, y in zip(chosen, rejected)]


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _fit_pairwise(samples):
    """Regularised pairwise logistic regression on chosen minus rejected style features."""
    weights = [0.0] * len(samples[0])
    for step in range(24):
        gradient = [0.0] * len(weights)
        for diff in samples:
            residual = 1.0 / (1.0 + math.exp(_dot(weights, diff)))
            for i, x in enumerate(diff):
                gradient[i] += x * residual
        rate = .65 / (1 + .07 * step)
        for i, weight in enumerate(weights):
            weights[i] += rate * (gradient[i] / len(samples) - .18 * weight)
    # A preference for punctuation must not outweigh explicit presets.
    scale = max(1.0, sum(map(abs, weights)) / 1.1)
    return tuple(v / scale for v in weights)


def _validated_preferences(pairs):
    """Group repeats before splitting. Leave neutral weights on weak evidence."""
    by_group = {}
    for group, diff in pairs:
        if (len(diff) == len(_FORM_WEIGHTS) and all(type(x) in (float, int) and -1 <= x <= 1 for x in diff)
                and sum(map(abs, diff)) >= .12):
            by_group.pop(group, None)
            by_group[group] = diff
    examples = list(by_group.values())
    if len(examples) < 4:
        return ()
    holdout = max(2, len(examples) // 3)
    weights = _fit_pairwise(examples[:-holdout])
    margins = [_dot(weights, x) for x in examples[-holdout:]]
    loss = sum(math.log1p(math.exp(-m)) for m in margins) / holdout
    if min(margins) < 0 or loss >= math.log(2) - .03:
        return ()
    return weights


def _correction_group(key, text):
    # Currency, numeric separators and questions can change meaning with identical words.
    literals = sorted(repr(value) for value in _reply_literals(text))
    shape = [_WORD.findall(_reply_normal(text)), literals, "?" in text]
    return _digest(key + "/edit/" + json.dumps(shape, ensure_ascii=False))[:24]


def _saved_preferences(key, profile):
    return [(_correction_group(key, e["preferred"]),
             _feature_difference(_reply_features(e["preferred"]), _reply_features(e["draft"])))
            for e in profile["entries"] if e["kind"] == "correction"]


def _dialog_examples(rows, target, openings=None):
    """Sample my replies to similar turns, with recency weighting and a small-sample fallback."""
    def kind(text):
        return ("?" in text, len(text) > 85)
    examples = []
    seen = set()
    last_inbound = None
    for row in rows:
        if not row.own:
            last_inbound = row
        elif not row.voice and 1 <= len(row.text) <= 500 and not row.text.startswith(("/", "http:", "https:")):
            examples.append((row.text, last_inbound is not None and kind(last_inbound.text) == kind(target.text)))
    vectors = []
    for text, similar in reversed(examples):
        key = _reply_normal(text)
        if key in seen:
            continue
        seen.add(key)
        weight = (.94 ** len(vectors)) * (1.6 if similar else 1.0)
        vectors.append((_reply_features(text), weight))
        if openings is not None:
            word = _WORD.match(key)
            if word and word[0].isalpha() and 2 <= len(word[0]) <= 14:
                openings[word[0]] = openings.get(word[0], 0) + 1
        if len(vectors) == 50:
            break
    if len(vectors) < 3:
        return ()
    if openings is not None:
        # Only recurring expressions from distinct messages, never sent or stored as a lexicon.
        for word, count in list(openings.items()):
            if count < max(3, .18 * len(vectors)):
                del openings[word]
    total = sum(w for _, w in vectors)
    return tuple(sum(f[i] * w for f, w in vectors) / total for i in range(len(vectors[0][0])))


def _style_distance(features, dialog):
    return sum(w * abs(value - mean) for w, value, mean in zip(_FORM_WEIGHTS, features, dialog))


def _preset_penalty(text, features, preset):
    length, form, emoji = (preset.get(k, 0) for k in ("length", "format", "emoji"))
    lower, dot = features[1:3]
    count = len(_EMOJI.findall(text))
    penalty = 0
    if (form in (1, 3) and not lower) or (form in (2, 3) and dot) or (form == 4 and lower):
        penalty += 1
    if (emoji == 1 and count) or (emoji == 2 and count > 1):
        penalty += 1
    if ((preset.get("address") == 1 and features[6]) or (preset.get("address") == 2 and features[7])
            or (preset.get("address") == 3 and any(features[6:8]))):
        penalty += 1
    if ((length == 1 and (len(text) > 100 or re.search(r"[.!?]\s+\w", text)))
            or (length == 2 and len(text) > 260)):
        penalty += 1
    cyrillic = len(re.findall(r"[а-яё]", text, re.I))
    latin = len(re.findall(r"[a-z]", text, re.I))
    if ((preset.get("language") == 1 and latin > cyrillic and latin >= 3)
            or (preset.get("language") == 2 and cyrillic > latin and cyrillic >= 3)):
        penalty += 1
    return penalty


def _local_choices(rows, target, explicit):
    """Keep factual checks tied to a recent exchange around the selected message."""
    pos = next(i for i, row in enumerate(rows) if row.mid == target.mid)
    nearby = rows[max(0, pos - 7):pos + 1]
    # Another participant's unrelated price, phone number or slot is poor evidence.
    evidence = set().union(*(_reply_literals(row.text) for row in nearby
                             if row.own or target.own or row.sender == target.sender))
    own = {_reply_normal(row.text) for row in nearby if row.own and not row.voice}
    incoming = {_reply_normal(row.text) for row in nearby if not row.own}
    focus = [target.text]
    if not explicit and not target.own and "?" not in target.text and len(target.text) <= 70:
        # A question often arrives as several short Telegram messages.
        for row in reversed(nearby[:-1][-3:]):
            if row.own or row.sender != target.sender:
                break
            focus.insert(0, row.text)
            if "?" in row.text:
                break
    return evidence, own, incoming, " ".join(focus)


def _reply_stance(text):
    """Conservative guard against turning a clarification into a decision for the user."""
    if _UNCERTAIN.search(text):
        return "unsure"
    if text.endswith("?") and not re.search(r"[.!?]\s", text):
        return "question"
    if _DECLINE.match(text):
        return "decline"
    if _ACCEPT.match(text):
        return "accept"
    return ""


def _unverified_decision(text, own, asks_decision):
    """Keep actual commitments separate from the other person's request or question."""
    if asks_decision and _BARE_ACK.fullmatch(text):
        return True
    personal = asks_decision and (_COMMITMENT.search(text) or _reply_stance(text) in ("accept", "decline"))
    if not (_NEW_CLAIM.search(text) or personal):
        return False
    peer_question = (text.endswith("?") and not re.search(r"[.!?]\s|\b(?:я|мы|i|we)\b", text)
                     and re.search(r"^[^,!?]{0,80}\b(?:ты|вы|you|ли|или|or)\b", text))
    if peer_question:
        return False
    # Do not let a previous question, negation, or incoming quote authorize the assertion.
    statement = text.rstrip(".!")
    return not any("?" not in old and old.rstrip(".!") == statement for old in own)


def _rank_replies(candidates, rows, target, preset, adaptive, weights, explicit=False):
    """Prefer the model's first draft unless independent evidence justifies a change."""
    evidence, own, incoming, focus = _local_choices(rows, target, explicit)
    openings = {}
    dialog = _dialog_examples(rows, target, openings) if adaptive else ()
    topics = {word[:5] for word in _WORD.findall(_reply_normal(focus)) if len(word) >= 5}
    needs_detail = not target.own and "?" in focus and _DETAIL_QUESTION.search(focus)
    asks_decision = not target.own and _DECISION_PROMPT.search(_reply_normal(focus))
    ranked = []
    anchor = None
    for index, value in enumerate(candidates[:3]):
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not 1 <= len(text) <= 1600 or _META_OUTPUT.search(text):
            continue
        norm = _reply_normal(text)
        if (len(norm) >= 12 and norm in incoming) or _unverified_literals(text, evidence):
            continue
        if _unverified_decision(norm, own, asks_decision):
            continue
        if needs_detail and _BARE_ACK.fullmatch(text):
            continue
        stance = _reply_stance(norm)
        if anchor is None:
            anchor = stance
        elif stance in ("accept", "decline") and anchor != stance:
            continue
        form = _reply_features(text)
        matches = topics.intersection(w[:5] for w in _WORD.findall(norm))
        score = (.35 if index == 0 else 0) + min(.34, .17 * len(matches))
        if dialog:
            score -= _style_distance(form, dialog)
            lead = _WORD.match(norm)
            if lead and lead[0] in openings:
                score += .42
        if weights:
            score += _dot(weights, form)
        if norm in own and len(norm) > 18:
            score -= .6
        # A saved choice wins over inferred punctuation or tone.
        ranked.append((_preset_penalty(text, form, preset), -score, index, text))
    unique = {}
    best_penalty = min((item[0] for item in ranked), default=0)
    for penalty, _, _, text in sorted(ranked):
        if penalty != best_penalty:
            break
        unique.setdefault(_reply_normal(text), text)
    return list(unique.values())


_FEEDBACK_SECONDS = 15 * 60
_OPTIONS_SECONDS = 90


class _SentSignal:
    """Only numeric style attributes and a per-chat fingerprint survive navigation."""
    def __init__(self, offer):
        self.key, self.ticket, self.newest = offer.key, offer.ticket, offer.newest
        self.created, self.words = offer.created, offer.words
        self.features, self.skipped = offer.features, offer.skipped


class _OfferedDraft:
    """Lives on this composer only. Never serialize the remaining drafts."""
    def __init__(self, key, ticket, newest, text, others, effort):
        self.key, self.ticket, self.newest = key, ticket, newest
        self.effort = effort
        self.created = time.monotonic()
        self.expires = self.created + _OPTIONS_SECONDS
        self.words = _correction_group(key, text)
        self.features = _reply_features(text)
        self.skipped = ()
        self.others = tuple(others)
        self.ordinal = 1
        self.total = 1 + len(self.others)

    def expire(self):
        self.others = ()


class _QuickSelection:
    """One foreground operation. Only the selected text reaches Telegram."""
    def __init__(self, reply_mid=0, previous=None, repeat=False):
        self.reply_mid, self.previous, self.repeat = reply_mid, previous, repeat
        self.cached_only = False
        self.offered = None
        self.reused = False

    def release_history(self):
        self.batch = self.target = self.previous = None
        self.rows = []

    def prepare(self, key, batch, state, prefs, remember, options, changed, profile, fingerprints):
        self.key, self.batch = key, batch
        self.rows = sorted(batch.entries.values(), key=lambda row: row.mid)
        self.target = batch.entries.get(self.reply_mid) if self.reply_mid else self.rows[-1]
        if self.target is None:
            raise PlanError("Выбранной реплики нет в доступной истории. Удерживайте ✦ для ответа на неё.")
        self.focus = _message_key(key, self.target.mid)
        self.enabled = prefs.rank
        self.remember = remember and self.enabled
        self.stats = state.get("selection", {}) if self.remember else {}
        self.saved_pairs = _saved_preferences(key, profile) if self.enabled and prefs.style else []
        self.feedback = []
        self.recent = []
        self.weights = ()
        current = (state.get("options") == options and state.get("limit") == batch.requested
                   and state.get("voice") == batch.include_voice)
        old = self.previous
        known = (old is not None and current and old.key == key and old.ticket == self.stats.get("ticket"))
        age = time.monotonic() - old.created if known else float("inf")
        # A local edit is considered only when an actual sent message appears at
        # the very next turn. No typing hook and no reading the user's draft here.
        if self.remember and prefs.learn_edits and prefs.adaptive:
            self.collect_feedback(state, old if 0 <= age < _FEEDBACK_SECONDS else None, fingerprints)
        if self.enabled and prefs.adaptive:
            pairs = self.saved_pairs + [(item["group"], item["delta"]) for item in self.feedback]
            self.weights = _validated_preferences(pairs)
        # A previous recommendation on disk is not a request for another wording.
        # Rotate only when the user taps again on an untouched suggested draft.
        if (self.repeat and not changed and current and self.stats.get("focus") == self.focus
                and self.stats.get("explicit") == bool(self.reply_mid)):
            self.recent = self.stats.get("recent", [])[-4:]
            if (0 <= age < _OPTIONS_SECONDS and isinstance(old, _OfferedDraft)
                    and time.monotonic() < old.expires and old.effort == prefs.effort and old.others):
                self.reused = True
                return list(old.others)
        return []

    def collect_feedback(self, state, previous, fingerprints):
        # Keep only results whose source is still present and unedited in this window.
        self.feedback = [edit for edit in self.stats.get("edits", [])
                         if edit["mid"] in fingerprints
                         and fingerprints[edit["mid"]] == state["seen"].get(edit["mid"])][-12:]
        if previous is None:
            return
        first = next((row for row in self.rows if row.mid > previous.newest), None)
        if (first is None or not first.own or first.voice or len(first.text) > 500
                or len(_WORD.findall(first.text)) < 2):
            return
        # Deliberately conservative: punctuation/case/emoji changes to the same words.
        # A first suggestion accepted verbatim has no explicit negative example.
        group = _correction_group(self.key, first.text)
        if group != previous.words:
            return
        chosen = _reply_features(first.text)
        diff = _feature_difference(chosen, previous.features)
        source = "edit"
        if sum(map(abs, diff)) < .12 and previous.skipped:
            # A second tap alone is not feedback. Only compare with the skipped
            # variant when the user subsequently sent the one they switched to.
            diff = _feature_difference(chosen, previous.skipped)
            source = "choice"
        if sum(map(abs, diff)) < .12:
            return
        self.feedback = [item for item in self.feedback if item["group"] != group][-11:]
        self.feedback.append({"mid": str(first.mid), "group": group, "delta": diff, "source": source})

    def choose(self, candidates, prefs, preset):
        if not self.enabled:
            return candidates[:1]
        ordered = _rank_replies(candidates, self.rows, self.target, preset, prefs.adaptive,
                                self.weights, explicit=bool(self.reply_mid))
        if not ordered:
            raise PlanError("В вариантах есть повторы или неподтверждённые детали. Удерживайте ✦ и уточните задачу.")
        fresh = [text for text in ordered if self.fingerprint(text) not in self.recent]
        if not fresh and self.repeat:
            raise PlanError("GPT повторил предыдущий вариант. Удерживайте ✦, чтобы изменить задачу.")
        return fresh or ordered

    def fingerprint(self, text):
        return _digest(self.key + "/option/" + _reply_normal(text))[:24]

    def record(self, choices, prefs):
        if not self.remember:
            return {}
        ticket = secrets.token_hex(12)
        self.offered = _OfferedDraft(self.key, ticket, self.batch.newest, choices[0], choices[1:], prefs.effort)
        if self.reused:
            self.offered.expires = self.previous.expires
            self.offered.ordinal = self.previous.ordinal + 1
            self.offered.total = self.offered.ordinal + len(self.offered.others)
            if prefs.learn_edits:
                self.offered.skipped = self.previous.features
        return {"ticket": ticket, "focus": self.focus, "explicit": bool(self.reply_mid),
                "recent": (self.recent + [self.fingerprint(choices[0])])[-4:],
                "edits": self.feedback, "trained": bool(self.weights), "eligible": len(choices),
                "local": self.reused}


def _style_trial_result(lines):
    """Simulate four edits in memory with the same feedback gates used by the composer."""
    if len(lines) != 4 or any(len(text) > 160 or len(_WORD.findall(text)) < 2 for text in lines):
        raise ValueError("Нужны четыре строки по два слова или больше. До 160 символов в каждой.")
    key = secrets.token_hex(16)
    if len({_correction_group(key, text) for text in lines}) != 4:
        raise ValueError("Возьмите четыре разные фразы.")
    class TrialPreferences:
        rank = adaptive = learn_edits = True
        style = False
        effort = "low"
    prefs = TrialPreferences()
    state, previous = {}, None
    target = _HistoryTarget(-1, 0, 0, "trial")
    rows = {1: _HistoryEntry(1, 2, False, "Как лучше?", False)}
    for index in range(5):
        batch = _HistoryBatch(target, rows.copy(), len(rows), max(rows), 0, False, requested=100)
        select = _QuickSelection(previous=previous)
        current = _fingerprints(batch)
        select.prepare(key, batch, state, prefs, True, "trial", True, {"entries": []}, current)
        if index == 4:
            break
        chosen = lines[index]
        # Compare the same words with a different case and final stop.
        other = chosen[0].swapcase() + chosen[1:]
        if other.endswith(".") and not other.endswith(".."):
            other = other[:-1]
        elif not other.endswith(("!", "?", "…", ")")):
            other += "."
        state = {"seen": current, "limit": 100, "voice": False, "options": "trial",
                 "selection": select.record([other], prefs)}
        previous = select.offered
        rows[len(rows) + 1] = _HistoryEntry(len(rows) + 1, 1, True, chosen, False)
        rows[len(rows) + 1] = _HistoryEntry(len(rows) + 1, 2, False, "А дальше?", False)
    # No dialog history is supplied at scoring time, isolating the learned preference.
    focus = _HistoryEntry(1, 2, False, "Как лучше поступить?", False)
    options = ["Давай обсудим вечером.", "давай обсудим вечером"]
    def rank(weights):
        return _rank_replies(options, [focus], focus, {}, True, weights)[0]
    return len(select.feedback), bool(select.weights), rank(()), rank(select.weights)


def _style_trial(panel, back):
    ui = panel.page("Проверка обучения", back)
    ui.label(ui.body, "Введите четыре обычные фразы, каждую с новой строки. Можно оставить поле пустым "
             "и проверить на готовом примере.", size=15, top=8)
    sample = ui.input("phrases", "", "Четыре разные фразы", minimum=4, maximum=8)
    # Do not let sentence auto-capitalization change the feature being measured.
    sample.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE)
    ui.label(ui.body, "Тест имитирует правки регистра и точки. Он не меняет ваш стиль, "
             "не сохраняет фразы и не отправляет их в GPT.", color=ui.muted, size=14, top=8)
    def run():
        if not panel.current():
            return
        text = ui.read("phrases").strip()
        lines = ([line.strip() for line in text.splitlines() if line.strip()] if text else
                 ["уже на месте", "давай попозже", "минут через пять", "напиши как будешь"])
        try:
            count, learned, before, after = _style_trial_result(lines)
        except ValueError as exc:
            panel.error(str(exc))
            return
        view = panel.page("Проверка обучения", lambda: _style_trial(panel, back))
        title = "Ваши фразы" if text else "Готовый пример"
        view.label(view.body, f"{title} · Учтено правок {count} из 4", size=15, color=view.link, top=8)
        view.quote("Без обучения", before, full=True)
        view.quote("После проверки", after, full=True)
        note = ("Выбор изменился с учётом правок." if learned and before != after else
                "Исходный ответ уже подходит по оформлению." if learned else
                "Нет устойчивого предпочтения. Выбор остался прежним.")
        view.label(view.body, note, top=16)
        view.label(view.body, "Проверка на телефоне. Данные чатов и профиля не изменились.",
                   color=view.muted, size=14, top=8)
        view.action("Готово", back)
    ui.action("Проверить", run)
