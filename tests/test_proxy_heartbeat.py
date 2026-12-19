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
        self.sent = []

    def settimeout(self, _timeout):
        pass

    def ping(self, _payload):
        pass

    def send(self, payload):
        self.sent.append(json.loads(payload))

    def recv_data(self, control_frame=False):
        raise colab_bridge.websocket.WebSocketTimeoutException()


class TestProxyHeartbeat(unittest.TestCase):
    def _sent_code(self, touch_client_hb):
        ws = _FakeWebSocket()
        ok = colab_bridge._send_proxy_ws_heartbeat(ws, "session-1", touch_client_hb=touch_client_hb)
        self.assertTrue(ok)
        self.assertEqual(len(ws.sent), 1)
        return ws.sent[0]["content"]["code"]

    def test_client_heartbeat_touches_the_file_app_py_reads(self):
        code = self._sent_code(touch_client_hb=True)
        self.assertIn("pathlib.Path('/tmp/.epochdesk_client_hb').touch()", code)
        self.assertTrue(code.endswith("_epochdesk_hb = 1"))

    def test_proxy_keepalive_only_pokes_the_kernel(self):
        self.assertEqual(self._sent_code(touch_client_hb=False), "_epochdesk_hb = 1")


if __name__ == "__main__":
    unittest.main()
