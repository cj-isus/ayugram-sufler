"""Synthetic provider tests on the development PC. No real accounts, network provider, or phone."""
import base64
from contextlib import contextmanager, ExitStack, nullcontext
import copy
import hashlib
import json
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import plugin_plan as plan


def encoded(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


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


if __name__ == "__main__":
    unittest.main()
