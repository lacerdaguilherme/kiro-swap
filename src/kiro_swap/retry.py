"""`kswap exec -- ARGS`: run kiro-cli on the live login and, when it fails for lack of credit, run it again
as another account (UC-16).

kiro-cli on an exhausted account exits with code 1 and says `UsageLimitReachedError` on stderr. Then:
the account that was live is marked exhausted (in memory, for this command: the refusal is the proof), the
login is switched with the `best` strategy (`switch_to`: it skips an account a `kswap run` holds, writes the
live login back to its slot, and keeps the backup and unclaimed rules), and the same ARGS run again, as they
came: `--resume` is never added. Each account is tried at most once, so the loop ends; when no account is left
the last exit code and stderr are the result.

stdout is the user's own and so is stdin when it is a terminal. A regular file as stdin is handed to the child as
it is, and put back at the offset it had before every run, so the run as the next account reads the same input as
the first. A pipe cannot be rewound: it is read once, kept (up to MAX_STDIN_BYTES) and given to every run, which means
`exec` consumes a piped stdin (all of it, or the first MAX_STDIN_BYTES) whether or not kiro-cli reads it.
stderr is passed through as it arrives and only its tail is kept to look for the marker. That makes this command
for non-interactive use (`chat --no-interactive ...`): an interactive session should use `kswap run` or a plain
kiro-cli.

The `auto` cooldown does not hold a retry back (kiro-cli itself refused the account, the same case in which
`auto` does not wait), but the switch is recorded, so a later `auto` honors its cooldown from here.
"""

from __future__ import annotations

import os
import select
import stat
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from . import autoswitch, kirocli, listing, runs, switcher
from .exceptions import ConfigError, KiroCliError, KswapError
from .kirocli import strip_ansi
from .models import SEMANTICS_USED, USAGE_OK, Account, Usage
from .store import Store
from .textsafe import printable
from .usage import UsageCache
from .i18n import _

LIMIT_MARK = "UsageLimitReachedError"
TAIL_BYTES = 64 * 1024
STRATEGIES = ("best", "next-available")
DEFAULT_STRATEGY = "best"

MAX_STDIN_BYTES = 64 * 1024 * 1024  # what a piped stdin may hold to be given again to the next run

ChildRunner = Callable[[Sequence[str], Mapping[str, str], "StdinSource | None"], "tuple[int, str]"]
Notify = Callable[[str], None]


def hit_limit(code: int, stderr_tail: str) -> bool:
    """kiro-cli refused for lack of credit: exit 1 with the error's name on stderr."""
    return code == 1 and LIMIT_MARK in strip_ansi(stderr_tail)


class StdinTee:
    """A piped stdin read once and given again to every run: a thread reads the descriptor into a buffer, and each
    run gets the buffer from its start through a pipe, then whatever arrives later, until the end of the input.

    Past `limit` bytes it stops reading: the runs then see the end of the input there (`overflowed` says so)."""

    def __init__(self, fd: int, limit: int | None = None) -> None:
        self._fd, self._limit = fd, MAX_STDIN_BYTES if limit is None else limit
        self._data = bytearray()
        self._done = False
        self.overflowed = False
        self._cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        while True:
            try:
                chunk = os.read(self._fd, 65536)
            except OSError:
                chunk = b""
            with self._cond:
                room = self._limit - len(self._data)
                self._data += chunk[:max(room, 0)]
                self.overflowed = self.overflowed or len(chunk) > room
                self._done = self._done or not chunk or self.overflowed
                self._cond.notify_all()
                if self._done:
                    return

    def wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def feed(self, sink, stop: threading.Event) -> None:
        """Write the whole input to `sink` as it comes, then close it; ends early when the run is over (`stop`).
        The pipe is written without blocking, so a descendant that holds its read end open cannot hold this thread."""
        sent = 0
        try:
            os.set_blocking(sink.fileno(), False)
            while True:
                with self._cond:
                    self._cond.wait_for(lambda: stop.is_set() or self._done or len(self._data) > sent)
                    chunk = bytes(self._data[sent:sent + 65536])
                    finished = self._done and not chunk
                if stop.is_set() or finished:
                    return
                sent += self._write_all(sink.fileno(), chunk, stop)
        except (OSError, ValueError):  # the child closed its stdin or exited
            return
        finally:
            try:
                sink.close()
            except OSError:
                pass

    @staticmethod
    def _write_all(fd: int, chunk: bytes, stop: threading.Event) -> int:
        """Write `chunk` to the non-blocking `fd`, waiting for room in short steps; stops early when `stop` is set."""
        view, poller = memoryview(chunk), select.poll()
        poller.register(fd, select.POLLOUT)
        while view and not stop.is_set():
            try:
                view = view[os.write(fd, view):]
            except BlockingIOError:
                poller.poll(100)
        return len(chunk) - len(view)


class FileStdin:
    """A regular file as stdin: the child gets the descriptor itself (nothing is read ahead, nothing is cut), and every
    run starts at the offset the file had when this was made, so a retry reads what the first run read."""

    overflowed = False

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self._start = os.lseek(fd, 0, os.SEEK_CUR)

    def rewind(self) -> None:
        os.lseek(self.fd, self._start, os.SEEK_SET)


StdinSource = StdinTee | FileStdin


def tee_for(fd: int) -> StdinSource | None:
    """What gives `fd` to every run: nothing for a terminal (or a descriptor that is not open), which the child keeps
    using directly; the file itself for a regular file; a tee for a pipe or anything else that cannot be rewound."""
    try:
        if os.isatty(fd):
            return None
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return FileStdin(fd)
        return StdinTee(fd)
    except OSError:
        return None


def run_child(argv: Sequence[str], env: Mapping[str, str], stdin: StdinSource | None = None) -> tuple[int, str]:
    """Run `argv`; stdout goes to ours, stderr as it arrives, stdin from `stdin` (None: ours). Returns (exit code, the tail of stderr)."""
    if isinstance(stdin, FileStdin):
        stdin.rewind()
    try:
        child = subprocess.Popen(list(argv), env=dict(env), stderr=subprocess.PIPE,
                                 stdin=stdin.fd if isinstance(stdin, FileStdin) else None if stdin is None else subprocess.PIPE)
    except OSError as exc:
        raise KiroCliError(_("cannot run kiro-cli: {strerror}", strerror=exc.strerror or exc)) from None
    tail = bytearray()
    pump = threading.Thread(target=_pump, args=(child, tail), daemon=True)
    pump.start()
    stop = threading.Event()
    feeder = threading.Thread(target=stdin.feed, args=(child.stdin, stop), daemon=True) if isinstance(stdin, StdinTee) else None
    if feeder is not None:
        feeder.start()
    with runs.forward_signals(child):
        while True:
            try:
                code = runs.exit_code(child.wait())
                break
            except KeyboardInterrupt:  # Ctrl-C reached the child as well: wait for it
                continue
    stop.set()
    if isinstance(stdin, StdinTee) and feeder is not None:
        stdin.wake()
        feeder.join(timeout=2.0)  # the feeder never blocks for long; a daemon thread must still never hold the command
    pump.join()
    return code, tail.decode(errors="replace")


def _pump(child: subprocess.Popen, tail: bytearray) -> None:
    """Pass the child's stderr on and keep its tail. When our stderr is gone, go on reading so the child never blocks."""
    out = getattr(sys.stderr, "buffer", None)
    for chunk in iter(lambda: child.stderr.read1(4096), b""):
        if out is not None:
            try:
                out.write(chunk)
                out.flush()
            except (OSError, ValueError):  # a closed pipe or file: nobody is listening any more
                out = None
        tail += chunk
        del tail[:-TAIL_BYTES]


@dataclass(frozen=True)
class ExecContext:
    store: Store
    cli: Path
    base_env: Mapping[str, str]
    cache: UsageCache
    ttl: float
    backups: Mapping[str, object] = field(default_factory=dict)  # settings.backup_options()
    strategy: str = DEFAULT_STRATEGY
    child: ChildRunner = run_child
    stdin_fd: int = 0
    notify: Notify = lambda message: print(f"kswap: {message}", file=sys.stderr)


def _label(account: Account) -> str:
    return printable(_("account {number} ({email})", number=account.number, email=account.email))


def _exhausted_reading(now: datetime) -> Usage:
    """What kiro-cli's refusal proves: nothing is left. Only ever held in memory."""
    return Usage(status=USAGE_OK, used=1.0, limit=1.0, percent=100.0, semantics=SEMANTICS_USED,
                 fetched_at=now.isoformat(timespec="seconds"))


def _live_owner(ctx: ExecContext) -> Account | None:
    roster = ctx.store.load()
    return listing.read_live(ctx.store, roster).owner if roster.accounts else None


def _usages_after_refusal(ctx: ExecContext, failed: dict[int, Account], now: datetime) -> dict[int, Usage]:
    """The readings `best` goes by: the cached ones (the live account's refreshed, when kiro-cli answers), with
    every account that refused in this command marked exhausted."""
    usages = listing.collect_usage(ctx.store, ctx.store.load(), ctx.cli, kirocli.clean_env(ctx.base_env), ctx.cache,
                                   ttl_seconds=ctx.ttl, refresh=True, now=now)  # a reading kiro-cli cannot give stays `unavailable`
    return {**usages, **{number: _exhausted_reading(now) for number in failed}}


def _switch_away(ctx: ExecContext, failed: dict[int, Account]) -> switcher.SwitchResult:
    now = datetime.now(timezone.utc)
    usages = _usages_after_refusal(ctx, failed, now)
    return switcher.switch_to(ctx.store, strategy=ctx.strategy, ttl=ctx.ttl, usages=usages, **ctx.backups,
                              cli=ctx.cli, env=kirocli.clean_env(ctx.base_env), now=now)


def exec_with_retry(ctx: ExecContext, args: Sequence[str]) -> int:
    """Run `kiro-cli ARGS`; on a credit refusal switch account and run it again, once per account that is left.
    Returns the exit code of the last run. KswapError (no accounts, a switch that failed before it changed anything)
    is raised only before the first run; later ones are reported and the last exit code is returned."""
    if not ctx.store.load().accounts:
        raise ConfigError(_("No accounts are managed yet; run `kswap add` first"))
    env = runs.child_env(ctx.base_env)
    failed: dict[int, Account] = {}
    tee = tee_for(ctx.stdin_fd)
    warned = False
    while True:
        code, tail = ctx.child([str(ctx.cli), *args], env, tee)
        if tee is not None and tee.overflowed and not warned:
            warned = True
            ctx.notify(_("the standard input is larger than {limit} bytes; the command got only the first {limit} bytes", limit=MAX_STDIN_BYTES))
        if not hit_limit(code, tail):
            return code
        owner = _live_owner(ctx)
        if owner is None:
            ctx.notify(_("the usage limit was reached, but the live login is not a managed account; not switching"))
            return code
        failed[owner.number] = owner
        ctx.notify(_("{label} reached its usage limit", label=_label(owner)))
        try:
            result = _switch_away(ctx, failed)
        except KswapError as exc:
            ctx.notify(_("could not switch to another account: {exc}", exc=printable(str(exc))))
            return code
        for message in result.warnings:
            ctx.notify(_("warning: {message}", message=printable(message)))
        if not result.switched or result.to is None or result.to.number in failed:
            ctx.notify(_("no other account to try ({message})", message=printable(result.message)))
            return code
        autoswitch.record_switch(None, datetime.now(timezone.utc), owner, result.to)
        ctx.notify(_("switched to {label}; running the command again", label=_label(result.to)))

