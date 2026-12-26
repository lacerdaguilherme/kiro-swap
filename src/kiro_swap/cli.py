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
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from . import __version__, accounts, autoswitch, json_output, pathmap, runs, kirocli, listing, maintenance, paths, printer
from . import settings, switcher, transfer
from .exceptions import ConfigError, KswapError, ValidationError
from .locking import FileLock
from .store import UNCLAIMED_CAP, Store
from .textsafe import printable
from .usage import UsageCache

PROG = "kswap"
ENV_ALLOW_ROOT = "KSWAP_ALLOW_ROOT"
CONTAINER_MARKERS = ("/.dockerenv", "/run/.containerenv")
DEFAULT_PRIORITY = 0  # what `priority --unset` goes back to (Account.priority's default)
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130


class UsageError(Exception):
    """Invalid command line: exit 2, a short message and nothing touched."""


# --- legacy spellings and commands outside this version -----------------------------------------------

# legacy flag -> (subcommand, operand: 0 none, 1 required, "?" optional)
LEGACY_FLAGS: dict[str, tuple[str, int | str]] = {
    "--list": ("list", 0), "--status": ("status", 0), "--switch": ("switch", 0), "--switch-to": ("switch", 1),
    "--add-account": ("add", 0), "--login": ("login", "?"), "--remove-account": ("remove", 1),
    "--disable-account": ("disable", 1), "--enable-account": ("enable", 1), "--export": ("export", 1),
    "--import": ("import", 1), "--purge": ("purge", 0), "--upgrade": ("upgrade", 0),
    "--tui": ("tui", 0), "--watch": ("watch", 0), "--menubar": ("menubar", 0),
    "--add-token": ("add-token", "?"), "--import-usage": ("import-usage", 1),
}
SUBCOMMAND_ALIASES = {"ls": "list", "rm": "remove", "update": "upgrade"}
GLOBAL_LEADING_FLAGS = ("--debug", "--json")  # may come before a legacy flag
NOT_IMPLEMENTED = frozenset({
    "tokens", "desktop", "menubar", "import-usage", "add-token", "rc",
    "remote-control", "tui", "watch",
})
NOT_IMPLEMENTED_FLAGS = (("model", "--model"), ("sso", "--sso"), ("browser", "--browser"))
FIRST_ARGUMENT_ONLY = frozenset({"alias", "priority", "threshold", "swap", "move", "config", "unclaimed"})
ROOT_EXEMPT = frozenset({"help", "upgrade"})


def _takes_value(token: str) -> bool:
    return not token.startswith("-") or token == "-"


def translate(argv: Sequence[str]) -> list[str]:
    """Legacy spellings and aliases to the canonical `COMMAND [operand] [options]` form."""
    lead = 0
    while lead < len(argv) and argv[lead] in GLOBAL_LEADING_FLAGS:
        lead += 1
    head, rest = list(argv[:lead]), list(argv[lead:])
    if not rest:
        return list(argv)
    flag, equals, glued = rest[0].partition("=")  # argparse also accepts `--switch-to=2`
    if equals and LEGACY_FLAGS.get(flag, (None, 0))[1]:
        return [LEGACY_FLAGS[flag][0], glued, *rest[1:], *head]
    if rest[0] not in LEGACY_FLAGS:
        return [*head, SUBCOMMAND_ALIASES.get(rest[0], rest[0]), *rest[1:]]
    command, operand = LEGACY_FLAGS[rest[0]]
    tail = rest[1:]
    taken: list[str] = []
    if operand and tail and _takes_value(tail[0]):
        taken, tail = [tail[0]], tail[1:]
    elif operand == 1:
        raise UsageError(f"{rest[0]} requires a value")
    return [command, *taken, *tail, *head]


# --- the parser ---------------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message)


_HELP_COMMANDS = """\
commands:
  list (ls)                  accounts, credits and which one is active
  status                     the live login, its account and kiro-cli facts
  switch [ACCOUNT]           switch the login (no account: rotate, or --strategy)
  add                        save the live kiro-cli login as an account
  login [ACCOUNT]            log in through kiro-cli without touching the live login
  remove (rm) ACCOUNT        delete an account and its saved login
  disable | enable ACCOUNT   take an account out of, or back into, the rotation
  alias [ACCOUNT] [NAME]     show, list or set an alias (--unset clears it)
  priority [ACCOUNT] [TIER]  show, list or set a priority (--unset resets it)
  threshold [ACCOUNT] [PCT]  show, list or set the credit % used that makes `auto` leave the account
                             (40-99.9; --unset clears it; default: config autoswitch.threshold)
  auto [--once]              leave the active account when its credit passes the limit (threshold)
                             [--interval S] [--threshold PCT] [--cooldown S] [--strategy best|next-available]
                             [--dry-run] [--json]; --once exits 0 switched, 1 error, 2 nothing to do, 3 blocked
  run [ACCOUNT] [-- ARGS]    EXPERIMENTAL: run kiro-cli as ACCOUNT in this process only (the login stays as it is);
                             without ACCOUNT, the one mapped to this directory
  map [ACCOUNT [PATH]]       map a directory (default: this one) to an account for `run`; no argument lists them
  unmap [PATH]               drop the mapping of a directory (default: this one)
  swap A B                   exchange the numbers of two accounts
  move ACCOUNT SLOT          give an account another number
  config [list|get KEY|set KEY VALUE|unset KEY|path]
  export PATH | import PATH  move accounts between machines (export '-' = stdout, needs --print-secrets;
                             export --full adds settings, credit readings and the active number;
                             import '-' reads stdin; --force overwrites, keeping a copy in unclaimed;
                             --prune-unclaimed lets the oldest copies go when they do not fit)
  unclaimed [--purge ID]     logins no account owned when they were replaced
  purge                      remove everything kswap stores (the kiro-cli login stays)
  upgrade (update)           upgrade kiro-swap with the tool that installed it
  help                       this text

ACCOUNT is a number, an alias or an e-mail. Exit codes: 0 ok, 1 error, 2 usage, 130 Ctrl-C.
"""

_BOOLEANS = (
    "--json", "--debug", "--refresh", "--usable-first", "--force", "--require-idle", "--yes", "--force-active",
    "--print-secrets", "--unset", "--use-device-flow", "--once", "--dry-run", "--prune-unclaimed", "--full",
)
_VALUES = ("--alias", "--account", "--identity-provider", "--region", "--license", "--social",
           "--interval", "--cooldown", "--threshold")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROG, usage=f"{PROG} [--debug] COMMAND [ARGS] [OPTIONS]", epilog=_HELP_COMMANDS,
                     formatter_class=argparse.RawDescriptionHelpFormatter, add_help=False, allow_abbrev=False)
    parser.add_argument("command", nargs="?", help=argparse.SUPPRESS)
    parser.add_argument("operands", nargs="*", help=argparse.SUPPRESS)
    parser.add_argument("-h", "--help", action="store_true", help="show this help")
    parser.add_argument("--version", action="store_true", help="print the version")
    for flag in _BOOLEANS:
        parser.add_argument(flag, action="store_true", help=_FLAG_HELP.get(flag, "see the commands below"))
    for flag in _VALUES:
        parser.add_argument(flag, help=_FLAG_HELP.get(flag, "see the commands below"))
    parser.add_argument("--strategy", choices=("best", "next-available"), help="switch, auto: pick by credits instead of rotating")
    parser.add_argument("--slot", type=int, metavar="N", help="add: the number to store the account under")
    parser.add_argument("--purge", dest="purge_id", metavar="ID", help="unclaimed: delete one login")
    parser.add_argument("--model", help=argparse.SUPPRESS)  # --model, --sso and --browser are accepted only to say
    parser.add_argument("--sso", action="store_true", help=argparse.SUPPRESS)  # they are not available here
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    return parser


_FLAG_HELP = {
    "--json": "list, status, switch, config list/get: JSON on stdout; auto: one JSON object per line",
    "--debug": "traceback on stderr when a command fails",
    "--refresh": "list: ask kiro-cli for the active account's credits now",
    "--usable-first": "list: accounts with credits left first",
    "--force": "switch ACCOUNT: skip the write-back of the live login; import: overwrite existing slots",
    "--require-idle": "switch: refuse while a kiro-cli runs",
    "--yes": "answer yes to the [y/N] question of add, remove and purge",
    "--force-active": "remove: also remove the account kiro-cli is logged in to",
    "--print-secrets": "export: allow writing credentials to stdout",
    "--full": "export: also the settings, each account's last credit reading and the active number",
    "--prune-unclaimed": "import --force: let the oldest unclaimed logins go when the copies it keeps do not fit",
    "--unset": "alias, priority, threshold: clear the value",
    "--alias": "add, login: alias for the account",
    "--account": "export: only this account",
    "--identity-provider": "login: IAM Identity Center start URL",
    "--region": "login: IAM Identity Center region",
    "--license": "login: kiro license (free or pro)",
    "--social": "login: google or github",
    "--use-device-flow": "login: device code instead of the browser",
    "--once": "auto: check once and exit (0 switched, 1 error, 2 nothing to do, 3 blocked)",
    "--dry-run": "auto: say what would be switched, change nothing",
    "--interval": "auto: seconds between checks (default 60)",
    "--cooldown": "auto: seconds to wait after a switch before another (default 300)",
    "--threshold": "auto: percent of credit used that triggers a switch (40-99.9; default per account, then config)",
}


def split_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """`kswap [--debug] run [ACCOUNT] -- ARGS`: what follows the first `--` is for kiro-cli, not for kswap."""
    lead = 0
    while lead < len(argv) and argv[lead] in GLOBAL_LEADING_FLAGS:
        lead += 1
    if lead < len(argv) and argv[lead] == "run" and "--" in argv[lead:]:
        cut = list(argv).index("--", lead)
        return list(argv[:cut]), list(argv[cut + 1:])
    return list(argv), []


def parse(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]]:
    """The parsed arguments and the translated argv; UsageError for anything unusable."""
    own, passthrough = split_passthrough(argv)
    translated = translate(own)
    if translated and translated[0] in NOT_IMPLEMENTED:
        raise UsageError(f"'{translated[0]}' is not implemented in this version")
    args = build_parser().parse_intermixed_args(translated)
    args.passthrough = tuple(passthrough)
    return args, translated


# --- cross-flag rules (cswap-spec 1.5) ------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """`dest` may be set only where `applies(command, operands)` is true."""

    dest: str
    flag: str
    where: str
    applies: Callable[[str, list[str]], bool]


def _only(*commands: str) -> Callable[[str, list[str]], bool]:
    return lambda command, operands: command in commands


def _config_verb(operands: list[str]) -> str:
    return operands[0] if operands else "list"


RULES: tuple[Rule, ...] = (
    Rule("refresh", "--refresh", "'list'", _only("list")),
    Rule("usable_first", "--usable-first", "'list'", _only("list")),
    Rule("json", "--json", "list, status, switch, auto and config list/get",
         lambda c, o: c in ("list", "status", "switch", "auto") or (c == "config" and _config_verb(o) in ("list", "get"))),
    Rule("strategy", "--strategy", "'switch' without an account and 'auto'", lambda c, o: (c == "switch" and not o) or c == "auto"),
    Rule("once", "--once", "'auto'", _only("auto")),
    Rule("dry_run", "--dry-run", "'auto'", _only("auto")),
    Rule("interval", "--interval", "'auto'", _only("auto")),
    Rule("cooldown", "--cooldown", "'auto'", _only("auto")),
    Rule("threshold", "--threshold", "'auto'", _only("auto")),
    Rule("force", "--force", "'import' and 'switch ACCOUNT'", lambda c, o: c == "import" or (c == "switch" and bool(o))),
    Rule("require_idle", "--require-idle", "'switch'", _only("switch")),
    Rule("yes", "--yes", "add, remove and purge", _only("add", "remove", "purge")),
    Rule("force_active", "--force-active", "'remove'", _only("remove")),
    Rule("slot", "--slot", "'add'", _only("add")),
    Rule("alias", "--alias", "add and login", _only("add", "login")),
    Rule("account", "--account", "'export'", _only("export")),
    Rule("print_secrets", "--print-secrets", "'export'", _only("export")),
    Rule("full", "--full", "'export'", _only("export")),
    Rule("prune_unclaimed", "--prune-unclaimed", "'import'", _only("import")),
    Rule("unset", "--unset", "alias, priority and threshold", _only("alias", "priority", "threshold")),
    Rule("purge_id", "--purge", "'unclaimed'", _only("unclaimed")),
    Rule("identity_provider", "--identity-provider", "'login'", _only("login")),
    Rule("region", "--region", "'login'", _only("login")),
    Rule("license", "--license", "'login'", _only("login")),
    Rule("social", "--social", "'login'", _only("login")),
    Rule("use_device_flow", "--use-device-flow", "'login'", _only("login")),
)

# command -> (fewest operands, most operands, name of the first operand)
OPERANDS: dict[str, tuple[int, int, str]] = {
    "list": (0, 0, ""), "status": (0, 0, ""), "switch": (0, 1, "ACCOUNT"), "add": (0, 0, ""), "login": (0, 1, "ACCOUNT"),
    "remove": (1, 1, "ACCOUNT"), "disable": (1, 1, "ACCOUNT"), "enable": (1, 1, "ACCOUNT"),
    "alias": (0, 2, "ACCOUNT"), "priority": (0, 2, "ACCOUNT"), "threshold": (0, 2, "ACCOUNT"), "swap": (2, 2, "ACCOUNT"), "move": (2, 2, "ACCOUNT"),
    "config": (0, 3, "VERB"), "export": (1, 1, "PATH"), "import": (1, 1, "PATH"), "unclaimed": (0, 0, ""),
    "purge": (0, 0, ""), "upgrade": (0, 0, ""), "auto": (0, 0, ""),
    "run": (0, 1, "ACCOUNT"), "map": (0, 2, "ACCOUNT"), "unmap": (0, 1, "PATH"), "help": (0, 99, ""),
}
NON_EMPTY = ("remove", "disable", "enable", "switch", "export", "import", "run", "map")
CONFIG_OPERANDS = {"list": 0, "path": 0, "get": 1, "unset": 1, "set": 2}


def _is_set(value: object) -> bool:
    return value is not None and value is not False


def _check_operands(command: str, operands: list[str]) -> None:
    low, high, name = OPERANDS[command]
    if len(operands) < low:
        raise UsageError(f"'{command}' requires {low} argument{'s' if low != 1 else ''}")
    if len(operands) > high:
        raise UsageError(f"'{command}' takes at most {high} argument{'s' if high != 1 else ''}")
    if command in NON_EMPTY and operands and operands[0] == "":
        raise UsageError(f"'{command}' requires a non-empty {name}")


def _check_config(operands: list[str]) -> None:
    verb = _config_verb(operands)
    if verb not in CONFIG_OPERANDS:
        raise UsageError(f"unknown config action {verb!r}; use list, get, set, unset or path")
    if len(operands[1:]) != CONFIG_OPERANDS[verb]:
        raise UsageError(f"'config {verb}' takes {CONFIG_OPERANDS[verb]} argument(s) after the action")


def _check_command_specifics(args: argparse.Namespace) -> None:
    command, operands = args.command, args.operands
    if command == "config":
        _check_config(operands)
    if command in ("alias", "priority", "threshold") and args.unset and len(operands) != 1:
        raise UsageError(f"'{command} --unset' takes exactly one account")
    if command == "unclaimed" and args.purge_id == "":
        raise UsageError("'unclaimed --purge' requires a non-empty ID")
    if command == "import" and args.prune_unclaimed and not args.force:
        raise UsageError("--prune-unclaimed only applies together with --force")
    if command == "export" and operands[0] == "-" and not args.print_secrets:
        raise UsageError("exporting to stdout prints credentials in plain text; add --print-secrets or give a file path")


def validate(args: argparse.Namespace, translated: Sequence[str]) -> None:
    """Raise UsageError for a command or modifier that does not fit (nothing has been touched yet)."""
    for dest, flag in NOT_IMPLEMENTED_FLAGS:
        if _is_set(getattr(args, dest)):
            raise UsageError(f"{flag} is not implemented in this version")
    command = args.command
    if command in NOT_IMPLEMENTED:
        raise UsageError(f"'{command}' is not implemented in this version")
    if command not in OPERANDS:
        raise UsageError(f"unknown command {command!r}; try '{PROG} help'")
    if command in FIRST_ARGUMENT_ONLY and translated[0] != command:
        raise UsageError(f"'{command}' must be the first argument (before any option)")
    for rule in RULES:
        if _is_set(getattr(args, rule.dest)) and not rule.applies(command, args.operands):
            raise UsageError(f"{rule.flag} only applies to {rule.where}")
    _check_operands(command, args.operands)
    _check_command_specifics(args)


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
                                backups_keep=int(settings.get(None, "backups.keep").value))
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
    ctx = autoswitch.Context(store, cli, env, _usage_cache(), _ttl(), autoswitch.default_threshold(),
                             backups_keep=int(settings.get(None, "backups.keep").value))
    emit = _emit_outcome(args)
    if not args.once:
        return autoswitch.run_loop(ctx, opts, emit)
    outcome = autoswitch.run_tick(ctx, opts)
    emit(outcome)
    return outcome.exit_code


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
    verb, rest = _config_verb(args.operands), args.operands[1:]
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
                                       kiro_db=paths.kiro_db(), full=args.full, cache=_usage_cache())
    if summary.warning:
        _warn(summary.warning)
    if summary.path is not None:  # on stdout the export itself is the output
        _out(f"Exported {summary.count} account(s) to {summary.path}")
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


def _cmd_help(args: argparse.Namespace) -> int:
    sys.stdout.write(build_parser().format_help())
    return EXIT_OK


HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "list": _cmd_list, "status": _cmd_status, "switch": _cmd_switch, "add": _cmd_add, "login": _cmd_login,
    "remove": _cmd_remove, "disable": _cmd_disable, "enable": _cmd_enable, "alias": _cmd_alias,
    "priority": _cmd_priority, "threshold": _cmd_threshold, "auto": _cmd_auto, "run": _cmd_run, "map": _cmd_map, "unmap": _cmd_unmap, "swap": _cmd_swap, "move": _cmd_move, "config": _cmd_config,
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
        return _cmd_help(args)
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
