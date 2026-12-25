"""Measurement files from an SFTP directory, against a local test SFTP server (asyncssh, synthetic files)."""
import gzip
import os
import time

import asyncssh
import pytest

from conftest import FIX, make_settings
from test_runtime_mock_producer import samples

READS: list[str] = []
WRITES: list[str] = []


class ReadRecorder(asyncssh.SFTPServer):
    def __init__(self, chan, root):
        super().__init__(chan, chroot=root)

    def open(self, path, pflags, attrs):                       # noqa: A003 - asyncssh API
        (WRITES if pflags & (asyncssh.FXF_WRITE | asyncssh.FXF_CREAT | asyncssh.FXF_TRUNC) else READS).append(path)
        return super().open(path, pflags, attrs)

    def remove(self, path):
        WRITES.append(path)
        return super().remove(path)

    def rename(self, old, new):
        WRITES.append(old)
        return super().rename(old, new)


@pytest.fixture
async def sftp_server(tmp_path):
    root = tmp_path / "srv"
    (root / "pm").mkdir(parents=True)
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    pw = "pw-value"

    class Server(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True

        def password_auth_supported(self):
            return True

        def validate_password(self, username, password):
            return username == "pm" and password == pw

    srv = await asyncssh.listen("127.0.0.1", 0, server_host_keys=[host_key], server_factory=Server,
                                sftp_factory=lambda chan: ReadRecorder(chan, str(root)), allow_scp=False)
    port = srv.sockets[0].getsockname()[1]
    (tmp_path / "pw").write_text(pw)
    READS.clear()
    WRITES.clear()
    yield {"root": root / "pm", "port": port, "fp": host_key.get_fingerprint("sha256"), "pw": tmp_path / "pw"}
    srv.close()
    await srv.wait_closed()


def _cfg(srv, **over):
    c = {"enabled": True, "host": "127.0.0.1", "port": srv["port"], "username": "pm",
         "password_file": str(srv["pw"]), "host_key_sha256": srv["fp"], "directory": "/pm"}
    c.update(over)
    return c


def test_sftp_settings_need_fingerprint_and_credentials():
    with pytest.raises(ValueError):
        make_settings(pm_files={"sftp": {"enabled": True, "host": "h", "username": "u", "password_file": "/x"}})
    with pytest.raises(ValueError):
        make_settings(pm_files={"sftp": {"enabled": True, "host": "h", "username": "u",
                                         "host_key_sha256": "SHA256:" + "A" * 43}})


async def test_reads_new_files_once_and_never_writes(sftp_server, runtime_factory):
    xml = (FIX / "pm_measTypes_list.xml").read_bytes()
    (sftp_server["root"] / "A20261217.1000-1015_du1.xml").write_bytes(xml)
    (sftp_server["root"] / "A20261217.1015-1030_du1.xml.gz").write_bytes(gzip.compress(xml))
    (sftp_server["root"] / "broken.xml").write_bytes(b"<not-a-measCollecFile/>")
    (sftp_server["root"] / "notes.txt").write_bytes(b"ignored by pattern")
    old = sftp_server["root"] / "A20200101.0000-0015_old.xml"
    old.write_bytes(xml)
    os.utime(old, (time.time() - 30 * 86400,) * 2)               # outside the look-back window
    rt = runtime_factory(pm_files={"sftp": _cfg(sftp_server)})
    await rt.rediscover()
    assert rt.capabilities["sftp-pm-files"].status == "pending"
    assert await rt.sync_sftp_files() == 2
    assert rt.capabilities["sftp-pm-files"].status == "supported"
    parsed = {l["result"]: v for l, v in samples(rt, "smo_pm_files_total")}
    assert parsed["parsed"] == 2 and parsed["invalid"] == 1
    assert await rt.sync_sftp_files() == 0                         # read once
    sup = {l["interface"]: v for l, v in samples(rt, "smo_interface_supported")}
    assert sup["sftp-pm-files"] == 1                               # dashboard 20 "Offered" follows the read
    await rt.rediscover()                                          # the hourly rediscovery keeps it
    assert rt.capabilities["sftp-pm-files"].status == "supported"
    assert {l["interface"]: v for l, v in samples(rt, "smo_interface_supported")}["sftp-pm-files"] == 1
    assert WRITES == [] and not any(p.endswith(b"notes.txt") or p.endswith(b"old.xml") for p in READS)
    await rt.client.aclose()


async def test_other_host_key_is_refused(sftp_server, runtime_factory):
    (sftp_server["root"] / "A1.xml").write_bytes((FIX / "pm_measTypes_list.xml").read_bytes())
    rt = runtime_factory(pm_files={"sftp": _cfg(sftp_server, host_key_sha256="SHA256:" + "B" * 43)})
    await rt.rediscover()
    with pytest.raises(Exception) as e:
        await rt.sync_sftp_files()
    rt._fail("sftp-pm-files", e.value)
    assert rt.failures["sftp-pm-files"][0] == "host_key_mismatch"
    assert READS == []
    await rt.client.aclose()


async def test_wrong_password_is_unauthorized(sftp_server, runtime_factory, tmp_path):
    bad = tmp_path / "bad"
    bad.write_text("nope")
    rt = runtime_factory(pm_files={"sftp": _cfg(sftp_server, password_file=str(bad))})
    await rt.rediscover()
    with pytest.raises(Exception) as e:
        await rt.sync_sftp_files()
    rt._fail("sftp-pm-files", e.value)
    assert rt.failures["sftp-pm-files"][0] == "unauthorized"
    await rt.client.aclose()


async def test_files_read_before_a_restart_are_not_read_again(sftp_server, runtime_factory, tmp_path):
    """A restart (a configuration change restarts the service) must not read the look-back window again."""
    xml = (FIX / "pm_measTypes_list.xml").read_bytes()
    (sftp_server["root"] / "A20261217.1000-1015_du1.xml").write_bytes(xml)
    state = tmp_path / "state"
    rt = runtime_factory(pm_files={"sftp": _cfg(sftp_server)}, state_dir=str(state))
    assert await rt.sync_sftp_files() == 1
    rt.writer.flush()                                              # state files are written in the background
    await rt.client.aclose()
    (sftp_server["root"] / "A20261217.1015-1030_du1.xml").write_bytes(xml)
    rt2 = runtime_factory(pm_files={"sftp": _cfg(sftp_server)}, state_dir=str(state))   # the restarted process
    assert await rt2.sync_sftp_files() == 1                        # only the new file
    rt2.writer.flush()
    (state / "processed-files-lab.json").write_text("not json")    # damaged: reads again, does not fail
    rt3 = runtime_factory(pm_files={"sftp": _cfg(sftp_server)}, state_dir=str(state))
    assert await rt3.sync_sftp_files() == 2
    await rt2.client.aclose()
    await rt3.client.aclose()
