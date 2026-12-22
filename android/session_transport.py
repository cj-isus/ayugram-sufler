"""Sign in with ChatGPT permits previous_response_id on the SAME live socket only.
https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations
The Android host supplies OkHttp. HTTP fallback always uses store=False without a parent ID.
"""
import queue


_channel_guard = threading.RLock()
_channels = {}
_listener_type = None
_web_client = None
_CHANNEL_IDLE = 240


class _SocketUnavailable(Exception):
    """No payload has been sent yet. A stateless HTTP request is still safe."""


class _ParentExpired(Exception):
    """The service explicitly rejected the parent ID, before generation."""


def _android_listener():
    global _listener_type
    if _listener_type is None:
        from extera_utils.classes import Base, java_subclass, joverride
        from okhttp3 import WebSocketListener

        @java_subclass(WebSocketListener)
        class _ReplyListener(Base):
            def __init__(self, push):
                self.push = push

            @joverride()
            def onOpen(self, socket, response):
                self.push("open", None)

            @joverride("onMessage", ["okhttp3.WebSocket", "java.lang.String"])
            def on_text(self, socket, text):
                self.push("data", str(text))

            @joverride()
            def onFailure(self, socket, failure, response):
                # Never surface Java exceptions, request URLs, headers or message bodies.
                self.push("end", None)

            @joverride()
            def onClosing(self, socket, code, reason):
                self.push("end", None)
                socket.close(1000, "")

            @joverride()
            def onClosed(self, socket, code, reason):
                self.push("end", None)

        _listener_type = _ReplyListener
    return _listener_type


def _android_socket(owner, token):
    global _web_client
    from okhttp3 import OkHttpClient, Request
    from java.util.concurrent import TimeUnit
    if _web_client is None:
        builder = OkHttpClient.Builder()
        builder.followRedirects(False).followSslRedirects(False).retryOnConnectionFailure(False)
        builder.connectTimeout(10, TimeUnit.SECONDS).pingInterval(30, TimeUnit.SECONDS)
        _web_client = builder.build()
    owner.listener = _android_listener().new_instance(init_args=[owner.push])
    req = Request.Builder().url("wss://api.openai.com/v1/responses")
    req.header("Authorization", "Bearer " + token)
    return _web_client.newWebSocket(req.build(), owner.listener.java)


class _LiveChannel:
    def __init__(self, model):
        self.model = model
        self.listener = self.socket = None
        self.events = queue.Queue(maxsize=1024)
        self.closed = False
        self.previous = None
        self.used = time.monotonic()
        self.turns = 0

    def push(self, kind, value):
        if kind == "end":
            self.closed = True
        try:
            self.events.put_nowait((kind, value))
        except queue.Full:
            self.closed = True

    def next_event(self, cancelled, deadline):
        while time.monotonic() < deadline:
            _ap_live()
            _ap_check_cancelled(cancelled)
            try:
                return self.events.get(timeout=.12)
            except queue.Empty:
                if self.closed:
                    break
        return "end", None

    def connect(self, token, cancelled):
        try:
            self.socket = _android_socket(self, token)
            event, _ = self.next_event(cancelled, time.monotonic() + 13)
            if event != "open" or self.closed:
                raise _SocketUnavailable()
            return self
        except Exception as exc:
            self.close()
            if isinstance(exc, PlanError):
                raise
            raise _SocketUnavailable() from None

    def close(self):
        self.closed = True
        self.previous = None
        self.push("end", None)
        sock, self.socket = self.socket, None
        listener, self.listener = self.listener, None
        if sock is not None:
            try:
                sock.cancel()
            except Exception:
                pass
        if listener is not None:
            try:
                listener.jrelease()
            except Exception:
                pass

    def ask(self, payload, instructions, cancelled):
        _ap_live()
        _ap_check_cancelled(cancelled)
        body = {"type": "response.create", "model": self.model["slug"], "store": False,
                "instructions": instructions,
                "input": [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]}
        if self.previous:
            body["previous_response_id"] = self.previous
        _ap_reasoning(body, self.model, cancelled)
        _ap_stage(cancelled, "Готовлю ответ", _ap_reply_timeout(cancelled))
        if self.closed or self.socket is None:
            raise _SocketUnavailable()
        if not self.socket.send(json.dumps(body, ensure_ascii=False)):
            raise _SocketUnavailable()
        # Once the request has been accepted by the socket, never resend on a timeout.
        deadline = time.monotonic() + _ap_reply_timeout(cancelled)
        parts = []
        while True:
            kind, data = self.next_event(cancelled, deadline)
            if kind != "data":
                raise PlanError("Связь с GPT прервалась. Нажмите ✦ для новой попытки.")
            try:
                item = json.loads(data)
                event = item["type"]
                if event == "response.output_text.delta":
                    if not parts:
                        _ap_stage(cancelled, "Получаю ответ", _ap_reply_timeout(cancelled))
                    parts.append(item["delta"])
                elif event == "response.completed":
                    response = item["response"]
                    answer = "".join(parts).strip()
                    if not answer or not response.get("id"):
                        raise PlanError("GPT не вернул готовую реплику.")
                    self.previous = response["id"]
                    self.turns += 1
                    self.used = time.monotonic()
                    return answer
                elif event in ("error", "response.failed", "response.incomplete"):
                    error = (item.get("response") or {}).get("error") or item.get("error") or item
                    code = error.get("code")
                    if self.previous and not parts and code in ("previous_response_not_found",
                                                                "context_length_exceeded"):
                        raise _ParentExpired()
                    raise _ap_problem(200, code)
            except (TypeError, KeyError, ValueError, AttributeError):
                raise PlanError("Не удалось прочитать ответ GPT.") from None


def _drop_channel(key=None):
    with _channel_guard:
        keys = list(_channels) if key is None else [key]
        for name in keys:
            channel = _channels.pop(name, None)
            if channel:
                channel.close()


def _keep_channel(key, channel):
    with _channel_guard:
        if _channels.get(key) is not channel:
            _drop_channel(key)
            _channels[key] = channel
        while len(_channels) > 3:
            _drop_channel(min(_channels, key=lambda k: _channels[k].used))
        stamp = channel.used

    def expire():
        with _channel_guard:
            current = _channels.get(key)
            if current is not None and current.used == stamp and time.monotonic() - stamp >= _CHANNEL_IDLE:
                _drop_channel(key)
    run_on_ui_thread(expire, (_CHANNEL_IDLE + 1) * 1000)


def _session_turn(key, data, memo, rules, cancelled):
    """Continuation sends only the delta. On reconnect add a short locally stored summary."""
    with _ap_operation():
        _ap_check_cancelled(cancelled)
        with _channel_guard:
            connection = _channels.pop(key, None) if key else None
        if connection and (connection.closed or time.monotonic() - connection.used > _CHANNEL_IDLE
                           or connection.turns >= 50):
            connection.close()
            connection = None
        headers = None
        try:
            if key and connection is None:
                _ap_stage(cancelled, "Проверяю вход", 25)
                token = _ap_access_token()
                _ap_check_cancelled(cancelled)
                headers = {"Authorization": "Bearer " + token}
                model = _ap_model(headers, cancelled)
                _ap_check_cancelled(cancelled)
                _ap_stage(cancelled, "Открываю сессию", 17)
                connection = _LiveChannel(model).connect(token, cancelled)
            if connection:
                same = bool(connection.previous)
                payload = data if same or not memo else dict(data, summary=memo)
                reply = connection.ask(payload, rules, cancelled)
                _ap_live()
                _ap_check_cancelled(cancelled)
                _keep_channel(key, connection)
                return reply, "continued" if same else "connected"
        except (_SocketUnavailable, _ParentExpired):
            if connection:
                connection.close()
            # A failed handshake has already done the authenticated catalog lookup.
            # Reuse it for this request only. Never keep credentials on the channel.
            if headers is not None:
                payload = dict(data, summary=memo) if memo else data
                wire = json.dumps(payload, ensure_ascii=False)
                return _ap_http_reply(headers, model, wire, rules, cancelled), "local"
        except Exception as exc:
            if connection:
                connection.close()
            if isinstance(exc, PlanError):
                raise
            raise PlanError("Связь с GPT прервалась. Попробуйте ещё раз.") from None
    payload = dict(data, summary=memo) if memo else data
    return plan_generate(json.dumps(payload, ensure_ascii=False), rules, cancelled), "local"
