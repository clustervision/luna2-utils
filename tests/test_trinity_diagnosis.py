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

"""Tests for the services trix-diag reports (TRIX-1128).

A controller runs dhcpd or Kea, and slapd or 389 Directory Server. Pin that the report
names the one in use, and that a controller with neither still fails.
"""

from __future__ import annotations

import glob

import pytest

pytest.importorskip('termcolor')

from utils import trinity_diagnosis  # noqa: E402

OTHERS = ['chronyd', 'named', 'mariadb', 'nfs-server', 'nginx', 'luna2-daemon', 'aria2c',
          'sssd', 'slurmctld', 'grafana-server', 'prometheus-server', 'httpd']


def run(units: dict[str, str], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], removed: tuple[str, ...] = ()) -> tuple[list[str], object]:
    """Run trix-diag against the given units; return the reported names and the exit code.

    Every dirsrv@<instance> unit has its instance directory; removed names instances that were deleted.
    """
    instances = [unit.split('@')[1] for unit in units if unit.startswith('dirsrv@')]
    directories = [f'/etc/dirsrv/slapd-{name}' for name in instances]
    directories += [f'/etc/dirsrv/slapd-{name}.removed' for name in removed]
    units = {**dict.fromkeys(OTHERS, 'active'), **units}

    def unit_of(command: str) -> str:
        return next(word for word in command.split() if word.endswith('.service'))[:-len('.service')]

    def execute(_self: object, command: str) -> tuple[str, int]:
        unit = unit_of(command)
        load = 'loaded' if unit in units else 'not-found'
        return f'LoadState={load}\nActiveState={units.get(unit, "inactive")}\n', 0

    def trinity_status(_self: object, command: str) -> tuple[bool, str]:
        unit = unit_of(command)
        if unit not in units:
            return False, f'Unit {unit}.service could not be found.'
        return True, units[unit]

    monkeypatch.setattr(glob, 'glob', lambda _pattern: directories)
    monkeypatch.setattr(trinity_diagnosis.Diagnosis, 'execute', execute)
    monkeypatch.setattr(trinity_diagnosis.Diagnosis, 'trinity_status', trinity_status)
    monkeypatch.setattr(trinity_diagnosis.Diagnosis, 'platform_info', lambda _self: {'id': 'rocky'})
    with pytest.raises(SystemExit) as exc:
        trinity_diagnosis._main()
    names = [line.split(':')[0].strip() for line in capsys.readouterr().out.splitlines()
             if line.startswith('\t')]
    return names, exc.value.code


@pytest.mark.parametrize('units, dhcp, ldap', [
    ({'dhcpd': 'active', 'slapd': 'active'}, 'dhcpd', 'slapd'),
    ({'kea-dhcp4': 'active', 'dirsrv@local': 'active'}, 'kea-dhcp4', 'dirsrv@local'),
    ({'dhcpd': 'active', 'dirsrv@local': 'active'}, 'dhcpd', 'dirsrv@local'),
    # the passive controller of an HA pair: installed, started by the cluster elsewhere
    ({'kea-dhcp4': 'inactive', 'dirsrv@local': 'inactive'}, 'kea-dhcp4', 'dirsrv@local'),
    ({'dhcpd': 'inactive', 'kea-dhcp4': 'active', 'slapd': 'inactive', 'dirsrv@local': 'active'},
     'kea-dhcp4', 'dirsrv@local'),
    ({'dhcpd': 'inactive', 'kea-dhcp4': 'inactive', 'slapd': 'inactive', 'dirsrv@local': 'inactive'},
     'dhcpd', 'slapd'),
    ({'dhcpd': 'active', 'dirsrv@cluster': 'active'}, 'dhcpd', 'dirsrv@cluster'),
    ({'dhcpd': 'active', 'dirsrv@old': 'inactive', 'dirsrv@new': 'active'}, 'dhcpd', 'dirsrv@new'),
])
def test_reports_the_service_in_use(units: dict[str, str], dhcp: str, ldap: str,
                                    monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]) -> None:
    names, code = run(units, monkeypatch, capsys)
    assert names == ['chronyd', 'named', dhcp, 'mariadb', 'nfs-server', 'nginx', 'luna2-daemon',
                     'aria2c', ldap, 'sssd', 'slurmctld', 'grafana-server', 'prometheus-server',
                     'httpd']
    assert code == 0


@pytest.mark.parametrize('units, missing', [
    ({'slapd': 'active'}, 'dhcpd'),
    ({'dhcpd': 'active'}, 'slapd'),
])
def test_fails_when_neither_service_of_a_pair_exists(units: dict[str, str], missing: str,
                                                     monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    names, code = run(units, monkeypatch, capsys)
    assert missing in names
    assert code == 1


def test_ignores_a_removed_directory_server_instance(monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    names, code = run({'dhcpd': 'active', 'dirsrv@local': 'active'}, monkeypatch, capsys,
                      removed=('aaa',))
    assert 'dirsrv@local' in names
    assert 'dirsrv@aaa.removed' not in names
    assert code == 0
