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
from . import completion, encryption, ide, ideprint, retry, settings, switcher, transfer, tuiapp, tuimodel, tuiscreen
from .cliparse import PROG, ROOT_EXEMPT, UsageError, build_parser, config_verb, ide_verb, parse, validate
from .exceptions import ConfigError, KswapError, ValidationError
from .locking import FileLock
from .idestore import IdeStore
from .store import UNCLAIMED_CAP, Store
from .textsafe import printable
from .usage import UsageCache

ENV_ALLOW_ROOT = "KSWAP_ALLOW_ROOT"
CONTAINER_MARKERS = ("/.dockerenv", "/run/.containerenv")
DEFAULT_PRIORITY = 0  # what `priority --unset` goes back to (Account.priority's default)
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130


# --- shared helpers of the handlers ---------------------------------------------------------------------------


def _out(text: str) -> None:
    print(text)


def _warn(message: str) -> None:
    print(f"warning: {printable(message, keep_newlines=True)}", file=sys.stderr)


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
    return sys.stdin.readline().strip().lower() in ("y", "yes")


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
    return printable(f"account {account.number} ({account.email})")


# --- handlers -------------------------------------------------------------------------------------------------


def _cmd_list(args: argparse.Namespace) -> int:
    store, (cli, env) = _store(), _kiro()
    result = listing.list_accounts(store, store.load(), cli, env, _usage_cache(), ttl_seconds=_ttl(),
                                   refresh=args.refresh, usable_first=args.usable_first)
    if result.unmanaged:
        _warn("the live kiro-cli login is not managed by kswap; run `kswap add` to save it")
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
        raise ConfigError("No accounts are managed yet; run `kswap add` first")
    return roster, store.resolve(roster, target)


def _cmd_run(args: argparse.Namespace) -> int:
    store = _store()
    if args.operands:
        _, account = _roster_account(store, args.operands[0])
    else:
        account = _mapped_account(store, os.getcwd())
    result = runs.run_account(store, account, args.passthrough, cli=kirocli.locate_kiro_cli(), base_env=os.environ)
    for message in result.warnings:
        _warn(message)
    return result.exit_code


def _cmd_exec(args: argparse.Namespace) -> int:
    cli, _ = _kiro()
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
        raise ValidationError("no account given and this directory is not mapped; use `kswap run ACCOUNT` or `kswap map ACCOUNT`")
    if account is None:
        raise ValidationError(f"{printable(hit[0])} is mapped to an account that was removed; run `kswap unmap` there")
    return account


def _cmd_map(args: argparse.Namespace) -> int:
    store = _store()
    if not args.operands:
        roster = store.load()
        maps = pathmap.load()
        for directory, account_id in maps.items():
            account = pathmap.account_by_id(roster, account_id)
            who = f"{account.number}  {account.email}" if account else "(removed account)"
            _out(printable(f"{directory}  ->  {who}"))
        if not maps:
            _out("No directories are mapped.")
        return EXIT_OK
    _, account = _roster_account(store, args.operands[0])
    directory = pathmap.add(args.operands[1] if len(args.operands) > 1 else os.getcwd(), account)
    _out(printable(f"Mapped {directory} to {_label(account)}"))
    return EXIT_OK


def _cmd_unmap(args: argparse.Namespace) -> int:
    directory = pathmap.remove(args.operands[0] if args.operands else os.getcwd())
    _out("This directory was not mapped." if directory is None else printable(f"Unmapped {directory}"))
    return EXIT_OK


def _cmd_add(args: argparse.Namespace) -> int:
    cli, env = _kiro()
    account = accounts.add_account(_store(), cli, env, slot=args.slot, alias=args.alias, confirm=_confirm(args.yes))
    _out(f"Saved {_label(account)}")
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
    _out(f"{'Added' if result.created else 'Updated'} {_label(result.account)}")
    return EXIT_OK


def _needs_force_active(prompt: str) -> bool:
    raise ValidationError(f"{prompt}\nThis is the login kiro-cli is using now; --yes does not cover it. Add --force-active to remove it anyway")


def _cmd_remove(args: argparse.Namespace) -> int:
    confirm = _confirm()
    confirm_active = (lambda prompt: True) if args.force_active else (confirm or _needs_force_active)
    account = accounts.remove_account(_store(), args.operands[0], yes=args.yes, confirm=confirm, confirm_active=confirm_active)
    _out(f"Removed {_label(account)}")
    return EXIT_OK


def _cmd_disable(args: argparse.Namespace) -> int:
    _out(f"Disabled {_label(accounts.set_disabled(_store(), args.operands[0], True))}")
    return EXIT_OK


def _cmd_enable(args: argparse.Namespace) -> int:
    _out(f"Enabled {_label(accounts.set_disabled(_store(), args.operands[0], False))}")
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
        _out(f"Reset {field} of {_label(setter(store, operands[0], reset))}")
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
    _out(f"Swapped {args.operands[0]} and {args.operands[1]}")
    return EXIT_OK


def _cmd_move(args: argparse.Namespace) -> int:
    accounts.move_account(_store(), *args.operands)
    _out(f"Moved {args.operands[0]} to slot {args.operands[1]}")
    return EXIT_OK


def _setting_text(item: settings.Item) -> str:
    return str(item.value).lower() if isinstance(item.value, bool) else str(item.value)


def _config_list(args: argparse.Namespace) -> int:
    current = settings.load()
    for key in current.unknown:
        _warn(f"unrecognized setting {key!r} in {settings.config_path()}")
    _json_or(args, lambda: settings.to_json(None),
             lambda: "\n".join(f"{i.key} = {_setting_text(i)}{'' if i.is_set else '  (default)'}" for i in settings.list_settings()))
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
        _out(f"Exported {summary.count} account(s) to {summary.path}" + (" (encrypted; import needs the same passphrase)" if summary.encrypted else ""))
    return EXIT_OK


def _cmd_import(args: argparse.Namespace) -> int:
    if args.force:
        _warn("--force overwrites the slot of an account that already exists")
    source = args.operands[0]
    text = transfer.read_stdin(sys.stdin) if source == transfer.STDOUT else None
    summary = transfer.import_accounts(_store(), None if text is not None else Path(source), force=args.force,
                                       prune_unclaimed=args.prune_unclaimed, text=text, cache=_usage_cache())
    if summary.kept:
        _warn(f"the login each replaced slot held is kept under `kswap unclaimed` ({', '.join(summary.kept)})")
    for gone in summary.pruned:
        _warn(f"unclaimed login {gone} was dropped to keep {UNCLAIMED_CAP}")
    _out(f"Imported: added {list(summary.added)}, updated {list(summary.updated)}, skipped {list(summary.skipped)}")
    if summary.settings or summary.readings:
        _out(f"From a full export: settings {list(summary.settings)}, credit readings adopted {summary.readings}")
    return EXIT_OK


def _cmd_unclaimed(args: argparse.Namespace) -> int:
    store = _store()
    if args.purge_id is not None:
        maintenance.unclaimed_purge(store, args.purge_id)
        _out(printable(f"Removed unclaimed login {args.purge_id}"))
        return EXIT_OK
    rows = maintenance.unclaimed_list(store)
    if not rows:
        _out("No unclaimed logins.")
    for row in rows:
        _out(printable(f"{row['id']}  {row.get('savedAt') or '-'}  {row.get('fingerprint') or '-'}  {','.join(row.get('tokenTypes', [])) or '-'}"))
    return EXIT_OK


def _cmd_purge(args: argparse.Namespace) -> int:
    summary = maintenance.purge_all(_store(), yes=args.yes, confirm=_confirm())
    if summary.declined:
        _out("Cancelled")
    else:
        _out("Removed: " + (", ".join(summary.removed) or "nothing to remove"))
    return EXIT_OK


def _cmd_upgrade(args: argparse.Namespace) -> int:
    return maintenance.run_upgrade(dict(os.environ))


def _cmd_encryption(args: argparse.Namespace) -> int:
    verb, root = args.operands[0], paths.data_root()
    if verb == "status":
        result = encryption.status(root)
        _json_or(args, lambda: encryption.status_to_json(result), lambda: encryption.format_status(result))
        if not result.healthy:
            _warn("encryption is on but the stored logins cannot be opened now; set KSWAP_PASSPHRASE or unlock the keyring")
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
    account = ide.add_login(IdeStore(paths.ide_root()), paths.ide_cache_dir(), slot=args.slot, alias=args.alias, confirm=_confirm(args.yes))
    _out(f"Saved {ide.label(account)}")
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
    _out(f"Removed {ide.label(account)}")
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
        raise KswapError(f"Do not run {PROG} as root (unless running in a container; or set {ENV_ALLOW_ROOT}=1)")


def _message(exc: BaseException) -> str:
    """What the user reads: a KswapError as is; an OS error as the system said it, plus the path (it never
    holds token content); anything else is a bug, shown by type only (--debug has the traceback)."""
    if isinstance(exc, KswapError):
        return str(exc)
    if isinstance(exc, OSError) and exc.strerror:
        return f"{exc.strerror}: {exc.filename!r}" if exc.filename else exc.strerror
    return f"unexpected error ({type(exc).__name__})"


def _fail(exc: BaseException, args: argparse.Namespace | None, debug: bool) -> int:
    """Exit 1: `kswap: error: MESSAGE` on stderr, or the JSON envelope on stdout with --json."""
    message = _message(exc)
    if debug:
        traceback.print_exception(exc, file=sys.stderr)
    if args is not None and args.json:
        _out(json_output.dumps(json_output.error_envelope(exc, message)))
    else:
        print(f"{PROG}: error: {printable(message, keep_newlines=True)}", file=sys.stderr)
    return EXIT_ERROR


def _run(args: argparse.Namespace) -> int:
    if args.command is None:
        if not sys.stdout.isatty():
            raise UsageError(f"no command given; try '{PROG} help'")
        if not sys.stdin.isatty():
            return _cmd_help(args)
        args.command = "tui"  # kswap alone on a terminal opens the dashboard
    if args.command not in ROOT_EXEMPT:
        _refuse_root()
        for number in _store().repair_pending():  # a kswap killed mid-write left a slot ahead of the roster
            _warn(f"repaired account {number}: its saved login had a new registration that sequence.json did not know yet")
    return HANDLERS[args.command](args)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code (0, 1, 2 or 130); never calls sys.exit."""
    raw = list(sys.argv[1:] if argv is None else argv)
    args = None
    try:
        args, translated = parse(raw)
        if args.version:
            _out(f"{PROG} {__version__}")
            return EXIT_OK
        if args.help:
            return _cmd_help(args)
        if args.command is not None:
            validate(args, translated)
        return _run(args)
    except UsageError as exc:
        print(f"{PROG}: error: {printable(str(exc), keep_newlines=True)}\nTry '{PROG} help'.", file=sys.stderr)
        return EXIT_USAGE
    except accounts.Declined:
        _out("Cancelled")
        return EXIT_OK
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as exc:  # KswapError or a bug: both end the command with exit 1
        return _fail(exc, args, bool(args and args.debug))
