import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

import requests

import colab_bridge


class TestColabOAuthFlow(unittest.TestCase):
    def test_parse_oauth_code_input_variants(self):
        code, state = colab_bridge._parse_oauth_code_input("4/0Abco6Ul_TEST-CODE123")
        self.assertEqual(code, "4/0Abco6Ul_TEST-CODE123")
        self.assertEqual(state, "")

        # Copy from gcloud landing page with trailing "Copy" button text
        code, state = colab_bridge._parse_oauth_code_input("4/0Abco6Ul_TEST-CODE123\nCopy\n")
        self.assertEqual(code, "4/0Abco6Ul_TEST-CODE123")
        self.assertEqual(state, "")

        # URL-encoded bare auth code
        code, state = colab_bridge._parse_oauth_code_input("4%2F0Abco6Ul_ENCODED")
        self.assertEqual(code, "4/0Abco6Ul_ENCODED")
        self.assertEqual(state, "")

        # Full callback URL with state and code
        url = (
            "https://sdk.cloud.google.com/applicationdefaultauthcode.html"
            "?state=STATE_ABC&code=4/0Abco6Ul_FROM_URL&scope=email%20profile"
        )
        code, state = colab_bridge._parse_oauth_code_input(url)
        self.assertEqual(code, "4/0Abco6Ul_FROM_URL")
        self.assertEqual(state, "STATE_ABC")

    def test_pkce_history_resolves_older_state_after_multiple_auth_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkce_file = os.path.join(tmp, "pkce_verifier.txt")
            hist_file = os.path.join(tmp, "pkce_verifiers.json")
            with patch.object(colab_bridge, "PKCE_VERIFIER_PATH", pkce_file), patch.object(
                colab_bridge, "PKCE_HISTORY_PATH", hist_file
            ):
                colab_bridge._record_pkce_verifier("verifier_first", "state_1")
                colab_bridge._record_pkce_verifier("verifier_second", "state_2")
                self.assertEqual(colab_bridge._resolve_pkce_verifier(""), "verifier_second")
                self.assertEqual(colab_bridge._resolve_pkce_verifier("state_1"), "verifier_first")
                self.assertEqual(colab_bridge._resolve_pkce_verifier("state_2"), "verifier_second")

    def test_cmd_auth_code_handles_google_expanded_oidc_scopes(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkce_file = os.path.join(tmp, "pkce_verifier.txt")
            hist_file = os.path.join(tmp, "pkce_verifiers.json")
            tok_file = os.path.join(tmp, "token.json")
            prof_file = os.path.join(tmp, "account_profile.json")
            acc_dir = os.path.join(tmp, "accounts")

            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.text = json.dumps(
                {
                    "access_token": "ya29.fake_access_token",
                    "expires_in": 3599,
                    "refresh_token": "1//fake_refresh_token",
                    "scope": (
                        "email profile "
                        "https://www.googleapis.com/auth/colaboratory "
                        "https://www.googleapis.com/auth/cloud-platform "
                        "https://www.googleapis.com/auth/drive.file "
                        "https://www.googleapis.com/auth/userinfo.profile "
                        "https://www.googleapis.com/auth/userinfo.email "
                        "openid"
                    ),
                    "token_type": "Bearer",
                }
            )
            mock_resp.content = mock_resp.text.encode("utf-8")
            mock_resp.headers = {"Content-Type": "application/json"}

            prev_relax = os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
            try:
                with patch.object(colab_bridge, "PKCE_VERIFIER_PATH", pkce_file), patch.object(
                    colab_bridge, "PKCE_HISTORY_PATH", hist_file
                ), patch.object(colab_bridge, "TOKEN_CONFIG_PATH", tok_file), patch.object(
                    colab_bridge, "ACCOUNT_PROFILE_CACHE_PATH", prof_file
                ), patch.object(
                    colab_bridge, "ACCOUNTS_STORE_DIR", acc_dir
                ), patch.object(
                    requests.Session, "request", return_value=mock_resp
                ), patch.object(
                    colab_bridge, "_get_account_email", return_value="researcher@example.com"
                ), patch.object(
                    colab_bridge, "_clear_local_session_store"
                ), patch.object(
                    colab_bridge,
                    "cmd_auth_status",
                    side_effect=lambda: print(json.dumps({"ok": True, "logged_in": True, "email": "researcher@example.com"})),
                ):
                    colab_bridge._record_pkce_verifier("v" * 64, "state_xyz")
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        colab_bridge.cmd_auth_code("4/0Abco6Ul_TEST_CODE")
                    out = json.loads(buf.getvalue().strip())
                    self.assertTrue(out["ok"])
                    self.assertTrue(out["logged_in"])
                    self.assertTrue(os.path.exists(tok_file))
                    self.assertFalse(os.path.exists(pkce_file))
                    self.assertFalse(os.path.exists(hist_file))
                    self.assertNotIn("OAUTHLIB_RELAX_TOKEN_SCOPE", os.environ)
            finally:
                if prev_relax is None:
                    os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
                else:
                    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = prev_relax


if __name__ == "__main__":
    unittest.main()
