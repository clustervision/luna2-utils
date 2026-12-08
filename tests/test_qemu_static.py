# This code is part of the TrinityX software suite
# Copyright (C) 2026  ClusterVision Solutions b.v.
# Author: Alex Ninaber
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

"""Tests for utils.qemu_static (foreign-arch qemu-user + binfmt registry)."""

import fnmatch
import os
import shutil
import stat
import struct
import subprocess
import sys
import types
import zipfile
from pathlib import Path

import pytest

from utils.qemu_static import registry
from utils.qemu_static.registry import QemuError


def _elf(e_machine_le: bytes) -> bytes:
    """A minimal 20-byte little-endian 64-bit ELF header with the given e_machine."""
    return b"\x7fELF\x02\x01\x01" + b"\x00" * 11 + e_machine_le


def test_arch_from_elf_x86_64() -> None:
    assert registry._arch_from_elf(_elf(b"\x3e\x00")) == "x86_64"


def test_arch_from_elf_aarch64() -> None:
    assert registry._arch_from_elf(_elf(b"\xb7\x00")) == "aarch64"


def test_arch_from_elf_non_elf() -> None:
    assert registry._arch_from_elf(b"#!/bin/sh\n#padding-bytes") is None


def test_arch_from_elf_too_short() -> None:
    assert registry._arch_from_elf(b"\x7fELF") is None


def test_arch_from_elf_unknown_machine() -> None:
    assert registry._arch_from_elf(_elf(b"\x99\x00")) is None


def test_host_arch_normalises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "uname", lambda: types.SimpleNamespace(machine="arm64"))
    assert registry.host_arch() == "aarch64"


def test_detect_image_arch_reads_systemd(tmp_path: Path) -> None:
    systemd = tmp_path / "usr/lib/systemd/systemd"
    systemd.parent.mkdir(parents=True)
    systemd.write_bytes(_elf(b"\xb7\x00"))
    assert registry.detect_image_arch(tmp_path) == "aarch64"


def test_detect_image_arch_none_when_no_binary(tmp_path: Path) -> None:
    (tmp_path / "usr/bin").mkdir(parents=True)
    assert registry.detect_image_arch(tmp_path) is None


def test_detect_image_arch_ignores_symlink_escaping_rootfs(tmp_path: Path) -> None:
    binary = tmp_path / "usr/lib/systemd/systemd"
    binary.parent.mkdir(parents=True)
    binary.symlink_to("/bin/true")  # absolute symlink to a host path
    assert registry.detect_image_arch(tmp_path) is None


def test_ensure_for_arch_native_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "host_arch", lambda: "x86_64")
    assert registry.ensure_for_arch("x86_64") is None


def test_ensure_for_arch_unsupported_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "host_arch", lambda: "x86_64")
    with pytest.raises(QemuError, match="unsupported"):
        registry.ensure_for_arch("sparc64")


def test_ensure_for_arch_skips_when_already_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(registry, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(registry, "_is_registered", lambda _n: True)
    calls: list[Path] = []
    monkeypatch.setattr(registry, "_register", lambda _a, i: calls.append(i))
    assert registry.ensure_for_arch("aarch64") == "aarch64"
    assert calls == []


def test_ensure_for_arch_missing_qemu_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(registry, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(registry, "_is_registered", lambda _n: False)
    monkeypatch.setattr(registry, "_bundled_qemu", lambda _a: tmp_path / "absent")
    with pytest.raises(QemuError, match="no bundled"):
        registry.ensure_for_arch("aarch64")


def test_ensure_for_arch_registers_bundled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(registry, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(registry, "_is_registered", lambda _n: False)
    qemu = tmp_path / "qemu-aarch64-static"
    qemu.write_bytes(_elf(b"\x3e\x00"))
    monkeypatch.setattr(registry, "_bundled_qemu", lambda _a: qemu)
    registered: list[tuple[str, Path]] = []
    monkeypatch.setattr(
        registry, "_register", lambda a, i: registered.append((a.name, i))
    )
    assert registry.ensure_for_arch("aarch64") == "aarch64"
    assert registered == [("aarch64", qemu)]


def test_ensure_for_image_native(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(registry, "detect_image_arch", lambda _p: None)
    assert registry.ensure_for_image(tmp_path) is None


def test_ensure_for_image_foreign_delegates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(registry, "detect_image_arch", lambda _p: "aarch64")
    monkeypatch.setattr(registry, "ensure_for_arch", lambda a: a)
    assert registry.ensure_for_image(tmp_path) == "aarch64"


_SOURCE = Path(__file__).resolve().parent.parent
_ARCH_DIRS = sorted(
    path for path in (_SOURCE / "qemu-static").iterdir() if path.is_dir()
)
_BUNDLED = [
    p for arch_dir in _ARCH_DIRS for p in sorted(arch_dir.glob("qemu-*-static"))
]


def _elf_arch(binary: bytes) -> str | None:
    return registry._arch_from_elf(binary[: registry._ELF_HEADER_MIN])


def test_supported_arches() -> None:
    # Derived from the shipped interpreters rather than restated, so a new architecture
    # cannot drift. Every wheel architecture carries every target, its own included.
    assert _ARCH_DIRS, "no qemu-static/<arch>/ directories found"
    for arch_dir in _ARCH_DIRS:
        shipped = {
            path.name.removeprefix("qemu-").removesuffix("-static")
            for path in _BUNDLED
            if path.parent == arch_dir
        }
        assert shipped == set(registry.supported_arches()), arch_dir.name


@pytest.mark.parametrize("path", _BUNDLED, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_bundled_qemu_runs_on_its_directory_arch(path: Path) -> None:
    # The directory names the controller the wheel is for; the file must execute there.
    assert _elf_arch(path.read_bytes()) == path.parent.name
    assert os.access(path, os.X_OK)


_PT_DYNAMIC, _PT_INTERP, _PT_NOTE = 2, 3, 4
_DT_NEEDED = 1
_NT_GNU_ABI_TAG = 1
_OLDEST_KERNEL = (4, 18, 0)  # the oldest supported controller release runs this kernel


def _static_problems(path: Path) -> list[str]:
    """Why ``path`` would not run on every supported release; empty when it would."""
    data = path.read_bytes()
    order = "<" if data[registry._EI_DATA] == registry._ELFDATA2LSB else ">"
    (phoff,) = struct.unpack_from(order + "Q", data, 0x20)
    phentsize, phnum = struct.unpack_from(order + "HH", data, 0x36)
    problems: list[str] = []
    for index in range(phnum):
        p_type, _flags, offset, _vaddr, _paddr, filesz, _memsz, align = (
            struct.unpack_from(order + "IIQQQQQQ", data, phoff + index * phentsize)
        )
        segment = data[offset : offset + filesz]
        if p_type == _PT_INTERP:
            problems.append("has a program interpreter (PT_INTERP)")
        elif p_type == _PT_DYNAMIC:
            for tag, _value in struct.iter_unpack(order + "qQ", segment):
                if tag == _DT_NEEDED:
                    problems.append("needs a shared library (DT_NEEDED)")
        elif p_type == _PT_NOTE:
            pad = max(align, 4) - 1
            cursor = 0
            while cursor + 12 <= len(segment):
                namesz, descsz, n_type = struct.unpack_from(
                    order + "III", segment, cursor
                )
                name_at = cursor + 12
                desc_at = name_at + ((namesz + pad) & ~pad)
                cursor = desc_at + ((descsz + pad) & ~pad)
                if (
                    n_type == _NT_GNU_ABI_TAG
                    and segment[name_at : name_at + namesz] == b"GNU\0"
                ):
                    kernel = struct.unpack_from(order + "III", segment, desc_at + 4)
                    if kernel > _OLDEST_KERNEL:
                        problems.append(f"needs kernel {'.'.join(map(str, kernel))}")
    return problems


@pytest.mark.parametrize("path", _BUNDLED, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_bundled_qemu_is_static_and_runs_on_oldest_kernel(path: Path) -> None:
    # The same binary serves every supported release, so it may not depend on the
    # host's loader or libraries, nor ask for a newer kernel than the oldest one.
    assert _static_problems(path) == []


def _build_wheel(source: Path, arch: str) -> zipfile.ZipFile:
    subprocess.run(
        [
            sys.executable,
            "setup.py",
            "-q",
            "bdist_wheel",
            "--plat-name",
            f"linux_{arch}",
        ],
        cwd=source,
        env={**os.environ, "SOURCE_DATE_EPOCH": "1700000000"},
        check=True,
        capture_output=True,
    )
    (wheel,) = (source / "dist").glob(f"*-py3-none-linux_{arch}.whl")
    return zipfile.ZipFile(wheel)


def test_each_wheel_carries_only_its_own_interpreters(tmp_path: Path) -> None:
    # Both wheels come out of one tree, one after the other, as the pipeline builds them:
    # the second must not inherit the first one's interpreters from build/.
    source = tmp_path / "source"
    shutil.copytree(
        _SOURCE,
        source,
        ignore=shutil.ignore_patterns(".*", "build", "dist", "*.egg-info", "tests"),
    )
    versions = set()
    for arch in (path.name for path in _ARCH_DIRS):
        with _build_wheel(source, arch) as wheel:
            members = [
                info
                for info in wheel.infolist()
                if fnmatch.fnmatch(info.filename, "utils/qemu_static/qemu-*-static")
            ]
            assert len(members) == len(registry.supported_arches()), arch
            for info in members:
                assert _elf_arch(wheel.read(info)) == arch, (arch, info.filename)
                assert stat.S_IMODE(info.external_attr >> 16) == 0o755, info.filename
            versions.add(Path(wheel.filename or "").name.split("-")[1])
    assert len(versions) == 1
