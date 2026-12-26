"""Exercise Render's real HTTP handler with temporary demo records."""
import http.client
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RenderTest(unittest.TestCase):
    def test_public_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, PORT="0", VANI_STORAGE="sqlite", VANI_TTS_MODE="browser",
                       VANI_PUBLIC_WORKFLOW="directory",
                       VANI_DB=str(Path(tmp) / "test.sqlite"))
            script = """
import sys, types, runpy
sys.path.insert(0, 'server/voice')
sys.modules['razorpay'] = types.ModuleType('razorpay')
class Options:
    def add_session_config_entry(self, *args):
        pass
sys.modules['onnxruntime'] = types.SimpleNamespace(SessionOptions=Options, InferenceSession=lambda *args,**kw: None)
class Samples:
    def clip(self,*args):return self
    def __mul__(self,n):return self
    def astype(self,t):return self
    def tobytes(self):return bytes(100)
engine = types.SimpleNamespace(create=lambda *args,**kw: (Samples(),24000))
sys.modules['kokoro_onnx'] = types.SimpleNamespace(Kokoro=types.SimpleNamespace(from_session=lambda *args:engine))
runpy.run_path('server/voice/careplus_app.py', run_name='__main__')
"""
            # Bind an ephemeral port and report the actual address to the parent.
            script = """
import http.server
original = http.server.ThreadingHTTPServer.server_activate
def activate(server):
    original(server)
    print(*server.server_address, flush=True)
http.server.ThreadingHTTPServer.server_activate = activate
""" + script
            with subprocess.Popen([sys.executable, "-c", script], cwd=ROOT, env=env,
                                  stdout=subprocess.PIPE, text=True) as proc:
                try:
                    for line in proc.stdout:
                        if line.startswith("0.0.0.0 "):
                            address, port = line.split()
                            break
                    else:
                        self.fail("Server did not bind")
                    self.assertEqual(address, "0.0.0.0")
                    def check(method, path, expected, data=None):
                        with closing(http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)) as client:
                            client.request(method, path, None if data is None else json.dumps(data), {"Content-Type":"application/json"})
                            response = client.getresponse()
                            self.assertEqual(response.status, expected)
                            return response.read()
                    check("HEAD", "/", 200)
                    check("GET", "/health", 200)
                    check("GET", "/api/queue-count", 200)
                    directory=json.loads(check("GET","/api/directory",200))["directory"]
                    self.assertEqual(list(directory),["hospital"])
                    opening = {"session":"test","greeting":True,"text":"Hello","voice":"af_heart","speed":0.9}
                    self.assertEqual(json.loads(check("POST","/api/call",200,opening))['tts'],'browser')
                    self.assertEqual(json.loads(check("POST","/api/voice",409,opening))['code'],'browser_tts')
                    self.assertIn("session",json.loads(check("POST","/api/call",200,{"session":"test"})))
                    for path in ("records", "desk", "storage", "phone/state"):
                        check("GET", "/api/" + path, 403)
                    for path in ("staff", "manual", "payment", "reminders"):
                        check("POST", "/api/" + path, 403, {})
                    reply = check("POST", "/api/ask", 200, {"question":"How much is an ECG?"})
                    self.assertIn("400", json.loads(reply)["reply"])
                finally:
                    proc.terminate()

