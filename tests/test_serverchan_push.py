import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECKIN = load_module("trae_checkin_serverchan", "trae_checkin.py")
MONITOR = load_module("trae_credit_monitor_serverchan", "trae_credit_monitor.py")


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """记录发出的请求，不联网。"""

    def __init__(self, payload=b'{"code": 0}', error=None):
        self.payload = payload
        self.error = error
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        if self.error:
            raise self.error
        return FakeResponse(self.payload)


def fake_urlopen(payload=b'{"code": 0}', error=None):
    calls = []

    def _open(req, timeout=None):
        calls.append(req)
        if error:
            raise error
        return FakeResponse(payload)

    _open.calls = calls
    return _open


def form_of(req):
    return urllib.parse.parse_qs(req.data.decode("utf-8"))


class ServerChanUrlTests(unittest.TestCase):
    def test_sctp_key_uses_ft07_domain(self):
        self.assertEqual(
            "https://1234.push.ft07.com/send/sctp1234tAbCdEf.send",
            CHECKIN.serverchan_url("sctp1234tAbCdEf"),
        )

    def test_plain_key_uses_sctapi(self):
        self.assertEqual(
            "https://sctapi.ftqq.com/SCT123abc.send",
            CHECKIN.serverchan_url("SCT123abc"),
        )

    def test_monitor_shares_same_url_rule(self):
        self.assertEqual(CHECKIN.serverchan_url("sctp77tXyZ"), MONITOR.serverchan_url("sctp77tXyZ"))


class CheckinServerChanTests(unittest.TestCase):
    def test_skips_when_sendkey_missing(self):
        fake = FakeOpener()
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": ""}, clear=False), \
                patch.object(CHECKIN, "_opener", fake):
            with redirect_stdout(io.StringIO()):
                self.assertFalse(CHECKIN.notify_serverchan("标题", "正文"))
        self.assertEqual([], fake.requests)

    def test_posts_title_and_desp_to_sctapi(self):
        fake = FakeOpener()
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": "SCT123abc"}, clear=False), \
                patch.object(CHECKIN, "_opener", fake):
            with redirect_stdout(io.StringIO()):
                self.assertTrue(CHECKIN.notify_serverchan("Trae 签到", "账号1 成功"))
        self.assertEqual(1, len(fake.requests))
        req = fake.requests[0]
        self.assertEqual("https://sctapi.ftqq.com/SCT123abc.send", req.full_url)
        form = form_of(req)
        self.assertEqual(["Trae 签到"], form["title"])
        self.assertEqual(["账号1 成功"], form["desp"])

    def test_sctp_key_hits_ft07_and_squashes_title_newlines(self):
        fake = FakeOpener()
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": "sctp1234tAbCdEf"}, clear=False), \
                patch.object(CHECKIN, "_opener", fake):
            with redirect_stdout(io.StringIO()):
                self.assertTrue(CHECKIN.notify_serverchan("Trae\nSOLO\r\n签到", "正文"))
        req = fake.requests[0]
        self.assertEqual("https://1234.push.ft07.com/send/sctp1234tAbCdEf.send", req.full_url)
        self.assertEqual(["Trae SOLO 签到"], form_of(req)["title"])

    def test_long_content_is_truncated(self):
        fake = FakeOpener()
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": "SCT123abc"}, clear=False), \
                patch.object(CHECKIN, "_opener", fake):
            with redirect_stdout(io.StringIO()):
                CHECKIN.notify_serverchan("标题", "x" * 40000)
        desp = form_of(fake.requests[0])["desp"][0]
        self.assertTrue(desp.endswith("...(内容过长已截断)"))
        self.assertLess(len(desp), 30100)

    def test_nonzero_code_is_failure(self):
        fake = FakeOpener(payload='{"code": 40001, "message": "bad sendkey"}'.encode("utf-8"))
        out = io.StringIO()
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": "SCT123abc"}, clear=False), \
                patch.object(CHECKIN, "_opener", fake):
            with redirect_stdout(out):
                self.assertFalse(CHECKIN.notify_serverchan("标题", "正文"))
        self.assertIn("bad sendkey", out.getvalue())

    def test_network_error_is_failure(self):
        fake = FakeOpener(error=urllib.error.URLError("boom"))
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": "SCT123abc"}, clear=False), \
                patch.object(CHECKIN, "_opener", fake):
            with redirect_stdout(io.StringIO()):
                self.assertFalse(CHECKIN.notify_serverchan("标题", "正文"))

    def test_push_fans_out_to_all_channels(self):
        with patch.object(CHECKIN, "notify") as qywx, \
                patch.object(CHECKIN, "notify_pushplus") as pushplus, \
                patch.object(CHECKIN, "notify_serverchan", return_value=True) as serverchan:
            sent = CHECKIN.push("🤖 Trae SOLO 多账号签到", "明细")
        qywx.assert_called_once_with("明细", "🤖 Trae SOLO 多账号签到")
        pushplus.assert_called_once_with("🤖 Trae SOLO 多账号签到", "明细")
        serverchan.assert_called_once_with("🤖 Trae SOLO 多账号签到", "明细")
        self.assertTrue(sent)

    def test_push_skips_serverchan_when_gated_off(self):
        with patch.object(CHECKIN, "notify") as qywx, \
                patch.object(CHECKIN, "notify_pushplus") as pushplus, \
                patch.object(CHECKIN, "notify_serverchan") as serverchan:
            sent = CHECKIN.push("标题", "正文", False)
        qywx.assert_called_once()
        pushplus.assert_called_once()
        serverchan.assert_not_called()
        self.assertFalse(sent)


class ServerChanPolicyTests(unittest.TestCase):
    """方糖每天 5 条额度：默认策略下，当天第一条必推，之后只推有变化的轮次。"""

    def _want(self, ok_n, hard_n, policy=None, pushed=None):
        env = {"SERVERCHAN_NOTIFY": policy} if policy is not None else {}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(CHECKIN, "load_state",
                             return_value={"pushed": "2026-12-10 00:23:11"} if pushed else {}):
            if policy is None:
                os.environ.pop("SERVERCHAN_NOTIFY", None)
            return CHECKIN.should_push_serverchan(ok_n, hard_n)

    def test_first_run_of_day_always_pushes(self):
        self.assertTrue(self._want(0, 0, pushed=False))

    def test_quiet_rerun_is_skipped(self):
        self.assertFalse(self._want(0, 0, pushed=True))

    def test_new_success_pushes(self):
        self.assertTrue(self._want(2, 0, pushed=True))

    def test_hard_failure_pushes(self):
        self.assertTrue(self._want(0, 1, pushed=True))

    def test_always_policy_pushes_every_run(self):
        self.assertTrue(self._want(0, 0, policy="always", pushed=True))

    def test_fail_policy_only_on_hard_failure(self):
        self.assertFalse(self._want(3, 0, policy="fail", pushed=True))
        self.assertTrue(self._want(0, 1, policy="fail", pushed=True))

    def test_off_policy_disables_serverchan(self):
        for value in ("0", "off"):
            self.assertFalse(self._want(5, 5, policy=value, pushed=False))


class MarkPushedTests(unittest.TestCase):
    def test_records_timestamp_and_keeps_done_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            with patch.object(CHECKIN, "STATE_FILE", path), redirect_stdout(io.StringIO()):
                CHECKIN.mark_done("账号1", {"status": "签到成功"})
                CHECKIN.mark_pushed()
                with open(path, encoding="utf-8") as fh:
                    state = json.load(fh)
        self.assertIn("pushed", state)
        self.assertIn("账号1", state["done"])


class MonitorServerChanTests(unittest.TestCase):
    def test_skips_when_sendkey_missing(self):
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": ""}, clear=False):
            self.assertFalse(MONITOR.notify_serverchan("标题", "正文"))

    def test_posts_to_ft07_for_sctp_key(self):
        fake = fake_urlopen()
        with patch.dict(os.environ, {"SERVERCHAN_SENDKEY": "sctp99tKey"}, clear=False), \
                patch.object(MONITOR.urllib.request, "urlopen", fake):
            with redirect_stdout(io.StringIO()):
                self.assertTrue(MONITOR.notify_serverchan("📊 Trae 积分监控", "账号1 剩余 80"))
        self.assertEqual("https://99.push.ft07.com/send/sctp99tKey.send", fake.calls[0].full_url)
        self.assertEqual(["账号1 剩余 80"], form_of(fake.calls[0])["desp"])

    def test_pushes_even_when_wecom_webhook_absent(self):
        acct = (1, "rt", "did", "账号1", None, "")
        env = {"QYWX_TOKEN": "", "WECHAT_WEBHOOK": "", "SERVERCHAN_SENDKEY": "sctp1tabc"}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(MONITOR, "iter_accts", return_value=iter([acct])), \
                patch.object(MONITOR, "load_cache", return_value={}), \
                patch.object(MONITOR, "save_cache"), \
                patch.object(MONITOR, "get_token", return_value=("tok", "did", "rt", None)), \
                patch.object(MONITOR, "credits_summary",
                             return_value={"total": 100.0, "used": 20.0, "remain": 80.0, "code": 0}), \
                patch.object(MONITOR, "entitlement_usage", return_value=None), \
                patch.object(MONITOR, "should_push_serverchan", return_value=True), \
                patch.object(MONITOR, "_mark_push_date") as marked, \
                patch.object(MONITOR, "notify") as qywx, \
                patch.object(MONITOR, "notify_serverchan", return_value=True) as serverchan:
            with redirect_stdout(io.StringIO()):
                MONITOR.main()
        qywx.assert_not_called()
        serverchan.assert_called_once()
        marked.assert_called_once()
        title, text = serverchan.call_args[0]
        self.assertIn("Trae 积分监控", title)
        self.assertIn("剩余 80.0", text)


class MonitorPolicyTests(unittest.TestCase):
    """监控按小时跑：方糖默认每天只推一次，失败时才额外推。"""

    def _want(self, fail_n, policy=None, last_date=""):
        env = {"SERVERCHAN_NOTIFY": policy} if policy is not None else {}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(MONITOR, "_last_push_date", return_value=last_date), \
                patch.object(MONITOR, "bj_now",
                             return_value=MONITOR.datetime.datetime(2026, 12, 10, 9, 0, tzinfo=MONITOR.datetime.timezone.utc)):
            if policy is None:
                os.environ.pop("SERVERCHAN_NOTIFY", None)
            return MONITOR.should_push_serverchan(fail_n)

    def test_default_pushes_once_per_day(self):
        self.assertTrue(self._want(0, last_date=""))
        self.assertFalse(self._want(0, last_date="2026-12-10"))

    def test_default_pushes_on_failure_even_if_already_pushed(self):
        self.assertTrue(self._want(1, last_date="2026-12-10"))

    def test_always_policy_ignores_state(self):
        self.assertTrue(self._want(0, policy="always", last_date="2026-12-10"))

    def test_fail_policy(self):
        self.assertFalse(self._want(0, policy="fail", last_date=""))
        self.assertTrue(self._want(2, policy="fail", last_date=""))

    def test_off_policy(self):
        self.assertFalse(self._want(3, policy="0", last_date=""))


if __name__ == "__main__":
    unittest.main()
