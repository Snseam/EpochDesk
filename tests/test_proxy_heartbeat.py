import json
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import colab_bridge


class _FakeWebSocket:
    def __init__(self):
        self.pings = []
        self.sent = []

    def settimeout(self, _timeout):
        pass

    def ping(self, payload):
        self.pings.append(payload)

    def send(self, payload):
        self.sent.append(json.loads(payload))

    def recv_data(self, control_frame=False):
        raise colab_bridge.websocket.WebSocketTimeoutException()


class TestProxyHeartbeat(unittest.TestCase):
    EXPECTED_KEEPALIVE_CODE = "_epochdesk_hb = 1"
    EXPECTED_CLIENT_HB_CODE = (
        "import pathlib; pathlib.Path('/tmp/.epochdesk_client_hb').touch(); _epochdesk_hb = 1"
    )

    def _sent_code(self, **kwargs):
        ws = _FakeWebSocket()
        ok = colab_bridge._send_proxy_ws_heartbeat(ws, "session-1", **kwargs)
        self.assertTrue(ok)
        self.assertEqual(ws.pings, ["epochdesk"])
        self.assertEqual(len(ws.sent), 1)
        msg = ws.sent[0]
        self.assertEqual(msg["header"]["session"], "session-1")
        self.assertEqual(msg["header"]["msg_type"], "execute_request")
        return msg["content"]["code"]

    def test_client_heartbeat_touches_the_file_app_py_reads(self):
        code = self._sent_code(touch_client_hb=True)
        self.assertEqual(code, self.EXPECTED_CLIENT_HB_CODE)
        compile(code, "<hb>", "exec")

    def test_proxy_keepalive_only_pokes_the_kernel(self):
        code = self._sent_code(touch_client_hb=False)
        self.assertEqual(code, self.EXPECTED_KEEPALIVE_CODE)
        compile(code, "<hb>", "exec")

    def test_default_omits_client_heartbeat_touch(self):
        ws = _FakeWebSocket()
        ok = colab_bridge._send_proxy_ws_heartbeat(ws, "session-1")
        self.assertTrue(ok)
        self.assertEqual(ws.pings, ["epochdesk"])
        self.assertEqual(len(ws.sent), 1)
        code = ws.sent[0]["content"]["code"]
        self.assertEqual(code, self.EXPECTED_KEEPALIVE_CODE)
        compile(code, "<hb>", "exec")


if __name__ == "__main__":
    unittest.main()
