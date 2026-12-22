# Local Android Sign in with ChatGPT provider for the single-file AyuGram plugin.
# Contract and sources:
# https://developers.openai.com/siwc/token-sharing-open-source/sign-in
# https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference
# https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions
# https://plugins.exteragram.app/docs/available-libraries
# https://chaquo.com/chaquopy/doc/16.1/python.html
# https://developer.android.com/reference/android/security/keystore/KeyGenParameterSpec
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid


_AP_ISSUER = "https://auth.openai.com"
_AP_API = "https://api.openai.com/v1"
_AP_USAGE = "https://chatgpt.com/settings/usage"
_AP_SCOPE = "chatgpt.tokens.use.direct"
_AP_NAME = "Умник Суфлёр"
_AP_KEY = "ru.ayugram.plugin.umniksufler.plan.v1"
_AP_SIGNIN = "Нажмите «Открыть вход OpenAI» и разрешите использование плана."
_ap_lifecycle = threading.Lock()
_ap_generation = threading.Event()
_ap_worker = threading.local()
_ap_logging_out = None
_REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _ap_stage(cancelled, text, timeout=30):
    callback = getattr(cancelled, "stage", None)
    if callable(callback):
        callback(text, timeout)


def _ap_reasoning(body, model, cancelled):
    wanted = getattr(cancelled, "effort", "low")
    if wanted not in _REASONING_EFFORTS:
        wanted = "low"
    levels = model.get("supported_reasoning_levels", model.get("supported_reasoning_efforts"))
    if isinstance(levels, (list, tuple)):
        names = [entry.get("effort") if isinstance(entry, dict) else entry for entry in levels]
        available = [e for e in _REASONING_EFFORTS if e in names]
        if not available:
            if hasattr(cancelled, "actual_effort"):
                cancelled.actual_effort = None
            return
        if wanted not in available:
            # Prefer the nearest lower supported level to avoid unintended high usage.
            rank = _REASONING_EFFORTS.index(wanted)
            lower = [e for e in available if _REASONING_EFFORTS.index(e) <= rank]
            wanted = lower[-1] if lower else available[0]
    body["reasoning"] = {"effort": wanted}
    if hasattr(cancelled, "actual_effort"):
        cancelled.actual_effort = wanted


def _ap_reply_timeout(cancelled):
    level = getattr(cancelled, "actual_effort", "low")
    return {"low": 75, "medium": 105, "high": 150, "xhigh": 210, "max": 300}.get(level, 90)


class PlanError(RuntimeError):
    """Display-safe error. Never expose response bodies, tokens, or browser callback URLs."""


class PlanLoginRequired(PlanError):
    """The saved grant was rejected. Offer sign-in without deleting the user's session."""


def plan_start():
    global _ap_generation
    with _ap_lifecycle:
        _ap_generation.set()
        _ap_generation = threading.Event()


def plan_stop():
    # No networking or blocking joins on the plugin's lifecycle/UI thread.
    with _ap_lifecycle:
        _ap_generation.set()


def _ap_live():
    if _ap_worker.epoch.is_set():
        raise PlanError("Операция суфлёра отменена.")


@contextmanager
def _ap_operation(*, logout_epoch=None):
    with _ap_lifecycle:
        if logout_epoch is not None and logout_epoch is not _ap_generation:
            raise PlanError("Операция суфлёра отменена.")
        if _ap_logging_out is _ap_generation and logout_epoch is None:
            raise PlanError("Завершается подключение ChatGPT.")
        _ap_worker.epoch = _ap_generation
    try:
        _ap_live()
        yield
        _ap_live()
    finally:
        del _ap_worker.epoch


def _ap_j(name):
    from java import jclass
    return jclass(name)


def _ap_directory():
    context = _ap_j("org.telegram.messenger.ApplicationLoader").applicationContext
    return Path(str(context.getNoBackupFilesDir().getAbsolutePath())) / "umnik-sufler"


@contextmanager
def _ap_lock(*, wait=False):
    # Also serializes a new plugin instance against an old instance finishing rotation.
    import fcntl
    directory = _ap_directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "plan.lock").open("ab") as file:
        deadline = time.monotonic() + (90 if wait else 0)
        while True:
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise PlanError("Уже идёт подключение к ChatGPT. Дождитесь его завершения.") from None
                _ap_live()
                time.sleep(0.15)
        try:
            yield
        finally:
            fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def _ap_key(create, alias=_AP_KEY):
    keys = _ap_j("java.security.KeyStore").getInstance("AndroidKeyStore")
    keys.load(None)
    if keys.containsAlias(alias):
        return keys.getKey(alias, None)
    if not create:
        raise PlanError("Ключ Android для этого подключения недоступен.")
    props = _ap_j("android.security.keystore.KeyProperties")
    spec = _ap_j("android.security.keystore.KeyGenParameterSpec").Builder(
        alias, props.PURPOSE_ENCRYPT | props.PURPOSE_DECRYPT)
    spec.setBlockModes([props.BLOCK_MODE_GCM])
    spec.setEncryptionPaddings([props.ENCRYPTION_PADDING_NONE])
    spec.setKeySize(256)
    generator = _ap_j("javax.crypto.KeyGenerator").getInstance("AES", "AndroidKeyStore")
    generator.init(spec.build())
    return generator.generateKey()


def _ap_load():
    try:
        path = _ap_directory() / "plan.enc"
        if not path.exists():
            return {}
        data = path.read_bytes()
        if len(data) < 29 or data[:1] != b"\x01":
            raise ValueError
        cipher = _ap_j("javax.crypto.Cipher").getInstance("AES/GCM/NoPadding")
        spec = _ap_j("javax.crypto.spec.GCMParameterSpec")(128, data[1:13])
        cipher.init(2, _ap_key(False), spec)
        return json.loads(bytes(cipher.doFinal(data[13:])))
    except Exception:
        raise PlanError("Android не смог прочитать защищённое подключение суфлёра.") from None


def _ap_save(state):
    tmp = None
    try:
        directory = _ap_directory()
        cipher = _ap_j("javax.crypto.Cipher").getInstance("AES/GCM/NoPadding")
        cipher.init(1, _ap_key(True))
        iv = bytes(cipher.getIV())
        if len(iv) != 12:
            raise ValueError
        protected = b"\x01" + iv + bytes(cipher.doFinal(json.dumps(state).encode("utf-8")))
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(protected)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, directory / "plan.enc")
    except Exception:
        raise PlanError("Android не смог сохранить защищённое подключение суфлёра.") from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def plan_status():
    state = _ap_load()
    creds = state.get("credentials") or {}
    if not creds or (not creds.get("refresh_token") and creds["expires_at"] <= time.time()):
        return "login_required"
    return "connected" if _AP_SCOPE in creds["scopes"] else "permission_required"


def _ap_problem(status, code=None):
    # A rejected request is not proof of an expired grant or a subscription problem.
    # Use known codes only. An upstream error body may contain private details.
    if code == "unsupported_country_region_territory":
        return PlanError("OpenAI недоступен в регионе, который сервис определил для этого подключения.")
    if status == 429 or code == "subscription_sharing_usage_limit_exceeded":
        return PlanError("Достигнут лимит ChatGPT. Управление лимитами: " + _AP_USAGE)
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
        return PlanError("OpenAI временно не может проверить доступ к плану. Попробуйте позже.")
    if code == "subscription_sharing_user_not_eligible":
        return PlanError("Для этого аккаунта или рабочего пространства недоступно использование плана ChatGPT в приложении.")
    if code == "subscription_sharing_route_not_supported":
        return PlanError("OpenAI не поддерживает этот запрос через план ChatGPT. Проверьте версию плагина.")
    if code in ("chatpass_v2_scope_not_authorized", "chatpass_v2_invalid_authorization_context"):
        return PlanError("У Суфлёра нет разрешения OpenAI на это действие. Проверьте права подключения.")
    if status == 403:
        return PlanError("OpenAI отклонил запрос (HTTP 403). Проверьте доступность сервиса в регионе и права подключения.")
    if status == 401 or code in ("invalid_grant", "invalid_token", "invalid_client"):
        return PlanLoginRequired("Подключение истекло или отозвано. " + _AP_SIGNIN)
    if status == 200:
        return PlanError("OpenAI прервал генерацию до готового ответа.")
    return PlanError(f"OpenAI не завершил запрос (HTTP {status}).")


@contextmanager
def _ap_request(method, url, *, cancelled=None, **kwargs):
    # Bundled in the Full plugin SDK; SSL verification remains enabled.
    import requests as plan_requests
    _ap_live()
    if not (url.startswith(_AP_ISSUER + "/") or url.startswith(_AP_API + "/")):
        raise PlanError("Недопустимый адрес сервиса.")
    with plan_requests.Session() as session:
        session.trust_env = False
        try:
            def open_request():
                _ap_live()
                _ap_check_cancelled(cancelled)
                read_timeout = _ap_reply_timeout(cancelled) if url == _AP_API + "/responses" else 30
                return session.request(method, url, allow_redirects=False, timeout=(12, read_timeout), **kwargs)
            try:
                pending = open_request()
            except (plan_requests.ConnectionError, plan_requests.Timeout) as exc:
                # Retry a read-only catalog lookup once during a network handover.
                # A POST or a partially read stream must never be replayed.
                if (method != "GET" or url != _AP_API + "/models" or
                        isinstance(exc, (plan_requests.exceptions.SSLError, plan_requests.exceptions.ProxyError))):
                    raise
                wait = cancelled if cancelled is not None else _ap_worker.epoch
                wait.wait(.6)
                pending = open_request()
            with pending as response:
                if not 200 <= response.status_code < 300:
                    try:
                        document = response.json()
                        error = document.get("error") or document
                    except (ValueError, AttributeError):
                        error = None
                    code = error.get("code") if isinstance(error, dict) else error
                    raise _ap_problem(response.status_code, code)
                yield response
        except plan_requests.exceptions.SSLError:
            raise PlanError("Не удалось проверить защищённое соединение с OpenAI. Проверьте сеть и время на телефоне.") from None
        except plan_requests.RequestException:
            if method == "GET" and url == _AP_API + "/models":
                raise PlanError("Не удалось получить список моделей. Проверьте соединение и повторите запрос.") from None
            raise PlanError("Не удалось связаться с OpenAI. Проверьте соединение.") from None


def _ap_json(method, url, **kwargs):
    with _ap_request(method, url, **kwargs) as response:
        try:
            document = response.json()
            if isinstance(document, dict):
                return document
        except ValueError:
            pass
    raise PlanError("OpenAI вернул ответ в неожиданном формате.")


def _ap_decode64(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def _ap_signature(key, message, signature):
    integer = _ap_j("java.math.BigInteger")
    modulus = integer(1, _ap_decode64(key["n"]))
    exponent = integer(1, _ap_decode64(key["e"]))
    rsa = _ap_j("java.security.spec.RSAPublicKeySpec")(modulus, exponent)
    public = _ap_j("java.security.KeyFactory").getInstance("RSA").generatePublic(rsa)
    verifier = _ap_j("java.security.Signature").getInstance("SHA256withRSA")
    verifier.initVerify(public)
    verifier.update(message)
    return bool(verifier.verify(signature))


def _ap_identity(token, client_id, nonce=None):
    keys = _ap_json("GET", _AP_ISSUER + "/.well-known/jwks.json").get("keys", [])
    try:
        head, body, signature = token.split(".")
        header = json.loads(_ap_decode64(head))
        if header.get("alg") != "RS256" or not header.get("kid") or header.get("crit"):
            raise ValueError
        key = next(k for k in keys if k.get("kid") == header["kid"] and k.get("kty") == "RSA"
                   and k.get("use", "sig") == "sig" and k.get("alg", "RS256") == "RS256")
        if not _ap_signature(key, (head + "." + body).encode("ascii"), _ap_decode64(signature)):
            raise ValueError
        claims = json.loads(_ap_decode64(body))
        now = time.time()
        for field in ("iat", "exp", "nbf"):
            if field == "nbf" and field not in claims:
                continue
            if type(claims[field]) not in (float, int) or not math.isfinite(claims[field]):
                raise ValueError
        if claims["iat"] > now or claims["exp"] <= now or claims.get("nbf", 0) > now:
            raise ValueError
        aud = claims["aud"]
        audiences = [aud] if isinstance(aud, str) else aud
        if (claims["iss"] != _AP_ISSUER or not isinstance(audiences, list) or client_id not in audiences
                or (len(audiences) > 1 and "azp" not in claims) or claims.get("azp", client_id) != client_id):
            raise ValueError
        if nonce is not None and not secrets.compare_digest(claims["nonce"].encode(), nonce.encode()):
            raise ValueError
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError
        return claims["sub"]
    except Exception:
        raise PlanError("Не удалось подтвердить подпись или владельца ответа ChatGPT.") from None


def _ap_credentials(reply, previous=None):
    previous = previous or {}
    token = reply.get("access_token")
    if not isinstance(token, str) or not token or str(reply.get("token_type", "")).lower() != "bearer":
        raise PlanError("OpenAI не вернул разрешение. " + _AP_SIGNIN)
    try:
        expires = int(reply["expires_in"])
        if expires <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise PlanError("OpenAI не сообщил срок действия разрешения.") from None
    return {"access_token": token, "expires_at": time.time() + expires,
            "refresh_token": reply.get("refresh_token") or previous.get("refresh_token"),
            "scopes": reply["scope"].split() if isinstance(reply.get("scope"), str) else previous.get("scopes", [])}


def _ap_check_cancelled(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise PlanError("Операция суфлёра отменена.")


def _ap_browser(state, open_url, nonce, verifier, cancelled=None):
    transaction = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            args = parse_qs(parsed.query, max_num_fields=32)
            valid_state = args.get("state", [])
            if (parsed.path != "/auth/callback" or len(valid_state) != 1
                    or not secrets.compare_digest(valid_state[0].encode(), transaction.encode())):
                self.send_error(400)
                return
            result.update({k: v[0] for k, v in args.items() if len(v) == 1})
            body = "Вернитесь в AyuGram, чтобы увидеть результат входа.".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

    class Loopback(HTTPServer):
        def get_request(self):
            sock, peer = super().get_request()
            sock.settimeout(2)
            return sock, peer

        def handle_error(self, request, client_address):
            pass   # Peer disconnects and malformed callbacks don't reach host logs.

    with Loopback(("127.0.0.1", 0), Callback) as server:
        server.timeout = 0.3
        callback = f"http://127.0.0.1:{server.server_port}/auth/callback"
        digest = hashlib.sha256(verifier.encode()).digest()
        params = {"client_id": state.get("client_id", "dynamic_agent_client"), "ext_agent_host_id": state["host_id"],
                  "response_type": "code", "redirect_uri": callback, "resource": _AP_API, "state": transaction,
                  "nonce": nonce, "scope": "openid profile email offline_access resource.invoke " + _AP_SCOPE,
                  "code_challenge_method": "S256", "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode()}
        if not state.get("client_id"):
            params["agent_name_hint"] = _AP_NAME
        _ap_live()
        _ap_check_cancelled(cancelled)
        if open_url(_AP_ISSUER + "/api/accounts/authorize?" + urlencode(params)) is False:
            raise PlanError("Не удалось открыть системный браузер.")
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline:
            _ap_live()
            _ap_check_cancelled(cancelled)
            server.handle_request()
    _ap_live()
    _ap_check_cancelled(cancelled)
    if not result:
        raise PlanError("Истекло время ожидания входа.")
    if result.get("error") or not result.get("code"):
        raise PlanError("Вход отменён или не завершён.")
    client = result.get("client_id", state.get("client_id"))
    if not client or client == "dynamic_agent_client" or state.get("client_id", client) != client:
        raise PlanError("Не удалось подтвердить регистрацию суфлёра.")
    return client, result["code"], callback


def plan_login(open_url, cancelled=None):
    with _ap_operation(), _ap_lock():
        _ap_check_cancelled(cancelled)
        state = _ap_load()
        if not state.get("host_id"):
            state["host_id"] = uuid.uuid4().urn
            _ap_save(state)
        nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        client, code, callback = _ap_browser(state, open_url, nonce, verifier, cancelled)
        state["client_id"] = client
        _ap_save(state)
        reply = _ap_json("POST", _AP_ISSUER + "/api/accounts/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client, "code": code,
            "code_verifier": verifier, "redirect_uri": callback, "resource": _AP_API})
        subject = _ap_identity(reply.get("id_token", ""), client, nonce)
        _ap_live()
        if state.get("subject", subject) != subject:
            raise PlanError("Выбран другой аккаунт ChatGPT.")
        state.update(subject=subject, credentials=_ap_credentials(reply))
        state.pop("pending_refresh", None)
        _ap_save(state)
        if _AP_SCOPE not in state["credentials"]["scopes"]:
            raise PlanError("Вход выполнен. Разрешите суфлёру использовать план ChatGPT.")


def _ap_access_token():
    with _ap_lock():
        state = _ap_load()
        creds = state.get("credentials", {})
        if _AP_SCOPE not in creds.get("scopes", []):
            raise PlanLoginRequired(_AP_SIGNIN)
        if state.get("pending_refresh") or creds["expires_at"] <= time.time() + 30:
            if not creds.get("refresh_token"):
                raise PlanLoginRequired(_AP_SIGNIN)
            pending = state.get("pending_refresh")
            if not pending:
                reply = _ap_json("POST", _AP_ISSUER + "/api/accounts/oauth/token", data={
                    "grant_type": "refresh_token", "client_id": state["client_id"],
                    "refresh_token": creds["refresh_token"], "resource": _AP_API})
                pending = {"credentials": _ap_credentials(reply, creds), "id_token": reply.get("id_token")}
                # Persist a rotation even if the plugin is unloading while the response arrives.
                state["pending_refresh"] = pending
                _ap_save(state)
            if pending["id_token"] and _ap_identity(pending["id_token"], state["client_id"]) != state["subject"]:
                raise PlanError("Обновление доступа вернуло другую учётную запись. " + _AP_SIGNIN)
            state["credentials"] = creds = pending["credentials"]
            state.pop("pending_refresh", None)
            _ap_save(state)
            if _AP_SCOPE not in creds["scopes"]:
                raise PlanLoginRequired(_AP_SIGNIN)
        return creds["access_token"]


def _ap_collect(lines, cancelled=None):
    parts, event = [], []

    def consume():
        try:
            item = json.loads("\n".join(event))
            kind = item["type"]
            if kind == "response.output_text.delta":
                if not parts:
                    _ap_stage(cancelled, "Получаю ответ", _ap_reply_timeout(cancelled))
                parts.append(item["delta"])
            elif kind in ("error", "response.failed", "response.incomplete"):
                error = item.get("response", {}).get("error") or item.get("error") or item
                raise _ap_problem(200, error.get("code"))
            return kind == "response.completed"
        except (TypeError, ValueError, KeyError, AttributeError):
            raise PlanError("Не удалось разобрать ответ OpenAI.") from None

    for raw in lines:
        _ap_live()
        _ap_check_cancelled(cancelled)
        line = raw.decode("utf-8")
        if line.startswith("data:"):
            event.append(line[5:].lstrip(" "))
        elif not line and event:
            if consume():
                break
            event.clear()
    else:
        if not event or not consume():
            raise PlanError("Поток ответа прервался до завершения.")
    result = "".join(parts).strip()
    if not result:
        raise PlanError("Модель завершила запрос без текста.")
    return result


def _ap_model(headers, cancelled):
    _ap_stage(cancelled, "Подключаюсь к GPT", 24)
    catalog = _ap_json("GET", _AP_API + "/models", headers=headers, cancelled=cancelled)
    model = next((m for m in catalog.get("models", [])
                  if m.get("visibility") == "list" and m.get("slug")), None)
    if not model:
        raise PlanError("Для этого плана не найдена доступная модель.")
    return model


def _ap_http_reply(headers, model, user_json, instructions, cancelled):
    """Use the current operation's model and credentials, never a parent ID over HTTP."""
    _ap_check_cancelled(cancelled)
    payload = {"model": model["slug"], "input": [{"role": "user", "content": user_json}],
               "stream": True, "store": False, "instructions": instructions}
    _ap_reasoning(payload, model, cancelled)
    _ap_stage(cancelled, "Готовлю ответ", _ap_reply_timeout(cancelled))
    with _ap_request("POST", _AP_API + "/responses", headers=headers, json=payload,
                     stream=True, cancelled=cancelled) as response:
        return _ap_collect(response.iter_lines(), cancelled)


def plan_generate(user_json, instructions, cancelled=None, *, include_model=False):
    with _ap_operation():
        _ap_check_cancelled(cancelled)
        if not isinstance(user_json, str) or not user_json.strip():
            raise PlanError("Введите свой вопрос или черновик.")
        _ap_stage(cancelled, "Проверяю вход", 25)
        headers = {"Authorization": "Bearer " + _ap_access_token()}
        _ap_check_cancelled(cancelled)
        model = _ap_model(headers, cancelled)
        answer = _ap_http_reply(headers, model, user_json, instructions, cancelled)
        if include_model:
            return model.get("display_name") or model["slug"], answer
        return answer


def plan_logout():
    # Invalidate in-flight model calls before revoking this app's grant.
    global _ap_generation, _ap_logging_out
    with _ap_lifecycle:
        if _ap_generation.is_set():
            raise PlanError("Суфлёр уже выключен.")
        if _ap_logging_out is _ap_generation:
            raise PlanError("Уже выполняется выход из ChatGPT.")
        _ap_generation.set()
        epoch = threading.Event()
        _ap_generation = epoch
        _ap_logging_out = epoch
    try:
        with _ap_operation(logout_epoch=epoch), _ap_lock(wait=True):
            state = _ap_load()
            creds = state.pop("credentials", {})
            pending = state.pop("pending_refresh", None)
            if pending:
                creds = pending["credentials"]
            try:
                if creds.get("refresh_token"):
                    with _ap_request("POST", _AP_ISSUER + "/api/accounts/oauth/revoke", data={
                        "token": creds["refresh_token"], "token_type_hint": "refresh_token",
                        "client_id": state["client_id"]}):
                        pass
            except PlanError:
                raise PlanError("Локальный вход завершён. Сервер не подтвердил отзыв. Отключите суфлёр в настройках ChatGPT.") from None
            finally:
                if creds:
                    _ap_save(state)
    finally:
        with _ap_lifecycle:
            if _ap_logging_out is epoch:
                _ap_logging_out = None
