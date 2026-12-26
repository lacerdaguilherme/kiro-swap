"""The `kswap` command line: parser, dispatch, cross-flag validations, exit codes (ST-006).

The contract is the cswap's (cswap-spec.md section 1): a subcommand is the first argument,
legacy flag spellings (`--switch-to`, `--list`, ...) are translated to it, and a table of rules
rejects a modifier that does not belong to the command. Exit codes: 0 success and no-ops,
1 a kswap error, 2 invalid usage, 130 Ctrl-C. Data goes to stdout, warnings and prompts to
stderr. No message here carries a token, a client secret or a slot's contents.
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path
from typing import Callable, Sequence

from . import __version__, accounts, autoswitch, json_output, pathmap, runs, kirocli, listing, maintenance, paths, printer
from . import completion, encryption, i18n, ide, ideprint, retry, settings, switcher, transfer, tuiapp, tuimodel, tuiscreen
from .cliparse import PROG, ROOT_EXEMPT, UsageError, build_parser, config_verb, ide_verb, parse, validate
from .exceptions import ConfigError, KswapError, TerminalUnavailable, ValidationError
from .locking import FileLock
from .idestore import IdeStore
from .store import UNCLAIMED_CAP, Store
from .textsafe import printable
from .usage import UsageCache
from .i18n import _

ENV_ALLOW_ROOT = "KSWAP_ALLOW_ROOT"
CONTAINER_MARKERS = ("/.dockerenv", "/run/.containerenv")
DEFAULT_PRIORITY = 0  # what `priority --unset` goes back to (Account.priority's default)
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130


# --- shared helpers of the handlers ---------------------------------------------------------------------------


def _out(text: str) -> None:
    print(text)


def _warn(message: str) -> None:
    print(_("warning: {message}", message=printable(message, keep_newlines=True)), file=sys.stderr)


def _store() -> Store:
    return Store(paths.data_root())


def _kiro() -> tuple[Path, dict[str, str]]:
    """The real kiro-cli and a clean environment for it; resolved only by commands that run it."""
    return kirocli.locate_kiro_cli(), kirocli.clean_env(os.environ)


def _ttl() -> float:
    return float(settings.get(None, "usage.cacheSeconds").value)


def _usage_cache() -> UsageCache:
    return UsageCache(paths.cache_dir() / "usage.json")


def _ask_user(prompt: str) -> bool:
    """A [y/N] question on stderr; end of input is a no."""
    print(printable(prompt, keep_newlines=True), end=" ", file=sys.stderr, flush=True)
    return i18n.is_yes(sys.stdin.readline())


def _confirm(yes: bool = False) -> Callable[[str], bool] | None:
    """Always-yes for --yes, a real question on a terminal, else None: the module then says 'use --yes'."""
    if yes:
        return lambda prompt: True
    return _ask_user if sys.stdin.isatty() else None


def _json_or(args: argparse.Namespace, document: Callable[[], dict], text: Callable[[], str]) -> None:
    """The JSON document with --json, else the text; the other one is never built."""
    _out(json_output.dumps(document()) if args.json else text())


def _color() -> bool:
    return printer.use_color(sys.stdout, os.environ)


def _label(account) -> str:
    return printable(_("account {number} ({email})", number=account.number, email=account.email))


# --- handlers -------------------------------------------------------------------------------------------------


def _cmd_list(args: argparse.Namespace) -> int:
    store, (cli, env) = _store(), _kiro()
    result = listing.list_accounts(store, store.load(), cli, env, _usage_cache(), ttl_seconds=_ttl(),
                                   refresh=args.refresh, usable_first=args.usable_first)
    if result.unmanaged:
        _warn(_("the live kiro-cli login is not managed by kswap; run `kswap add` to save it"))
    _json_or(args, lambda: json_output.list_to_json(result), lambda: printer.format_list(result, color=_color()))
    return EXIT_OK


def _cmd_status(args: argparse.Namespace) -> int:
    store, (cli, env) = _store(), _kiro()
    result = listing.status(store, store.load(), cli, env, _usage_cache(), ttl_seconds=_ttl())
    _json_or(args, lambda: json_output.status_to_json(result), lambda: printer.format_status(result, color=_color()))
    return EXIT_OK


def _strategy(args: argparse.Namespace) -> str:
    """The flag, else the `strategy.default` setting; a named account is switched to directly."""
    if args.operands:
        return "rotate"
    return args.strategy or str(settings.get(None, "strategy.default").value)


def _cmd_switch(args: argparse.Namespace) -> int:
    store, (cli, env) = _store(), _kiro()
    strategy = _strategy(args)
    usages, ttl = None, switcher.DEFAULT_TTL_SECONDS
    roster = store.load()
    if strategy != "rotate" and roster.accounts:  # credits are read BEFORE the switch, while the old login is live
        ttl = _ttl()
        usages = listing.collect_usage(store, roster, cli, env, _usage_cache(), ttl_seconds=ttl)
    result = switcher.switch_to(store, target=args.operands[0] if args.operands else None, force=args.force,
                                strategy=strategy, require_idle=args.require_idle, ttl=ttl, usages=usages, cli=cli, env=env,
                                **settings.backup_options())
    for message in result.warnings:
        _warn(message)
    _json_or(args, result.to_dict, lambda: printable(result.message, keep_newlines=True))
    return EXIT_OK


def _auto_options(args: argparse.Namespace) -> autoswitch.Options:
    try:
        return autoswitch.options_from(
            threshold=args.threshold, cooldown=args.cooldown, interval=args.interval, strategy_name=args.strategy,
            dry_run=args.dry_run, default_strategy=str(settings.get(None, "strategy.default").value))
    except ValidationError as exc:
        raise UsageError(str(exc)) from None


def _emit_outcome(args: argparse.Namespace) -> Callable[[autoswitch.Outcome], None]:
    """One line per tick on stdout (a JSON object with --json), flushed so a pipe sees it now."""
    def emit(outcome: autoswitch.Outcome) -> None:
        for message in () if args.json else outcome.warnings:
            _warn(message)
        _out(json_output.dumps_line(outcome.to_dict()) if args.json else printable(f"{outcome.action}: {outcome.message}"))
        sys.stdout.flush()

    return emit


def _cmd_auto(args: argparse.Namespace) -> int:
    opts = _auto_options(args)
    store, (cli, env) = _store(), _kiro()
    ctx = autoswitch.Context(store, cli, env, _usage_cache(), _ttl(), autoswitch.default_threshold(), **settings.backup_options())
    emit = _emit_outcome(args)
    if not args.once:
        return autoswitch.run_loop(ctx, opts, emit)
    outcome = autoswitch.run_tick(ctx, opts)
    emit(outcome)
    return outcome.exit_code


def _dashboard(args: argparse.Namespace, mode: str) -> int:
    """`tui` and `watch`: the same services as `auto` and `switch`, a terminal on top."""
    cli, env = _kiro()
    options = _auto_options(args)
    interval = options.interval if args.interval is not None else tuiapp.DEFAULT_INTERVAL
    services = tuiapp.Services(_store(), cli, env, _usage_cache(), _ttl(), autoswitch.default_threshold(), settings.backup_options(), options)
    return tuiscreen.launch(tuiapp.Dashboard(services), mode=mode, interval=interval, auto=args.with_auto)


def _cmd_tui(args: argparse.Namespace) -> int:
    return _dashboard(args, tuimodel.MODE_TUI)


def _cmd_watch(args: argparse.Namespace) -> int:
    return _dashboard(args, tuimodel.MODE_WATCH)


def _roster_account(store: Store, target: str):
    roster = store.load()
    if not roster.accounts:
        raise ConfigError(_("No accounts are managed yet; run `kswap add` first"))
    return roster, store.resolve(roster, target)


def _cmd_run(args: argparse.Namespace) -> int:
    store = _store()
    if args.operands:
        _roster, account = _roster_account(store, args.operands[0])
    else:
        account = _mapped_account(store, os.getcwd())
    result = runs.run_account(store, account, args.passthrough, cli=kirocli.locate_kiro_cli(), base_env=os.environ)
    for message in result.warnings:
        _warn(message)
    return result.exit_code


def _cmd_exec(args: argparse.Namespace) -> int:
    cli, _env = _kiro()
    ctx = retry.ExecContext(_store(), cli, os.environ, _usage_cache(), _ttl(), backups=settings.backup_options(),
                            strategy=args.strategy or retry.DEFAULT_STRATEGY)
    return retry.exec_with_retry(ctx, args.passthrough)


def _cmd_completion(args: argparse.Namespace) -> int:
    shell = args.operands[0]
    if shell == completion.ACCOUNTS_VERB:  # what the scripts call while you press TAB: quiet, read-only
        sys.stdout.write("".join(f"{word}\n" for word in completion.account_words(_store())))
    else:
        sys.stdout.write(completion.script(shell))
    return EXIT_OK


def _mapped_account(store: Store, directory: str):
    hit = pathmap.resolve(directory, pathmap.load())
    roster = store.load()
    account = pathmap.account_by_id(roster, hit[1]) if hit else None
    if hit is None:
        raise ValidationError(_("no account given and this directory is not mapped; use `kswap run ACCOUNT` or `kswap map "
                                "ACCOUNT`"))
    if account is None:
        raise ValidationError(_("{hit} is mapped to an account that was removed; run `kswap unmap` there", hit=printable(hit[0])))
    return account


def _cmd_map(args: argparse.Namespace) -> int:
    store = _store()
    if not args.operands:
        roster = store.load()
        maps = pathmap.load()
        for directory, account_id in maps.items():
            account = pathmap.account_by_id(roster, account_id)
            who = f"{account.number}  {account.email}" if account else _("(removed account)")
            _out(printable(f"{directory}  ->  {who}"))
        if not maps:
            _out(_("No directories are mapped."))
        return EXIT_OK
    _roster, account = _roster_account(store, args.operands[0])
    directory = pathmap.add(args.operands[1] if len(args.operands) > 1 else os.getcwd(), account)
    _out(printable(_("Mapped {directory} to {label}", directory=directory, label=_label(account))))
    return EXIT_OK


def _cmd_unmap(args: argparse.Namespace) -> int:
    directory = pathmap.remove(args.operands[0] if args.operands else os.getcwd())
    _out(_("This directory was not mapped.") if directory is None else printable(_("Unmapped {directory}", directory=directory)))
    return EXIT_OK


def _cmd_add(args: argparse.Namespace) -> int:
    cli, env = _kiro()
    account = accounts.add_account(_store(), cli, env, slot=args.slot, alias=args.alias, confirm=_confirm(args.yes))
    _out(_("Saved {label}", label=_label(account)))
    return EXIT_OK


def _cmd_login(args: argparse.Namespace) -> int:
    cli, env = _kiro()
    from . import login  # imported here: only this command needs it

    result = login.run_login(
        _store(), args.operands[0] if args.operands else None, cli=cli, env=env,
        identity_provider=args.identity_provider, region=args.region, license=args.license, social=args.social,
        use_device_flow=args.use_device_flow, alias=args.alias,
    )
    for message in result.warnings:
        _warn(message)
    _out(_("Added {label}", label=_label(result.account)) if result.created else _("Updated {label}", label=_label(result.account)))
    return EXIT_OK


def _needs_force_active(prompt: str) -> bool:
    raise ValidationError(_("{prompt}\nThis is the login kiro-cli is using now; --yes does not cover it. Add --force-active "
                            "to remove it anyway", prompt=prompt))


def _cmd_remove(args: argparse.Namespace) -> int:
    confirm = _confirm()
    confirm_active = (lambda prompt: True) if args.force_active else (confirm or _needs_force_active)
    account = accounts.remove_account(_store(), args.operands[0], yes=args.yes, confirm=confirm, confirm_active=confirm_active)
    _out(_("Removed {label}", label=_label(account)))
    return EXIT_OK


def _cmd_disable(args: argparse.Namespace) -> int:
    _out(_("Disabled {label}", label=_label(accounts.set_disabled(_store(), args.operands[0], True))))
    return EXIT_OK


def _cmd_enable(args: argparse.Namespace) -> int:
    _out(_("Enabled {label}", label=_label(accounts.set_disabled(_store(), args.operands[0], False))))
    return EXIT_OK


def _field_text(value: object) -> str:
    return "-" if value is None else f"{value:g}" if isinstance(value, float) else str(value)


def _per_account(args: argparse.Namespace, field: str, setter: Callable, reset) -> int:
    """alias/priority/threshold: no operand lists, one shows (or resets with --unset), two set."""
    store, operands = _store(), args.operands
    roster = store.load()
    if not operands:
        for number in roster.sequence:
            account = roster.accounts[number]
            _out(printable(f"{number}  {_field_text(getattr(account, field))}  {account.email}"))
        return EXIT_OK
    if args.unset:
        _out(_("Reset {field} of {label}", field=field, label=_label(setter(store, operands[0], reset))))
    elif len(operands) == 1:
        _out(_field_text(getattr(store.resolve(roster, operands[0]), field)))
    else:
        account = setter(store, operands[0], operands[1])
        _out(f"{_label(account)}: {field} {_field_text(getattr(account, field))}")
    return EXIT_OK


def _cmd_alias(args: argparse.Namespace) -> int:
    return _per_account(args, "alias", accounts.set_alias, None)


def _cmd_priority(args: argparse.Namespace) -> int:
    return _per_account(args, "priority", accounts.set_priority, DEFAULT_PRIORITY)


def _cmd_threshold(args: argparse.Namespace) -> int:
    return _per_account(args, "threshold", accounts.set_threshold, None)


def _cmd_swap(args: argparse.Namespace) -> int:
    accounts.swap_accounts(_store(), *args.operands)
    _out(_("Swapped {first} and {second}", first=args.operands[0], second=args.operands[1]))
    return EXIT_OK


def _cmd_move(args: argparse.Namespace) -> int:
    accounts.move_account(_store(), *args.operands)
    _out(_("Moved {account} to slot {slot}", account=args.operands[0], slot=args.operands[1]))
    return EXIT_OK


def _setting_text(item: settings.Item) -> str:
    return str(item.value).lower() if isinstance(item.value, bool) else str(item.value)


def _setting_line(item: settings.Item) -> str:
    if item.is_set:
        return f"{item.key} = {_setting_text(item)}"
    return _("{key} = {value}  (default)", key=item.key, value=_setting_text(item))


def _config_list(args: argparse.Namespace) -> int:
    current = settings.load()
    for key in current.unknown:
        _warn(_("unrecognized setting {key!r} in {config_path}", key=key, config_path=settings.config_path()))
    _json_or(args, lambda: settings.to_json(None),
             lambda: "\n".join(_setting_line(i) for i in settings.list_settings()))
    return EXIT_OK


def _cmd_config(args: argparse.Namespace) -> int:
    verb, rest = config_verb(args.operands), args.operands[1:]
    if verb == "list":
        return _config_list(args)
    if verb == "path":
        _out(str(settings.config_path()))
    elif verb == "get":
        _json_or(args, lambda: settings.to_json(None, rest[0]), lambda: _setting_text(settings.get(None, rest[0])))
    else:
        with FileLock(paths.lock_file()):
            item = settings.set_value(None, rest[0], rest[1]) if verb == "set" else settings.unset(None, rest[0])
        _out(f"{item.key} = {_setting_text(item)}")
    return EXIT_OK


def _cmd_export(args: argparse.Namespace) -> int:
    summary = transfer.export_accounts(_store(), args.operands[0], print_secrets=args.print_secrets, account=args.account,
                                       kiro_db=paths.kiro_db(), full=args.full, cache=_usage_cache(), encrypt=args.encrypt)
    if summary.warning:
        _warn(summary.warning)
    if summary.path is not None:  # on stdout the export itself is the output
        shown = {"count": summary.count, "path": summary.path}
        _out(_("Exported {count} account(s) to {path} (encrypted; import needs the same passphrase)", **shown) if summary.encrypted
             else _("Exported {count} account(s) to {path}", **shown))
    return EXIT_OK


def _cmd_import(args: argparse.Namespace) -> int:
    if args.force:
        _warn(_("--force overwrites the slot of an account that already exists"))
    source = args.operands[0]
    text = transfer.read_stdin(sys.stdin) if source == transfer.STDOUT else None
    summary = transfer.import_accounts(_store(), None if text is not None else Path(source), force=args.force,
                                       prune_unclaimed=args.prune_unclaimed, text=text, cache=_usage_cache(),
                                       with_settings=args.with_settings)
    if summary.kept:
        _warn(_("the login each replaced slot held is kept under `kswap unclaimed` ({items})", items=', '.join(summary.kept)))
    for gone in summary.pruned:
        _warn(_("unclaimed login {gone} was dropped to keep {unclaimed_cap}", gone=gone, unclaimed_cap=UNCLAIMED_CAP))
    _out(_("Imported: added {added}, updated {updated}, skipped {skipped}",
           added=list(summary.added), updated=list(summary.updated), skipped=list(summary.skipped)))
    for message in summary.warnings:
        _warn(message)
    if summary.not_applied:
        _warn(_("the file's settings were not applied ({keys}); `--with-settings` applies them, except backups.*", keys=", ".join(summary.not_applied)))
    if summary.settings or summary.readings:
        _out(_("From a full export: settings {settings}, credit readings adopted {readings}", settings=list(summary.settings), readings=summary.readings))
    return EXIT_OK


def _cmd_unclaimed(args: argparse.Namespace) -> int:
    store = _store()
    if args.purge_id is not None:
        maintenance.unclaimed_purge(store, args.purge_id)
        _out(printable(_("Removed unclaimed login {purge_id}", purge_id=args.purge_id)))
        return EXIT_OK
    rows = maintenance.unclaimed_list(store)
    if not rows:
        _out(_("No unclaimed logins."))
    for row in rows:
        _out(printable(f"{row['id']}  {row.get('savedAt') or '-'}  {row.get('fingerprint') or '-'}  {','.join(row.get('tokenTypes', [])) or '-'}"))
    return EXIT_OK


def _cmd_purge(args: argparse.Namespace) -> int:
    summary = maintenance.purge_all(_store(), yes=args.yes, confirm=_confirm())
    if summary.declined:
        _out(_("Cancelled"))
    else:
        _out(_("Removed: {items}", items=", ".join(summary.removed) or _("nothing to remove")))
    return EXIT_OK


def _cmd_upgrade(args: argparse.Namespace) -> int:
    return maintenance.run_upgrade(dict(os.environ))


def _cmd_encryption(args: argparse.Namespace) -> int:
    verb, root = args.operands[0], paths.data_root()
    if verb == "status":
        result = encryption.status(root)
        _json_or(args, lambda: encryption.status_to_json(result), lambda: encryption.format_status(result))
        if not result.healthy:
            _warn(_("encryption is on but the stored logins cannot be opened now; set KSWAP_PASSPHRASE or unlock the "
                    "keyring"))
        return EXIT_OK if result.healthy else EXIT_ERROR
    _out(encryption.format_change(encryption.enable(root) if verb == "enable" else encryption.disable(root)))
    return EXIT_OK


# --- ide (experimental) ---------------------------------------------------------------------------------------


def _ide_list(args: argparse.Namespace, rest: list[str]) -> int:
    result = ide.list_accounts(IdeStore(paths.ide_root()), paths.ide_cache_dir())
    _json_or(args, lambda: ideprint.list_to_json(result), lambda: ideprint.format_list(result, color=_color()))
    return EXIT_OK


def _ide_status(args: argparse.Namespace, rest: list[str]) -> int:
    result = ide.status(IdeStore(paths.ide_root()), paths.ide_cache_dir())
    _json_or(args, lambda: ideprint.status_to_json(result), lambda: ideprint.format_status(result, color=_color()))
    return EXIT_OK


def _ide_add(args: argparse.Namespace, rest: list[str]) -> int:
    notes: list[str] = []
    account = ide.add_login(IdeStore(paths.ide_root()), paths.ide_cache_dir(), slot=args.slot, alias=args.alias, confirm=_confirm(args.yes), notes=notes)
    for note in notes:
        _warn(note)
    _out(_("Saved {label}", label=ide.label(account)))
    return EXIT_OK


def _ide_switch(args: argparse.Namespace, rest: list[str]) -> int:
    backups = settings.backup_options()
    result = ide.switch_to(IdeStore(paths.ide_root()), paths.ide_cache_dir(), target=rest[0] if rest else None, force=args.force,
                           backups_keep=backups["backups_keep"], backups_max_age_days=backups["backups_max_age_days"])
    for message in result.warnings:
        _warn(message)
    _json_or(args, result.to_dict, lambda: printable(result.message, keep_newlines=True))
    return EXIT_OK


def _ide_remove(args: argparse.Namespace, rest: list[str]) -> int:
    confirm = _confirm()
    confirm_active = (lambda prompt: True) if args.force_active else (confirm or _needs_force_active)
    account = ide.remove_account(IdeStore(paths.ide_root()), paths.ide_cache_dir(), rest[0], yes=args.yes, confirm=confirm,
                                 confirm_active=confirm_active)
    _out(_("Removed {label}", label=ide.label(account)))
    return EXIT_OK


IDE_HANDLERS = {"list": _ide_list, "status": _ide_status, "add": _ide_add, "switch": _ide_switch, "remove": _ide_remove}


def _cmd_ide(args: argparse.Namespace) -> int:
    return IDE_HANDLERS[ide_verb(args.operands)](args, args.operands[1:])


def _cmd_help(args: argparse.Namespace) -> int:
    sys.stdout.write(build_parser().format_help())
    return EXIT_OK


HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "list": _cmd_list, "status": _cmd_status, "switch": _cmd_switch, "add": _cmd_add, "login": _cmd_login,
    "remove": _cmd_remove, "disable": _cmd_disable, "enable": _cmd_enable, "alias": _cmd_alias,
    "priority": _cmd_priority, "threshold": _cmd_threshold, "auto": _cmd_auto, "tui": _cmd_tui, "watch": _cmd_watch, "ide": _cmd_ide, "run": _cmd_run, "exec": _cmd_exec, "encryption": _cmd_encryption, "completion": _cmd_completion, "map": _cmd_map, "unmap": _cmd_unmap, "swap": _cmd_swap, "move": _cmd_move, "config": _cmd_config,
    "export": _cmd_export, "import": _cmd_import, "unclaimed": _cmd_unclaimed, "purge": _cmd_purge,
    "upgrade": _cmd_upgrade, "help": _cmd_help,
}


# --- main ---------------------------------------------------------------------------------------------------


def _in_container() -> bool:
    return any(os.path.exists(marker) for marker in CONTAINER_MARKERS)


def _refuse_root() -> None:
    """kswap edits login files: as root it would leave them owned by root. Containers are allowed."""
    if os.geteuid() == 0 and not _in_container() and os.environ.get(ENV_ALLOW_ROOT) != "1":
        raise KswapError(_("Do not run {prog} as root (unless running in a container; or set {env_allow_root}=1)",
                           prog=PROG, env_allow_root=ENV_ALLOW_ROOT))


def _message(exc: BaseException) -> str:
    """What the user reads: a KswapError as is; an OS error as the system said it, plus the path (it never
    holds token content); anything else is a bug, shown by type only (--debug has the traceback)."""
    if isinstance(exc, KswapError):
        return str(exc)
    if isinstance(exc, OSError) and exc.strerror:
        return f"{exc.strerror}: {exc.filename!r}" if exc.filename else exc.strerror
    return _("unexpected error ({type_name})", type_name=type(exc).__name__)


def _fail(exc: BaseException, args: argparse.Namespace | None, debug: bool) -> int:
    """Exit 1: `kswap: error: MESSAGE` on stderr, or the JSON envelope on stdout with --json."""
    message = _message(exc)
    if debug:
        traceback.print_exception(exc, file=sys.stderr)
    if args is not None and args.json:
        _out(json_output.dumps(json_output.error_envelope(exc, message)))
    else:
        print(_("{prog}: error: {message}", prog=PROG, message=printable(message, keep_newlines=True)), file=sys.stderr)
    return EXIT_ERROR


def _run(args: argparse.Namespace) -> int:
    implicit_tui = args.command is None
    if implicit_tui:
        if not sys.stdout.isatty():
            raise UsageError(_("no command given; try '{prog} help'", prog=PROG))
        if not sys.stdin.isatty():
            return _cmd_help(args)
        args.command = "tui"  # kswap alone on a terminal opens the dashboard
    if args.command not in ROOT_EXEMPT:
        _refuse_root()
        for number in _store().repair_pending():  # a kswap killed mid-write left a slot ahead of the roster
            _warn(_("repaired account {number}: its saved login had a new registration that sequence.json did not "
                    "know yet", number=number))
    try:
        return HANDLERS[args.command](args)
    except TerminalUnavailable:
        if implicit_tui:  # a terminal that cannot draw it (TERM=dumb, too small, no curses): the help, as before the dashboard
            return _cmd_help(args)
        raise


def _configured_language() -> str | None:
    """The `ui.language` setting; None when it cannot be read (a broken file is reported by the command itself)."""
    try:
        return str(settings.load().value("ui.language"))
    except Exception:  # noqa: BLE001  no settings, no HOME, a bad file: the locale decides
        return None


def _choose_language() -> None:
    """KSWAP_LANG, then `ui.language`, then the locale (i18n.resolve); the setting is read only when the variable does not decide."""
    configured = None if i18n.normalize(os.environ.get(i18n.ENV_LANG), strict=True) else _configured_language()
    i18n.use(i18n.resolve(os.environ, configured))


def _plain_streams() -> None:
    """A stream whose encoding cannot show an accent (C locale with PYTHONUTF8=0, LANG=...ISO-8859-1, ASCII) prints `?` instead of failing."""
    for stream in (sys.stdout, sys.stderr):
        try:
            "\u00e7\u00e3".encode(stream.encoding or "ascii")
        except (UnicodeEncodeError, LookupError):
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(errors="replace")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code (0, 1, 2 or 130); never calls sys.exit."""
    raw = list(sys.argv[1:] if argv is None else argv)
    args = None
    _choose_language()
    _plain_streams()
    if "--json" in raw[:raw.index("--")] if "--" in raw else "--json" in raw:
        i18n.use(i18n.ENGLISH)  # also for a command line argparse refuses: what a script reads is the same in every language
    try:
        args, translated = parse(raw)
        if args.json:
            i18n.use(i18n.ENGLISH)  # what a script reads is the same in every language
        if args.version:
            _out(f"{PROG} {__version__}")
            return EXIT_OK
        if args.help:
            return _cmd_help(args)
        if args.command is not None:
            validate(args, translated)
        return _run(args)
    except UsageError as exc:
        print(_("{prog}: error: {exc}\nTry '{prog} help'.", prog=PROG, exc=printable(str(exc), keep_newlines=True)), file=sys.stderr)
        return EXIT_USAGE
    except accounts.Declined:
        _out(_("Cancelled"))
        return EXIT_OK
    except KeyboardInterrupt:
        print(_("Interrupted"), file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as exc:  # KswapError or a bug: both end the command with exit 1
        return _fail(exc, args, bool(args and args.debug))
