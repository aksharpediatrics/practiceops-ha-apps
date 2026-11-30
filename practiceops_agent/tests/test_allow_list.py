"""The agent executes only calls on its allow-list (method and path prefix); anything else is refused and reported."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent  # noqa: E402

# Every call PracticeOps's network plan sends today (backend app/core/unifi_network, December 2026).
SENT_TODAY = [
    ("GET", "/proxy/network/api/s/default/rest/networkconf"), ("GET", "/proxy/network/api/s/default/rest/wlanconf"),
    ("GET", "/proxy/network/api/s/default/stat/device"), ("GET", "/proxy/network/api/s/default/stat/health"),
    ("GET", "/proxy/network/api/s/default/stat/sta"), ("GET", "/proxy/network/api/s/default/stat/sysinfo"),
    ("GET", "/proxy/network/v2/api/site/default/clients/active"),
    ("GET", "/proxy/network/v2/api/site/default/clients/history?withinHours=24"),
    ("GET", "/proxy/network/v2/api/site/default/wan/enriched-configuration"),
    ("POST", "/proxy/network/api/s/default/stat/report/5minutes.site"),
    ("POST", "/proxy/network/api/s/default/stat/report/archive.speedtest"),
    ("POST", "/proxy/network/api/s/default/stat/report/daily.site"),
    ("POST", "/proxy/network/api/s/default/stat/report/hourly.ap"),
    ("POST", "/proxy/network/api/s/default/stat/report/hourly.site"),
    ("POST", "/proxy/network/api/s/default/stat/rogueap"),
    ("POST", "/proxy/network/v2/api/site/default/system-log/all"),
]


def test_everything_the_backend_sends_today_is_allowed():
    for method, path in SENT_TODAY:
        assert agent.network_call_allowed(method, path), (method, path)


def test_anything_else_is_refused():
    for method, path in [
        ("DELETE", "/proxy/network/api/s/default/stat/device"),                 # wrong method
        ("PUT", "/proxy/network/api/s/default/rest/networkconf/abc"),           # a change
        ("POST", "/proxy/network/api/s/default/cmd/devmgr"),                    # a command (restart a device)
        ("POST", "/proxy/network/api/s/default/stat/device"),                   # stat/device is read with GET only
        ("GET", "/proxy/network/api/s/default/stat/../cmd/devmgr"),             # traversal
        ("GET", "/proxy/network/api/s/default/stat/%2e%2e/cmd/devmgr"),         # encoded traversal
        ("GET", "//evil.example/proxy/network/api/s/default/stat/health"),
        ("GET", "http://evil.example/proxy/network/api/s/default/stat/health"),
        ("GET", "/api/auth/login"),
        (None, None),
    ]:
        assert not agent.network_call_allowed(method, path), (method, path)


class _Ops:
    def __init__(self, plan):
        self.plan, self.sent = plan, []

    def call(self, path, body=None, timeout=120):
        self.sent.append((path, body))
        return self.plan if path == "/office-agent/network/plan" else {}


class _Network:
    def __init__(self):
        self.calls = []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        return {"data": []}


def test_network_step_refuses_and_reports_a_call_not_on_the_list():
    a = agent.Agent.__new__(agent.Agent)
    a.ops = _Ops({"now_ms": 1, "calls": [
        {"key": "health", "method": "GET", "path": "/proxy/network/api/s/default/stat/health"},
        {"key": "restart", "method": "POST", "path": "/proxy/network/api/s/default/cmd/devmgr",
         "body": {"cmd": "restart"}}]})
    a.network, a.state = _Network(), {}
    a.network_step()
    assert ("POST", "/proxy/network/api/s/default/cmd/devmgr") not in a.network.calls
    collect = next(body for path, body in a.ops.sent if path == "/office-agent/network/collect")
    assert [r["key"] for r in collect["results"]] == ["health"]
    assert collect["refused"] == ["POST /proxy/network/api/s/default/cmd/devmgr"]
