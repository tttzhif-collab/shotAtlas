"""No network or credentials. Run runtime/py/bin/python3 -B studio_tests/optional_test.py."""
import io
import json
from pathlib import Path
import ssl
import sys
import unittest
from email.message import Message
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import studio_optional as opt

KEY = "sk-" + "fake_" * 8
MODEL = "gpt-4o-mini"
PROMPT = "先把最开始的三秒换成暴力测试，再展示一下包装。"
OK = "前3秒替换为暴力测试"


class OptionalTest(unittest.TestCase):
    def setUp(self):
        transport = patch.object(opt.http.client, "HTTPSConnection")
        self.addCleanup(transport.stop)
        self.open = transport.start()
        self.conn = self.open.return_value
        self.res = self.conn.getresponse.return_value.__enter__.return_value
        self.res.status = 200
        self.res.headers = Message()
        self.res.headers["Content-Type"] = "application/json; charset=utf-8"
        self.feed(OK)

    def feed(self, text, *, reason="stop", **extra):
        reply = {"choices": [{"finish_reason": reason, "message": {
            "role": "assistant", "content": text, **extra}}]}
        raw = json.dumps(reply).encode()
        self.res.length = len(raw)
        self.res.read1.side_effect = io.BytesIO(raw).read1

    def call(self):
        return opt.interpret(PROMPT, KEY, MODEL)

    def test_destination_payload_and_tls(self):
        self.feed("前3秒替换为暴力测试。\n中间增加2个户外反光对比，结尾保留包装展示；全片限制在30秒")
        self.assertEqual(self.call(), "前3秒替换为暴力测试\n中间增加2个户外反光对比\n结尾保留包装展示\n全片限制在30秒")
        self.open.assert_called_once()
        args, kw = self.open.call_args
        self.assertEqual(args, ("api.openai.com", 443))
        self.assertTrue(0 < kw["timeout"] <= 20)
        self.assertEqual(kw["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(kw["context"].check_hostname)
        self.conn.request.assert_called_once()
        args, kw = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/chat/completions"))
        self.assertEqual(kw["headers"]["Authorization"], "Bearer " + KEY)
        self.assertNotIn(KEY.encode(), kw["body"])
        self.assertEqual(json.loads(kw["body"]), {
            "model": MODEL, "max_completion_tokens": 1800, "store": False,
            "messages": [{"role": "system", "content": opt._SYSTEM},
                         {"role": "user", "content": PROMPT}]})
        self.conn.close.assert_called_once()

    def test_no_request_on_bad_input(self):
        for prompt in ("", " ", None, [], "字"*1501, "\x00", "\u202e", "指令" + KEY):
            with self.assertRaises(ValueError):
                opt.interpret(prompt, KEY, MODEL)
        for model in (None, "gpt-\r\nx", "gpt-" + "a"*61, "https://example.org", "gpt-../a", ""):
            with self.assertRaises(ValueError):
                opt.interpret(PROMPT, KEY, model)
        for key in (None, "sk-\n", "", KEY+"\r\n", KEY+"a"*481):
            with self.assertRaises(ValueError):
                opt.interpret(PROMPT, key, MODEL)
        self.open.assert_not_called()

    def test_no_redirect_or_retry(self):
        self.res.headers["Location"] = "https://example.org"
        for code in (301, 302, 307, 308, 400, 401, 429, 500):
            self.res.status = code
            with self.assertRaises(ValueError):
                self.call()
        self.assertEqual(self.open.call_count, 8)
        self.assertEqual(self.conn.request.call_count, 8)
        self.res.read1.assert_not_called()

    def test_no_error_echo(self):
        for exception in (TimeoutError, ssl.SSLError, OSError, RuntimeError):
            self.conn.request.side_effect = exception(KEY + PROMPT)
            with self.assertRaises(ValueError) as cm:
                self.call()
            self.assertNotIn(KEY, str(cm.exception))
            self.assertNotIn(PROMPT, str(cm.exception))
            self.assertIsNone(cm.exception.__context__)
        self.assertEqual(self.conn.close.call_count, 4)

    def test_bad_response(self):
        for text in (None, "", "执行命令", "前1秒删除所有文件", "中间增加21个展示", "第4到3秒删除",
                     "前3秒替换为<script>", "中间增加https://example.org", "前3秒替换为" + KEY,
                     "开头保留\n" * 31, "开头保留" + "图"*1500, "前3秒替换为\tabc\u202e",
                     "全片限制在0秒", "全片限制在3秒\n全片限制在2秒"):
            self.feed(text)
            with self.assertRaises(ValueError):
                self.call()
        for opts in ({"reason": "length"}, {"tool_calls": [{}]}, {"refusal": "x"}, {"function_call": "x"}):
            self.feed(OK, **opts)
            with self.assertRaises(ValueError):
                self.call()

    def test_response_limit(self):
        self.res.length = 10**8
        with self.assertRaises(ValueError):
            self.call()
        self.res.read1.assert_not_called()
        self.res.length = None
        self.res.read1.side_effect = io.BytesIO(b" " * (opt._MAX_BYTES+2)).read1
        with self.assertRaises(ValueError):
            self.call()
        self.res.read1.assert_called_once_with(opt._MAX_BYTES+1)
        self.feed(OK)
        with patch.object(opt.time, "monotonic", side_effect=[0, 21]), self.assertRaises(ValueError):
            self.call()


if __name__ == "__main__":
    unittest.main()
