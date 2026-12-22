"""Synthetic provider tests on the development PC. No real accounts, network provider, or phone."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack, nullcontext
import copy
import hashlib
import json
import threading
import time
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import plugin_plan as plan


def encoded(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


class NetworkTest(unittest.TestCase):
    def setUp(self):
        class Offline(Exception):
            pass
        class BadTLS(Offline):
            pass
        self.offline = Offline
        self.bad_tls = BadTLS
        module = SimpleNamespace(Session=MagicMock(), Timeout=Offline, ConnectionError=Offline,
                                 RequestException=Offline,
                                 exceptions=SimpleNamespace(SSLError=BadTLS, ProxyError=BadTLS))
        self.enterContext(patch.dict(sys.modules, {"requests": module}))
        self.session = module.Session.return_value.__enter__.return_value
        plan.plan_start()
        self.addCleanup(plan.plan_stop)
        self.enterContext(plan._ap_operation())

    def test_short_network_handover_retries_only_the_catalog(self):
        response = MagicMock()
        response.__enter__.return_value.status_code = 200
        self.session.request.side_effect = [self.offline(), response]
        with plan._ap_request("GET", plan._AP_API + "/models"):
            pass
        self.assertEqual(self.session.request.call_count, 2)
        self.assertFalse(self.session.trust_env)
        self.assertFalse(self.session.request.call_args.kwargs["allow_redirects"])

    def test_never_retry_post_or_certificate_error(self):
        for operation, endpoint, problem in [
                ("POST", plan._AP_API + "/responses", self.offline()),
                ("POST", plan._AP_ISSUER + "/api/accounts/oauth/token", self.offline()),
                ("GET", plan._AP_API + "/models", self.bad_tls())]:
            self.session.request.reset_mock()
            self.session.request.side_effect = problem
            with self.assertRaises(plan.PlanError):
                with plan._ap_request(operation, endpoint):
                    self.fail("unexpected response")
            self.session.request.assert_called_once()

    def test_denial_is_specific_without_echoing_details_or_replaying_a_request(self):
        private = "private-response-details"
        region = "unsupported_country_region_territory"
        for status, body, expected in (
                (403, {"error": {"code": region, "message": private}}, "регионе"),
                (403, {"code": region}, "регионе"),
                (403, {"error": {"code": "subscription_sharing_user_not_eligible"}}, "аккаунта"),
                (403, {"error": {"code": "subscription_sharing_route_not_supported"}}, "не поддерживает"),
                (403, {"error": {"code": "chatpass_v2_scope_not_authorized"}}, "разрешения"),
                (403, {"error": {"code": "chatpass_v2_invalid_authorization_context"}}, "разрешения"),
                (403, {"error": {"code": private, "message": private}}, "HTTP 403"),
                (403, {"error": {"code": [private]}}, "HTTP 403"),
                (403, None, "HTTP 403"),
                (503, {"error": {"code": "subscription_sharing_usage_unavailable"}}, "временно"),
                (503, {"error": "subscription_sharing_user_unavailable"}, "временно")):
            with self.subTest(status=status, body=body):
                self.session.request.reset_mock()
                response = self.session.request.return_value.__enter__.return_value
                response.status_code = status
                response.json.return_value = body
                response.json.side_effect = ValueError(private) if body is None else None
                with self.assertRaisesRegex(plan.PlanError, expected) as caught:
                    plan._ap_json("GET", plan._AP_API + "/models")
                self.assertNotIsInstance(caught.exception, plan.PlanLoginRequired)
                self.assertNotIn(private, str(caught.exception))
                self.assertNotIn("тариф", str(caught.exception))
                self.session.request.assert_called_once()

    def test_region_error_in_stream_does_not_return_partial_output(self):
        events = [b'data: {"type":"response.output_text.delta","delta":"partial"}', b'',
                  b'data: {"type":"response.failed","response":{"error":{"code":"unsupported_country_region_territory"}}}', b'']
        with self.assertRaisesRegex(plan.PlanError, "регионе"):
            plan._ap_collect(events)

    def test_cancel_between_attempts(self):
        cancelled = threading.Event()
        def disconnected(*args, **kwargs):
            cancelled.set()
            raise self.offline()
        self.session.request.side_effect = disconnected
        with self.assertRaisesRegex(plan.PlanError, "отменена"):
            with plan._ap_request("GET", plan._AP_API + "/models", cancelled=cancelled):
                self.fail("unexpected response")
        self.session.request.assert_called_once()

    def test_effort_respects_model_catalog_and_uses_responses_api_shape(self):
        body = {}
        plan._ap_reasoning(body, {}, None)
        self.assertEqual(body, {"reasoning": {"effort": "low"}})
        marker = SimpleNamespace(effort="max", actual_effort=None)
        plan._ap_reasoning(body, {"supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]}, marker)
        self.assertEqual(body["reasoning"]["effort"], "high")
        self.assertEqual(marker.actual_effort, "high")
        self.assertGreater(plan._ap_reply_timeout(marker), plan._ap_reply_timeout(None))
        body = {}
        plan._ap_reasoning(body, {"supported_reasoning_levels": []}, marker)
        self.assertNotIn("reasoning", body)
        self.assertIsNone(marker.actual_effort)
        marker.effort = "invalid"
        plan._ap_reasoning(body, {"supported_reasoning_efforts": ["medium", "max"]}, marker)
        self.assertEqual(body["reasoning"]["effort"], "medium")

    def test_all_supported_efforts_reach_http(self):
        for effort in plan._REASONING_EFFORTS:
            marker = threading.Event()
            marker.effort = marker.actual_effort = effort
            with patch.object(plan, "_ap_operation", return_value=nullcontext()), \
                    patch.object(plan, "_ap_access_token", return_value="sample"), \
                    patch.object(plan, "_ap_model", return_value={"slug": "test"}), \
                    patch.object(plan, "_ap_request") as post, patch.object(plan, "_ap_collect", return_value="ok"):
                plan.plan_generate("example", "rules", marker)
                self.assertEqual(post.call_args.kwargs["json"]["reasoning"], {"effort": effort})
                self.assertTrue(post.call_args.kwargs["json"]["stream"])
                self.assertFalse(post.call_args.kwargs["json"]["store"])


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.calls = []
        self.seen = {}
        self.kind = "complete"
        self.signature_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        stack = self.enterContext(ExitStack())
        self.fixture_lock = threading.Lock()

        @contextmanager
        def lock(wait=False):
            if not self.fixture_lock.acquire(blocking=wait):
                raise plan.PlanError("busy")
            try:
                yield
            finally:
                self.fixture_lock.release()

        stack.enter_context(patch.object(plan, "_ap_lock", lock))
        stack.enter_context(patch.object(plan, "_ap_load", lambda: copy.deepcopy(self.state)))
        stack.enter_context(patch.object(plan, "_ap_save", lambda state: setattr(self, "state", copy.deepcopy(state))))
        stack.enter_context(patch.object(plan, "_ap_signature", self.verify))
        stack.enter_context(patch.object(plan, "_ap_json", self.service))
        stack.enter_context(patch.object(plan, "_ap_request", self.stream))
        plan.plan_start()
        self.addCleanup(plan.plan_stop)

    def signed(self, **extra):
        now = int(time.time())
        claims = {"iss": plan._AP_ISSUER, "aud": "synthetic-client", "iat": now, "exp": now + 300,
                  "sub": "synthetic", "nonce": self.seen.get("nonce")}
        claims.update(extra)
        head = encoded(b'{"alg":"RS256","kid":"synthetic"}')
        body = encoded(json.dumps(claims).encode())
        signature = self.signature_key.sign((head + "." + body).encode(), padding.PKCS1v15(), hashes.SHA256())
        return ".".join([head, body, encoded(signature)])

    def verify(self, key, message, signature):
        try:
            self.signature_key.public_key().verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
            return True
        except InvalidSignature:
            return False

    def browser(self, url):
        values = {key: value[0] for key, value in parse_qs(urlsplit(url).query).items()}
        self.assertTrue(url.startswith(plan._AP_ISSUER + "/api/accounts/authorize?"))
        self.assertEqual(values["client_id"], "dynamic_agent_client")
        self.assertEqual(values["agent_name_hint"], plan._AP_NAME)
        self.assertTrue(values["ext_agent_host_id"].startswith("urn:uuid:"))
        self.seen = values

        def send_callback():
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            uri = values["redirect_uri"]
            with self.assertRaises(urllib.error.HTTPError) as rejected:
                opener.open(uri + "?state=bogus&code=bad", timeout=3)
            self.assertEqual(rejected.exception.code, 400)
            reply = urlencode({"code": "synthetic-code", "state": values["state"], "client_id": "synthetic-client"})
            with opener.open(uri + "?" + reply, timeout=3) as response:
                self.assertEqual(response.status, 200)

        self.browser_thread = threading.Thread(target=send_callback)
        self.browser_thread.start()

    def service(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/jwks.json"):
            if self.kind == "no_keys":
                raise plan.PlanError("offline")
            return {"keys": [{"kty": "RSA", "kid": "synthetic"}]}
        if url.endswith("/oauth/token"):
            form = kwargs["data"]
            self.assertEqual(form["client_id"], "synthetic-client")
            self.assertEqual(form["resource"], plan._AP_API)
            rotation = form["grant_type"] == "refresh_token"
            if rotation:
                self.assertEqual(form["refresh_token"], "refresh-1")
            else:
                self.assertEqual(form["code"], "synthetic-code")
                self.assertEqual(form["redirect_uri"], self.seen["redirect_uri"])
                digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                self.assertEqual(encoded(digest), self.seen["code_challenge"])
            return {"access_token": "synthetic-access", "refresh_token": "refresh-2" if rotation else "refresh-1",
                    "token_type": "Bearer", "expires_in": 3600, "scope": plan._AP_SCOPE, "id_token": self.signed()}
        self.assertEqual(url, plan._AP_API + "/models")
        return {"models": [{"visibility": "hide", "slug": "hidden"}, {"visibility": "list", "slug": "good"}]}

    def stream(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/revoke"):
            self.assertEqual(kwargs["data"]["token"], "refresh-2")
            return nullcontext(None)
        self.assertEqual(url, plan._AP_API + "/responses")
        self.assertEqual(kwargs["json"], {"model": "good", "input": [{"role": "user", "content": "own note"}],
                                         "reasoning": {"effort": "low"},
                                         "instructions": "write briefly", "store": False, "stream": True})
        lines = [b'data: {"type":"response.output_text.delta","delta":"draft"}', b'']
        if self.kind == "quota":
            lines += [b'data: {"type":"response.failed","response":{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}}', b'']
        elif self.kind == "complete":
            lines += [b'data: {"type":"response.completed"}', b'']
        response = type("Fixture", (), {"iter_lines": lambda _: iter(lines)})
        return nullcontext(response())

    def test_login_generate_refresh_resume_limit_interrupted_logout(self):
        self.assertEqual(plan.plan_status(), "login_required")
        with self.assertRaises(plan.PlanError):
            plan.plan_generate("own note", "write briefly")
        self.assertEqual(self.calls, [])
        plan.plan_login(self.browser)
        self.browser_thread.join(3)
        self.assertEqual(plan.plan_status(), "connected")
        self.assertEqual(plan.plan_generate("own note", "write briefly"), "draft")
        self.state["credentials"]["expires_at"] = 0
        self.kind = "no_keys"
        with self.assertRaisesRegex(plan.PlanError, "offline"):
            plan.plan_generate("own note", "write briefly")
        self.assertIn("pending_refresh", self.state)
        self.kind = "complete"
        self.assertEqual(plan.plan_generate("own note", "write briefly"), "draft")
        self.assertEqual(sum(url.endswith("/oauth/token") for _, url, _ in self.calls), 2)
        self.kind = "quota"
        with self.assertRaisesRegex(plan.PlanError, "лимит"):
            plan.plan_generate("own note", "write briefly")
        self.kind = "interrupted"
        with self.assertRaisesRegex(plan.PlanError, "прервался"):
            plan.plan_generate("own note", "write briefly")
        plan.plan_logout()
        self.assertEqual(plan.plan_status(), "login_required")

    def test_probe_uses_completed_live_text_and_the_selected_model(self):
        plan.plan_login(self.browser)
        self.browser_thread.join(3)
        self.assertEqual(plan.plan_generate("own note", "write briefly", include_model=True), ("good", "draft"))
        self.kind = "interrupted"
        with self.assertRaisesRegex(plan.PlanError, "прервался"):
            plan.plan_generate("own note", "write briefly", include_model=True)
        for status, code in ((401, None), (400, "invalid_grant"), (400, "invalid_token")):
            self.assertIsInstance(plan._ap_problem(status, code), plan.PlanLoginRequired)
        for status in (403, 429, 500):
            self.assertNotIsInstance(plan._ap_problem(status), plan.PlanLoginRequired)

    def test_identity_checks_signature_nonce_audience_issuer_time(self):
        self.seen["nonce"] = "expected"
        token = self.signed()
        self.assertEqual(plan._ap_identity(token, "synthetic-client", "expected"), "synthetic")
        for changes in ({"nonce": "wrong"}, {"aud": "wrong"}, {"iss": "https://other.invalid"}, {"exp": 0},
                        {"nbf": time.time()+300}, {"aud": ["synthetic-client", "other"]}):
            with self.subTest(changes=changes), self.assertRaises(plan.PlanError):
                plan._ap_identity(self.signed(**changes), "synthetic-client", "expected")
        with self.assertRaises(plan.PlanError):
            plan._ap_identity(token.rsplit(".", 1)[0] + "." + encoded(bytes(256)), "synthetic-client", "expected")

    def test_unload_or_logout_cancels_browser_wait(self):
        for cancel in (plan.plan_stop, plan.plan_logout):
            plan.plan_start()
            opened = threading.Event()
            errors = []
            def waiting():
                try:
                    plan.plan_login(lambda url: opened.set())
                except plan.PlanError as exc:
                    errors.append(str(exc))
            worker = threading.Thread(target=waiting)
            worker.start()
            self.assertTrue(opened.wait(2))
            cancel()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertTrue(errors)
            self.assertFalse(self.calls)

    def test_back_from_login_releases_lock_for_an_immediate_retry(self):
        opened = threading.Event()
        cancelled = threading.Event()
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(plan.plan_login, lambda _: opened.set(), cancelled)
            self.assertTrue(opened.wait(2))
            cancelled.set()
            with self.assertRaisesRegex(plan.PlanError, "отменена"):
                pending.result(timeout=2)
        self.assertFalse(self.calls)
        plan.plan_login(self.browser)
        self.browser_thread.join(2)
        self.assertEqual(plan.plan_status(), "connected")

    def test_cancel_while_fetching_models_does_not_send_a_prompt(self):
        plan.plan_login(self.browser)
        self.browser_thread.join(2)
        cancelled = threading.Event()
        def catalog(*args, **kwargs):
            cancelled.set()
            return {"models": [{"visibility": "list", "slug": "good"}]}
        with patch.object(plan, "_ap_json", catalog), patch.object(plan, "_ap_request") as request:
            with self.assertRaisesRegex(plan.PlanError, "отменена"):
                plan.plan_generate("own note", "write briefly", cancelled)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
