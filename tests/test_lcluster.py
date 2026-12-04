# This code is part of the TrinityX software suite
# Copyright (C) 2026  ClusterVision Solutions b.v.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>

"""lcluster stays bounded when Slurm, Prometheus or IPMI do not answer."""

import pytest
import urllib3.connection
from hostlist import expand_hostlist

import utils.lcluster as lcluster

INI = "[API]\nUSERNAME=u\nPASSWORD=p\nSECRET_KEY=k\nPROTOCOL=http\nENDPOINT=127.0.0.1:7050\nVERIFY_CERTIFICATE=no\n"


@pytest.fixture
def lc(tmp_path, monkeypatch):
    ini = tmp_path / "luna.ini"
    ini.write_text(INI)
    monkeypatch.setattr(lcluster, "INI_FILE", str(ini))
    monkeypatch.setattr(lcluster.LCluster, "daemon_validation", lambda self: None)
    monkeypatch.setattr("urllib3.util.retry.time.sleep", lambda seconds: None)
    return lcluster.LCluster()


def count_refused_connects(monkeypatch):
    calls = []

    def refuse(self):
        calls.append(1)
        raise ConnectionRefusedError()

    monkeypatch.setattr(urllib3.connection.HTTPConnection, "connect", refuse)
    return calls


def test_refused_slurm_port_is_retried_briefly(lc, monkeypatch):
    calls = count_refused_connects(monkeypatch)
    monkeypatch.setattr(lc, "_slurm_header_candidates", lambda try_token: [{}])
    assert lc._probe_slurm_http("http://127.0.0.1:6820", "x") is None
    assert 16 <= len(calls) <= 16 * 5


def test_refused_prometheus_is_retried_briefly(lc, monkeypatch):
    calls = count_refused_connects(monkeypatch)
    assert lc.get_prometheus_status() is None
    assert 1 <= len(calls) <= 5


def scontrol_calls(lc, monkeypatch, ping):
    calls = []

    def fake_run_cmd(cmd=None, timeout=30):
        calls.append(cmd)
        if cmd == "scontrol ping":
            return ping
        return 1, "", "", ""

    monkeypatch.setattr(lc, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(lcluster.shutil, "which", lambda name: "/usr/bin/" + name)
    lc.slurm_scontrol_state(["node001"])
    return calls


@pytest.mark.parametrize(
    "ping",
    [
        (1, "Slurmctld(primary) at head is DOWN\n*****\n** RESTORE SLURMCTLD DAEMON TO SERVICE **\n", "", ""),
        (124, "", "", "timeout"),
    ],
)
def test_slurm_that_is_off_is_asked_once(lc, monkeypatch, ping):
    assert scontrol_calls(lc, monkeypatch, ping) == ["scontrol ping"]


@pytest.mark.parametrize(
    "ping",
    [
        (0, "Slurmctld(primary) at head is UP\n", "", ""),
        (0, "Slurmctld(primary) at head is UP\nSlurmctld(backup) at spare is DOWN\n", "", ""),
        (1, "Slurmctld(primary) at head is DOWN\nSlurmctld(backup) at spare is UP\n", "", ""),
    ],
)
def test_slurm_with_any_controller_up_is_queried(lc, monkeypatch, ping):
    assert scontrol_calls(lc, monkeypatch, ping)[1] == "scontrol show nodes --json"


class Reply:
    status_code = 200
    content = b""

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class FakeDaemon:
    """Answers power status per node; answer(node, now) is 'on', 'off', ('fail', text) or None for silence."""

    def __init__(self, answer, clock):
        self.answer = answer
        self.clock = clock
        self.requests = []

    def post(self, url, daemon, payload):
        self.requests.append(expand_hostlist(payload["control"]["power"]["status"]["hostlist"]))
        return Reply({"request_id": str(len(self.requests))})

    def get(self, url, daemon):
        nodes = self.requests[int(url.rsplit("/", 1)[1]) - 1]
        power = {"on": {}, "off": {}}
        failed = {}
        for node in nodes:
            state = self.answer(node, self.clock["now"])
            if state in ("on", "off"):
                power[state][node] = "None"
            elif state:
                failed[node] = state[1]
        return Reply({"control": {"power": power, "failed": failed}})


TIMEOUT = ("fail", "Command execution failed with exit code -9: ")
REFUSED = ("fail", "Command execution failed with exit code 1: Error: Unable to establish IPMI v2 / RMCP+ session")


def run_checkup(lc, monkeypatch, count, answer, silent=(), no_address=()):
    clock = {"now": 0.0}
    daemon = FakeDaemon(answer, clock)
    names = [f"node{index:04d}" for index in range(1, count + 1)]
    rows = []
    monkeypatch.setattr(lcluster, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(lcluster, "sleep", lambda seconds: clock.update(now=clock["now"] + seconds))
    monkeypatch.setattr(lc, "_run_with_loader", lambda message, function, *args, **kwargs: function(*args, **kwargs))
    config = {
        name: {"status": "up", "interfaces": [] if name in no_address else [{"interface": "BMC", "ipaddress": f"10.148.0.{index}"}]}
        for index, name in enumerate(names, start=1)
    }
    monkeypatch.setattr(lc, "get_data", lambda url, daemon_call: {"config": {"node": config}})
    monkeypatch.setattr(lc, "_silent_bmcs", lambda bmc_address: {name for name in bmc_address if name in silent}, raising=False)
    monkeypatch.setattr(lc, "get_overview", lambda hostnames: {})
    monkeypatch.setattr(lc, "call_slurm", lambda nodes: {name: "IDLE" for name in nodes})
    monkeypatch.setattr(lc, "post_data", daemon.post)
    monkeypatch.setattr(lc, "get_data_real", daemon.get)
    monkeypatch.setattr(lc, "_stream_table_rows", lambda batch, widths: rows.extend(batch))
    lc.health_checkup()
    strip = lcluster.ANSI_ESCAPE_RE.sub
    return daemon, clock, [(strip("", row[1]), strip("", row[4])) for row in rows]


def test_all_bmcs_answer_every_node_is_asked_once_and_rows_stay_in_order(lc, monkeypatch):
    daemon, _, rows = run_checkup(lc, monkeypatch, 50, lambda node, now: "on")
    asked = [node for request in daemon.requests for node in request]
    assert sorted(asked) == sorted(set(asked)) and len(asked) == 50
    assert [name for name, _ in rows] == [f"node{index:04d}" for index in range(1, 51)]
    assert {cell for _, cell in rows} == {"ON"}


def test_silent_bmcs_are_not_asked_and_the_rest_are(lc, monkeypatch, capsys):
    silent = {"node0003", "node0017"}
    daemon, _, rows = run_checkup(lc, monkeypatch, 60, lambda node, now: "off", silent=silent)
    asked = {node for request in daemon.requests for node in request}
    assert asked == {f"node{index:04d}" for index in range(1, 61)} - silent
    states = dict(rows)
    assert states["node0003"] == "NO BMC ANSWER" and states["node0040"] == "OFF"
    assert "2 of 60 BMCs did not answer" in capsys.readouterr().err


def test_dead_bmc_network_sends_no_ipmi_request_at_all(lc, monkeypatch):
    names = {f"node{index:04d}" for index in range(1, 1001)}
    daemon, clock, rows = run_checkup(lc, monkeypatch, 1000, lambda node, now: TIMEOUT, silent=names)
    assert daemon.requests == [] and len(rows) == 1000
    assert {cell for _, cell in rows} == {"NO BMC ANSWER"}
    assert clock["now"] == 0


def test_node_without_bmc_address_is_left_to_the_daemon(lc, monkeypatch):
    daemon, _, rows = run_checkup(lc, monkeypatch, 3, lambda node, now: TIMEOUT, silent=("node0001",), no_address=("node0002",))
    assert {node for request in daemon.requests for node in request} == {"node0002", "node0003"}


def test_refused_login_still_counts_as_an_answer(lc, monkeypatch):
    daemon, _, rows = run_checkup(lc, monkeypatch, 40, lambda node, now: REFUSED)
    assert sum(len(request) for request in daemon.requests) == 40
    assert not any(cell == "NO BMC ANSWER" for _, cell in rows)


class FakeSocket:
    sent = []
    alive = set()

    def __init__(self, *args):
        self.inbox = []

    def sendto(self, packet, target):
        FakeSocket.sent.append(target)
        if target[0] in FakeSocket.alive:
            self.inbox.append((b"pong", target))

    def recvfrom(self, size):
        return self.inbox.pop(0)

    def close(self):
        pass


def probe(lc, monkeypatch, addresses, alive):
    FakeSocket.sent, FakeSocket.alive = [], set(alive)
    monkeypatch.setattr(lcluster.socket, "socket", FakeSocket)
    monkeypatch.setattr(lcluster.select, "select", lambda r, w, x, wait: (r if r[0].inbox else [], [], []))
    return lc._silent_bmcs(addresses)


def test_presence_ping_reports_only_the_silent_bmcs(lc, monkeypatch):
    addresses = {"a": "10.0.0.1", "b": "10.0.0.2", "c": "fe80::1", "d": "not-an-address"}
    assert probe(lc, monkeypatch, addresses, alive={"10.0.0.1"}) == {"b"}


def test_silent_bmc_is_pinged_twice_and_an_answering_one_once(lc, monkeypatch):
    probe(lc, monkeypatch, {"a": "10.0.0.1", "b": "10.0.0.2"}, alive={"10.0.0.1"})
    assert FakeSocket.sent.count(("10.0.0.1", 623)) == 1 and FakeSocket.sent.count(("10.0.0.2", 623)) == 2
