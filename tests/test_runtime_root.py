"""The runtime overlay retains vendor inventory and excludes build tools."""

from pathlib import Path

import pytest
from tools import build_runtime_root

PACKAGES = (
    "libbz2-1",
    "libffi",
    "gdbm",
    "xz",
    "sqlite-libs",
    "libzstd1",
    "tini",
    "libstdc++",
    "zlib",
    "python-3.14-base",
    "openssl-4.0-libssl",
    "openssl-4.0-libcrypto",
    "ca-certificates-bundle",
)


def test_runtime_pip_wheel_includes_vendor_msgpack_security_fix():
    lock = Path(build_runtime_root.__file__).with_name("runtime-packages.txt")
    packages = dict(line.split("=", 1) for line in lock.read_text().splitlines())
    version, revision = packages["py3-pip-wheel"].rsplit("-r", 1)
    # Wolfi's py3-pip secfixes lists CVE-2026-114613 fixed in 26.2.2-r1.
    assert (tuple(map(int, version.split("."))), int(revision)) >= ((26, 2, 2), 1)


def test_runtime_packages_include_october_python_and_pip_security_fixes():
    lock = Path(build_runtime_root.__file__).with_name("runtime-packages.txt")
    packages = dict(line.split("=", 1) for line in lock.read_text().splitlines())
    version, revision = packages["py3-pip-wheel"].rsplit("-r", 1)
    # CVE-2026-111943 is fixed in Wolfi's 26.2.2-r2 rebuild.
    assert (tuple(map(int, version.split("."))), int(revision)) >= ((26, 2, 2), 2)
    # CVE-2026-114583 and CVE-2026-115557 are fixed in 3.14.10_git20261028-r0.
    python_version = packages["python-3.14-base"].split("_git", 1)[0]
    assert tuple(map(int, python_version.split("."))) >= (3, 14, 10)


def test_runtime_python_includes_november_vendor_security_fixes():
    lock = Path(build_runtime_root.__file__).with_name("runtime-packages.txt")
    packages = dict(line.split("=", 1) for line in lock.read_text().splitlines())
    version, revision = packages["python-3.14-base"].rsplit("-r", 1)
    release, snapshot = version.split("_git", 1)
    assert (tuple(map(int, release.split("."))), int(snapshot), int(revision)) >= ((3, 14, 10), 20261111, 0)


def test_overlay_preserves_vendor_inventory_and_python(tmp_path, monkeypatch):
    root = tmp_path / "root"
    inventory = root / "lib/apk/db/installed"
    inventory.parent.mkdir(parents=True)
    content = "\n\n".join(f"P:{name}\nV:1.0-r0" for name in PACKAGES) + "\n"
    inventory.write_text(content)
    native = root / "usr/lib/libsqlite3.so.0"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"vendor-library")
    (root / "usr/local").mkdir()
    source = root / "usr"
    extensions = source / "lib/python3.14/lib-dynload"
    extensions.mkdir(parents=True)
    for name in (
        "_ssl.cpython-314-aarch64-linux-gnu.so",
        "readline.cpython-314-aarch64-linux-gnu.so",
        "_uuid.cpython-314-aarch64-linux-gnu.so",
        "_curses.cpython-314-aarch64-linux-gnu.so",
    ):
        (extensions / name).write_bytes(b"python-extension")
    (source / "lib/python3.14/ensurepip").mkdir()
    ownership = {}
    monkeypatch.setattr(build_runtime_root.os, "chown", lambda p, u, g: ownership.update({p: (u, g)}))
    build_runtime_root.assemble_runtime(root)
    assert (root / "usr/local/bin/python").readlink().as_posix() == "/usr/bin/python3.14"
    assert inventory.read_text() == content
    assert native.read_bytes() == b"vendor-library"
    copied = root / "usr/lib/python3.14"
    assert (copied / "lib-dynload/_ssl.cpython-314-aarch64-linux-gnu.so").read_bytes() == b"python-extension"
    for name in (
        "readline.cpython-314-aarch64-linux-gnu.so",
        "_uuid.cpython-314-aarch64-linux-gnu.so",
        "_curses.cpython-314-aarch64-linux-gnu.so",
    ):
        assert not (copied / "lib-dynload" / name).exists()
    assert not (copied / "ensurepip").exists()
    assert ownership[root / "home/grc-lake"] == (1100, 1100)
    assert ownership[root / "lake"] == (1100, 1100)
    assert "grc-lake:x:1100:1100:" in (root / "etc/passwd").read_text()


def test_overlay_rejects_missing_vendor_inventory(tmp_path):
    with pytest.raises(RuntimeError, match="package inventory"):
        build_runtime_root.assemble_runtime(tmp_path)


def test_overlay_rejects_incomplete_vendor_inventory(tmp_path):
    inventory = tmp_path / "lib/apk/db/installed"
    inventory.parent.mkdir(parents=True)
    inventory.write_text("P:libbz2-1\nV:1.0-r0\n")
    with pytest.raises(RuntimeError, match="missing runtime packages"):
        build_runtime_root.assemble_runtime(tmp_path)


@pytest.mark.parametrize("records", ["P:zlib\nV:0.9-r0\n", "P:zlib\nV:1.0-r0\n\nP:extra\nV:1.0-r0\n"])
def test_vendor_resolution_cannot_drift_from_lock(tmp_path, records):
    inventory = tmp_path / "lib/apk/db/installed"
    inventory.parent.mkdir(parents=True)
    inventory.write_text(records)
    lock = tmp_path / "runtime-packages.txt"
    lock.write_text("zlib=1.0-r0\n")
    with pytest.raises(RuntimeError, match="package lock"):
        build_runtime_root.validate_package_lock(tmp_path, lock)


def test_vendor_resolution_matches_lock(tmp_path):
    inventory = tmp_path / "lib/apk/db/installed"
    inventory.parent.mkdir(parents=True)
    inventory.write_text("P:zlib\nV:1.0-r0\n")
    lock = tmp_path / "runtime-packages.txt"
    lock.write_text("zlib=1.0-r0\n")
    build_runtime_root.validate_package_lock(tmp_path, lock)


def test_runtime_expat_includes_vendor_security_fixes():
    lock = Path(build_runtime_root.__file__).with_name("runtime-packages.txt")
    packages = dict(line.split("=", 1) for line in lock.read_text().splitlines())
    version, revision = packages["libexpat1"].rsplit("-r", 1)
    assert (tuple(map(int, version.split("."))), int(revision)) >= ((2, 11, 0), 0)


@pytest.mark.parametrize("name", ["glibc-2.44", "glibc-2.44-locale-posix", "ld-linux-2.44"])
def test_runtime_glibc_includes_vendor_security_fix(name):
    lock = Path(build_runtime_root.__file__).with_name("runtime-packages.txt")
    packages = dict(line.split("=", 1) for line in lock.read_text().splitlines())
    version, revision = packages[name].rsplit("-r", 1)
    assert (tuple(map(int, version.split("."))), int(revision)) >= ((2, 44), 30)


@pytest.mark.parametrize("name", ["openssl-4.0-libcrypto", "openssl-4.0-libssl"])
def test_runtime_openssl_includes_december_vendor_security_fixes(name):
    lock = Path(build_runtime_root.__file__).with_name("runtime-packages.txt")
    packages = dict(line.split("=", 1) for line in lock.read_text().splitlines())
    version, revision = packages[name].rsplit("-r", 1)
    assert (tuple(map(int, version.split("."))), int(revision)) >= ((4, 0, 4), 0)


def test_builder_libcrypt_matches_pinned_runtime_glibc():
    root = Path(build_runtime_root.__file__).resolve().parents[1]
    packages = dict(line.split("=", 1) for line in (root / "tools/runtime-packages.txt").read_text().splitlines())
    builder = (root / "Dockerfile").read_text().split("FROM runtime-system AS python-base", 1)[1].split("FROM ", 1)[0]
    assert f"libcrypt1-2.44={packages['glibc-2.44']}" in builder
