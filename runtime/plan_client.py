"""Personal Windows client for ChatGPT plan usage. No model tools or local chat history."""

import argparse
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid
import webbrowser

import jwt
import requests
import win32crypt
import msvcrt


ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
USAGE = "https://chatgpt.com/settings/usage"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
APP_NAME = "Умник Суфлёр"
SIGN_IN_REQUIRED = "Войдите через «Продолжить с ChatGPT» и разрешите использование плана."


class PlanError(RuntimeError):
    """A message that is safe to display in the interface."""


def _location():
    return Path(os.environ["LOCALAPPDATA"]) / "UmnikSufler" / "ChatGPT"


@contextmanager
def _lock():
    directory = _location()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "connection.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise PlanError("Уже идёт подключение к ChatGPT. Дождитесь его завершения.") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _load():
    path = _location() / "connection.dpapi"
    if not path.exists():
        return {}
    try:
        plain = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1]
        return json.loads(plain)
    except (OSError, ValueError, win32crypt.error) as exc:
        raise PlanError("Windows не смогла открыть защищённый профиль суфлёра.") from exc


def _save(state):
    directory = _location()
    encrypted = win32crypt.CryptProtectData(json.dumps(state).encode(), APP_NAME, None, None, None, 1)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        path = Path(handle.name)
        try:
            handle.write(encrypted)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            path.unlink(missing_ok=True)
            raise
    try:
        os.replace(path, directory / "connection.dpapi")
    finally:
        path.unlink(missing_ok=True)


def plan_status():
    """Inspect this application's local authorization without contacting OpenAI."""
    state = _load()
    creds = state.get("credentials", {})
    if not creds or (not creds.get("refresh_token") and creds["expires_at"] <= time.time()):
        return "login_required"
    if PLAN_SCOPE not in creds["scopes"]:
        return "permission_required"
    return "connected"


def _problem(status, code=None):
    if status == 429 or code == "subscription_sharing_usage_limit_exceeded":
        return PlanError("Достигнут лимит ChatGPT. Управление лимитами: " + USAGE)
    if status == 403 or code == "subscription_sharing_usage_unavailable":
        return PlanError("ChatGPT не разрешил использовать план для этого запроса. Проверьте разрешение и тариф.")
    if status == 401 or code in {"invalid_grant", "invalid_token", "invalid_client"}:
        return PlanError("Подключение истекло или было отозвано. " + SIGN_IN_REQUIRED)
    if status == 200:
        return PlanError("OpenAI прервал генерацию до готового ответа. Попробуйте ещё раз.")
    return PlanError(f"OpenAI не завершил запрос (HTTP {status}).")


@contextmanager
def _request(method, url, **kwargs):
    # Never forward the app's credentials to another origin or read a .netrc.
    with requests.Session() as session:
        session.trust_env = False
        try:
            with session.request(method, url, timeout=(15, 90), allow_redirects=False, **kwargs) as response:
                if not 200 <= response.status_code < 300:
                    try:
                        error = response.json().get("error")
                    except (ValueError, AttributeError):
                        error = None
                    code = error.get("code") if isinstance(error, dict) else error
                    raise _problem(response.status_code, code)
                yield response
        except requests.RequestException as exc:
            raise PlanError("Соединение с OpenAI прервалось. Проверьте доступ к сети и повторите запрос.") from exc


def _read_json(method, url, **kwargs):
    with _request(method, url, **kwargs) as response:
        try:
            result = response.json()
            if isinstance(result, dict):
                return result
        except ValueError:
            pass
        raise PlanError("OpenAI вернул ответ в неожиданном формате.")


def _identity(id_token, client_id, nonce=None):
    keys = _read_json("GET", ISSUER + "/.well-known/jwks.json").get("keys", [])
    try:
        header = jwt.get_unverified_header(id_token)
        key = next(k for k in keys if k.get("kid") == header["kid"] and k.get("kty") == "RSA")
        claims = jwt.decode(id_token, jwt.PyJWK(key).key, algorithms=["RS256"], audience=client_id,
                            issuer=ISSUER, options={"require": ["sub", "iat", "exp", "aud", "iss"]})
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError
        if nonce is not None and not secrets.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
            raise ValueError
        multiple_audiences = isinstance(claims["aud"], list) and len(claims["aud"]) > 1
        if (multiple_audiences and "azp" not in claims) or claims.get("azp", client_id) != client_id:
            raise ValueError
        return claims["sub"]
    except (jwt.PyJWTError, StopIteration, ValueError, TypeError, KeyError) as exc:
        raise PlanError("Не удалось подтвердить подпись или владельца ответа ChatGPT.") from exc


def _credentials(reply, previous=None):
    previous = previous or {}
    token = reply.get("access_token")
    if not isinstance(token, str) or not token or str(reply.get("token_type", "")).lower() != "bearer":
        raise PlanError("OpenAI не вернул действительное разрешение. " + SIGN_IN_REQUIRED)
    try:
        expires = int(reply["expires_in"])
        if expires <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise PlanError("OpenAI не сообщил срок действия разрешения.") from exc
    return {"access_token": token, "expires_at": time.time() + expires,
            "refresh_token": reply.get("refresh_token") or previous.get("refresh_token"),
            "scopes": reply["scope"].split() if isinstance(reply.get("scope"), str) else previous.get("scopes", [])}


def _browser_code(state, nonce, verifier):
    transaction = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            args = parse_qs(parsed.query)
            returned = args.get("state", [""])[0]
            if parsed.path != "/auth/callback" or not secrets.compare_digest(returned.encode(), transaction.encode()):
                self.send_error(400)
                return
            result.update({k: v[0] for k, v in args.items() if len(v) == 1})
            body = "Вернитесь в Умник Суфлёр. Результат входа будет показан в приложении.".encode()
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
            sock.settimeout(3)
            return sock, peer

    with Loopback(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        callback = f"http://127.0.0.1:{server.server_port}/auth/callback"
        digest = hashlib.sha256(verifier.encode()).digest()
        params = {
            "client_id": state.get("client_id", "dynamic_agent_client"),
            "ext_agent_host_id": state["host_id"], "response_type": "code",
            "redirect_uri": callback, "resource": API, "state": transaction, "nonce": nonce,
            "scope": "openid profile email offline_access resource.invoke " + PLAN_SCOPE,
            "code_challenge_method": "S256", "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        }
        if "client_id" not in state:
            params["agent_name_hint"] = APP_NAME
        if not webbrowser.open(ISSUER + "/api/accounts/authorize?" + urlencode(params)):
            raise PlanError("Не удалось открыть браузер для входа.")
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result:
        raise PlanError("Время ожидания входа истекло.")
    if result.get("error") or not result.get("code"):
        raise PlanError("Вход отменён или не завершён.")
    client = result.get("client_id", state.get("client_id"))
    if not client or client == "dynamic_agent_client" or state.get("client_id", client) != client:
        raise PlanError("Не удалось подтвердить регистрацию приложения в ChatGPT.")
    return client, result["code"], callback


def login():
    """Start interactive Sign in with ChatGPT. Call only on the user's explicit action."""
    with _lock():
        state = _load()
        if not state.get("host_id"):
            state["host_id"] = uuid.uuid4().urn
            _save(state)
        nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        client, code, callback = _browser_code(state, nonce, verifier)
        state["client_id"] = client
        _save(state)
        reply = _read_json("POST", ISSUER + "/api/accounts/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client, "code": code,
            "code_verifier": verifier, "redirect_uri": callback, "resource": API})
        subject = _identity(reply.get("id_token", ""), client, nonce)
        if state.get("subject", subject) != subject:
            raise PlanError("Выбран другой аккаунт ChatGPT. Переподключите исходную учётную запись.")
        state.update(subject=subject, credentials=_credentials(reply))
        state.pop("pending_refresh", None)
        _save(state)
        if PLAN_SCOPE not in state["credentials"]["scopes"]:
            raise PlanError("Вход выполнен. Разрешите использовать план ChatGPT для суфлёра.")


def _access_token():
    with _lock():
        state = _load()
        creds = state.get("credentials", {})
        if PLAN_SCOPE not in creds.get("scopes", []):
            raise PlanError(SIGN_IN_REQUIRED)
        if state.get("pending_refresh") or creds["expires_at"] <= time.time() + 30:
            if not creds.get("refresh_token"):
                raise PlanError(SIGN_IN_REQUIRED)
            pending = state.get("pending_refresh")
            if not pending:
                reply = _read_json("POST", ISSUER + "/api/accounts/oauth/token", data={
                    "grant_type": "refresh_token", "client_id": state["client_id"],
                    "refresh_token": creds["refresh_token"], "resource": API})
                pending = {"credentials": _credentials(reply, creds), "id_token": reply.get("id_token")}
                # The refresh token rotates. Keep its successor if key discovery is temporarily offline.
                state["pending_refresh"] = pending
                _save(state)
            if pending["id_token"] and _identity(pending["id_token"], state["client_id"]) != state["subject"]:
                raise PlanError("Обновление доступа вернуло другую учётную запись. " + SIGN_IN_REQUIRED)
            state["credentials"] = creds = pending["credentials"]
            state.pop("pending_refresh", None)
            _save(state)
            if PLAN_SCOPE not in creds["scopes"]:
                raise PlanError(SIGN_IN_REQUIRED)
        return creds["access_token"]


def _collect(stream):
    fragments, event_lines = [], []

    def consume(lines):
        try:
            event = json.loads("\n".join(lines))
            kind = event["type"]
            if kind == "response.output_text.delta":
                fragments.append(event["delta"])
            elif kind in {"error", "response.failed", "response.incomplete"}:
                err = event.get("response", {}).get("error") or event.get("error") or event
                raise _problem(200, err.get("code"))
            return kind == "response.completed"
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise PlanError("Не удалось разобрать ответ OpenAI.") from exc

    for raw in stream:
        line = raw.decode("utf-8")
        if line.startswith("data:"):
            event_lines.append(line[5:].lstrip(" "))
        elif not line and event_lines:
            if consume(event_lines):
                break
            event_lines.clear()
    else:
        if not event_lines or not consume(event_lines):
            raise PlanError("Поток ответа прервался до завершения. Повторите запрос.")
    result = "".join(fragments).strip()
    if not result:
        raise PlanError("Модель завершила запрос без текстового ответа.")
    return result


def generate_suggestion(prompt: str, *, instructions: str | None = None) -> str:
    """Send a user prompt and optional app-owned instructions, with no tools or prior turns."""
    if not prompt or not prompt.strip():
        raise PlanError("Введите собственный запрос.")
    bearer = {"Authorization": "Bearer " + _access_token()}
    catalog = _read_json("GET", API + "/models", headers=bearer)
    model = next((m["slug"] for m in catalog.get("models", [])
                  if m.get("visibility") == "list" and m.get("slug")), None)
    if not model:
        raise PlanError("Для этого подключения ChatGPT не предложил доступной модели.")
    payload = {"model": model, "input": [{"role": "user", "content": prompt}],
               "store": False, "stream": True}
    if instructions:
        payload["instructions"] = instructions
    with _request("POST", API + "/responses", headers=bearer, json=payload, stream=True) as response:
        return _collect(response.iter_lines())


def logout():
    with _lock():
        state = _load()
        credentials = state.pop("credentials", {})
        pending = state.pop("pending_refresh", None)
        if pending:
            credentials = pending["credentials"]
        try:
            if credentials.get("refresh_token"):
                with _request("POST", ISSUER + "/api/accounts/oauth/revoke", data={
                    "token": credentials["refresh_token"], "token_type_hint": "refresh_token",
                    "client_id": state["client_id"]}):
                    pass
        except PlanError as exc:
            raise PlanError("Локальный вход завершён. Сервер не подтвердил отзыв. Отключите суфлёр в настройках ChatGPT.") from exc
        finally:
            if credentials:
                _save(state)


def main():
    parser = argparse.ArgumentParser(description="Личный суфлёр по плану ChatGPT.")
    parser.add_argument("command", choices=["status", "login", "ask", "logout"])
    parser.add_argument("--prompt", help="Собственный запрос. Без аргумента ask читает stdin.")
    args = parser.parse_args()
    try:
        if args.command == "ask":
            print(generate_suggestion(args.prompt if args.prompt is not None else sys.stdin.read()))
        elif args.command == "status":
            print({"connected": "План подключён в локальном профиле.",
                   "permission_required": "Требуется разрешение на использование плана.",
                   "login_required": SIGN_IN_REQUIRED}[plan_status()])
        elif args.command == "login":
            login()
            print("План ChatGPT подключён. Управление лимитами: " + USAGE)
        else:
            logout()
            print("Вход в суфлёр завершён.")
    except (PlanError, OSError, win32crypt.error) as exc:
        print(str(exc) if isinstance(exc, PlanError) else "Ошибка доступа к локальному профилю.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
