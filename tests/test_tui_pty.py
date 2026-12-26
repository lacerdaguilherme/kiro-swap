"""The dashboard in a real pseudo-terminal: it opens, draws the accounts, reacts to keys and quits on q."""

from __future__ import annotations

import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time

import pytest
from helpers_cli import cli_world

curses = pytest.importorskip("curses")


def _has_terminfo(name: str = "xterm") -> bool:
    """A minimal distribution (an Alpine container, say) may ship no terminfo: the dashboard then says so and exits 1."""
    try:
        curses.setupterm(name, os.open(os.devnull, os.O_WRONLY))
    except curses.error:
        return False
    return True


pytestmark = pytest.mark.skipif(not _has_terminfo(), reason="no terminfo entry for xterm on this system")

DEADLINE = 15.0


class Terminal:
    """kswap with a fake kiro-cli on the slave side of a pty; `read_until` collects what it drew."""

    def __init__(self, argv, env, size=(100, 30)):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
        code = "import sys; from kiro_swap.cli import main; sys.exit(main(sys.argv[1:]))"
        self.proc = subprocess.Popen([sys.executable, "-c", code, *argv], stdin=slave, stdout=slave, stderr=slave, env=env,
                                     start_new_session=True, close_fds=True)
        os.close(slave)
        self.seen = b""

    def read_until(self, text: str, timeout: float = DEADLINE) -> str:
        end = time.monotonic() + timeout
        while text.encode() not in self.seen and time.monotonic() < end:
            if select.select([self.master], [], [], 0.2)[0]:
                try:
                    self.seen += os.read(self.master, 65536)
                except OSError:
                    break
        return self.seen.decode(errors="replace")

    def read_idle(self, quiet: float = 0.4, timeout: float = DEADLINE) -> str:
        """Keep reading until nothing arrives for `quiet` seconds: curses writes one frame in several pieces."""
        end = time.monotonic() + timeout
        while time.monotonic() < end and select.select([self.master], [], [], quiet)[0]:
            try:
                self.seen += os.read(self.master, 65536)
            except OSError:
                break
        return self.seen.decode(errors="replace")

    def send(self, keys: bytes) -> None:
        os.write(self.master, keys)

    def finish(self, timeout: float = DEADLINE) -> int:
        end = time.monotonic() + timeout
        while self.proc.poll() is None and time.monotonic() < end:
            with_data = select.select([self.master], [], [], 0.1)[0]
            if with_data:
                try:
                    self.seen += os.read(self.master, 65536)
                except OSError:
                    pass
        return self.proc.wait(timeout=1)

    def close(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        os.close(self.master)


@pytest.fixture
def env(tmp_path, monkeypatch):
    cli_world(tmp_path, monkeypatch)
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    return {**os.environ, "TERM": "xterm", "PYTHONPATH": src, "HOME": str(tmp_path), "KSWAP_ALLOW_ROOT": "1"}


@pytest.fixture
def terminal(env):
    made = []

    def start(*argv, term="xterm", size=(100, 30)):
        t = Terminal(argv, {**env, "TERM": term}, size)
        made.append(t)
        return t

    yield start
    for t in made:
        t.close()


def test_the_tui_opens_shows_the_accounts_and_quits_on_q(terminal):
    term = terminal("tui")

    term.read_until("2310 / 10000")
    drawn = term.read_idle()  # the first row arrives before the rest of the frame (the other rows, the footer)
    term.send(b"q")

    assert "a@example.com" in drawn and "b@example.com" in drawn and "2310 / 10000" in drawn and "Enter switch" in drawn
    assert term.finish() == 0


def active_number() -> int | None:
    from kiro_swap import paths
    from kiro_swap.store import Store

    return Store(paths.data_root()).load().active


def test_enter_switches_the_account_under_the_cursor(terminal):
    term = terminal("tui")
    term.read_until("c@example.com")

    term.send(b"j")
    term.send(b"\n")
    end = time.monotonic() + DEADLINE
    while active_number() != 2 and time.monotonic() < end:
        term.read_until("never appears", timeout=0.2)  # keep reading what it draws while we wait
    term.send(b"q")

    assert term.finish() == 0 and active_number() == 2


def test_the_watch_is_read_only_and_quits_on_q(terminal):
    term = terminal("watch", "--interval", "1")

    drawn = term.read_until("read-only")
    term.send(b"\n")  # Enter does nothing in a watch
    term.send(b"q")

    assert "kswap watch" in drawn and "r refresh  q quit" in term.read_until("q quit")
    assert term.finish() == 0 and active_number() == 1


def test_a_terminal_that_is_too_small_is_refused_without_a_traceback(terminal):
    term = terminal("tui", size=(30, 5))

    assert term.finish() == 1
    out = term.seen.decode(errors="replace")
    assert "too small (30x5)" in out and "Traceback" not in out


def test_a_term_terminfo_does_not_know_is_refused_without_a_traceback(terminal):
    term = terminal("tui", term="kswap-no-such-terminal")

    assert term.finish() == 1
    out = term.seen.decode(errors="replace")
    assert "kswap: error:" in out and "Traceback" not in out


def test_sigterm_puts_the_terminal_back_and_exits_130(terminal):
    term = terminal("tui")
    term.read_until("q quit")

    term.proc.send_signal(signal.SIGTERM)

    assert term.finish() == 130
    assert "Interrupted" in term.seen.decode(errors="replace")
