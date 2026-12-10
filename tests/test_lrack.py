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

"""Tests for lrack: U numbering order, 0U devices and daemon read errors.

The daemon is replaced by an in-memory fake; no network and no luna.ini are used.
"""

from __future__ import annotations

from typing import Any

import pytest

for _dep in ('argcomplete', 'hostlist', 'prettytable', 'termcolor', 'requests'):
    pytest.importorskip(_dep)

from utils import lrack  # noqa: E402


class FakeRest:
    """Answers GETs from canned racks and inventory, records POSTs."""

    def __init__(self, racks: dict[str, Any], inventory: list[dict[str, Any]]) -> None:
        self.racks = racks
        self.inventory = inventory
        self.posted: list[tuple[str, dict[str, Any]]] = []

    def get(self, route: str) -> dict[str, Any] | None:
        if route.startswith('config/rack/inventory'):
            return {'config': {'rack': {'inventory': self.inventory}}}
        name = route.split('/')[2] if route.count('/') == 2 else None
        racks = {k: v for k, v in self.racks.items() if name in (None, k)}
        return {'config': {'rack': racks}} if racks else None

    def post(self, route: str, payload: dict[str, Any]) -> tuple[bool, str]:
        self.posted.append((route, payload))
        return True, ''


class FakeResponse:
    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        self.status_code = status_code
        self.body = body
        self.text = str(body)

    def json(self) -> dict[str, Any]:
        return self.body


def _run(argv: list[str], rest: FakeRest) -> int:
    args = lrack.get_parser().parse_args(lrack.rewrite_easy(argv))
    try:
        lrack.HANDLERS[args.command](args, rest)
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _units(lines: list[str]) -> list[int]:
    """U numbers of the slot rows, top line first."""
    return [int(line.split('│')[0]) for line in lines if line.count('│') >= 2]


@pytest.mark.parametrize(('order', 'top_to_bottom'), [
    ('ascending', [1, 2, 3]),
    (None, [1, 2, 3]),
    ('descending', [3, 2, 1]),
])
def test_order_matches_the_rack_view(order: str | None, top_to_bottom: list[int]) -> None:
    """Ascending draws U1 at the top and descending at the bottom, as the web Rack View."""
    rack = {'size': 3, 'order': order, 'devices': []}
    assert _units(lrack.render_rack('r', rack).splitlines()) == top_to_bottom
    assert _units(lrack.render_panel('r', rack)[0]) == top_to_bottom


def test_place_keeps_a_zero_height_device_at_zero() -> None:
    """A 0U device keeps height 0 when placed; only a missing height defaults to 1U."""
    inventory = [{'name': 'pdu01', 'type': 'otherdevices', 'height': 0},
                 {'name': 'node001', 'type': 'node'}]
    rest = FakeRest({'rack01': {'size': 42, 'devices': []}}, inventory)
    assert _run(['place', 'pdu01,node001', '-r', 'rack01', '-p', '10'], rest) == 0
    placed = rest.posted[-1][1]['config']['rack']['rack01']['devices']
    assert [(d['name'], d['height']) for d in placed] == [('pdu01', 0), ('node001', 1)]


def test_auto_placed_zero_height_device_stays_inside_a_descending_rack() -> None:
    """Auto-placement starts at the top U of a descending rack, also for a 0U device."""
    inventory = [{'name': 'pdu01', 'type': 'otherdevices', 'height': 0}]
    rest = FakeRest({'rack01': {'size': 42, 'order': 'descending', 'devices': []}}, inventory)
    assert _run(['place', 'pdu01', '-r', 'rack01'], rest) == 0
    placed = rest.posted[-1][1]['config']['rack']['rack01']['devices']
    assert [(d['name'], d['height']) for d in placed] == [('pdu01', 0)]
    assert 1 <= placed[0]['position'] <= 42


def test_zero_height_device_takes_no_units() -> None:
    rack = {'size': 42, 'devices': [
        {'name': 'pdu01', 'type': 'otherdevices', 'position': 10, 'height': 0},
        {'name': 'node001', 'type': 'node', 'position': 11, 'height': None}]}
    assert lrack._used(rack) == 1
    assert lrack.occupied_slots(rack['devices']) == {11: 'node001'}


def test_get_error_status_is_reported_not_read_as_empty(
        capsys: pytest.CaptureFixture[str]) -> None:
    """A 403 or 500 on a read exits non-zero with the daemon message."""
    rest = lrack.Rest.__new__(lrack.Rest)
    rest.base, rest.timeout, rest.verify, rest.token = 'https://ctl', 20, False, 'tok'

    class Session:
        def get(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse(500, {'message': 'database is locked'})

    rest.session = Session()
    with pytest.raises(SystemExit) as exc:
        rest.get('config/rack')
    assert exc.value.code == 1
    assert 'database is locked' in capsys.readouterr().err


def test_get_404_still_means_none() -> None:
    rest = lrack.Rest.__new__(lrack.Rest)
    rest.base, rest.timeout, rest.verify, rest.token = 'https://ctl', 20, False, 'tok'

    class Session:
        def get(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse(404, {'message': 'Rack nosuch not found'})

    rest.session = Session()
    assert rest.get('config/rack/nosuch') is None


def test_show_unknown_rack_fails_without_claiming_no_racks(
        capsys: pytest.CaptureFixture[str]) -> None:
    rest = FakeRest({'rack01': {'size': 42, 'devices': []}}, [])
    assert _run(['show', 'nosuch'], rest) == 1
    out = capsys.readouterr()
    assert 'no racks defined' not in out.out
    assert 'rack nosuch not found' in out.err
