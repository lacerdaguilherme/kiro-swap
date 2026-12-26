"""The `kswap` command line grammar: legacy spellings, the parser, the cross-flag rules and the validation.

The contract is the cswap's (cswap-spec.md section 1): a subcommand is the first argument, legacy flag
spellings (`--switch-to`, `--list`, ...) are translated to it, and a table of rules rejects a modifier that
does not belong to the command. Nothing here runs a command: `cli` dispatches.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from typing import Callable, Sequence

from .i18n import N_, _

PROG = "kswap"
_PLAIN_HELP: dict[str, bool] = {"color": False} if sys.version_info >= (3, 14) else {}  # 3.14 colors its help on a terminal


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
    "remote-control",
})
NOT_IMPLEMENTED_FLAGS = (("model", "--model"), ("sso", "--sso"), ("browser", "--browser"))
FIRST_ARGUMENT_ONLY = frozenset({"alias", "priority", "threshold", "swap", "move", "config", "unclaimed", "encryption"})
ROOT_EXEMPT = frozenset({"help", "upgrade", "completion"})  # also: no repair of a half-written slot, no write at all
COMPLETION_SHELLS = ("bash", "zsh", "fish")
COMPLETION_ACCOUNTS = "accounts"  # `kswap completion accounts`: what the completion scripts call, not a shell
PASSTHROUGH_COMMANDS = frozenset({"run", "exec"})  # what follows `--` goes to kiro-cli
ENCRYPTION_VERBS = ("enable", "disable", "status")
IDE_ALIASES = {"ls": "list", "rm": "remove"}
IDE_ARGUMENTS = {"list": (0, 0), "status": (0, 0), "add": (0, 0), "switch": (0, 1), "remove": (1, 1)}  # verb -> (fewest, most) after it
IDE_FLAG_VERBS = {  # dest -> the `ide` verbs it applies to
    "json": ("list", "status", "switch"), "force": ("switch",), "yes": ("add", "remove"), "force_active": ("remove",),
    "slot": ("add",), "alias": ("add",),
}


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
        raise UsageError(_("{flag} requires a value", flag=rest[0]))
    return [command, *taken, *tail, *head]


# --- the parser ---------------------------------------------------------------------------------------


_ARGPARSE_ERRORS = (  # argparse's own messages (English in every Python), matched by their shape and said again in the language in use
    (re.compile(r"unrecognized arguments: (?P<arguments>.*)", re.S), N_("unrecognized arguments: {arguments}")),
    (re.compile(r"argument (?P<name>.+?): expected one argument"), N_("argument {name}: expected one argument")),
    (re.compile(r"argument (?P<name>.+?): invalid choice: (?P<value>.+?) \(choose from (?P<choices>.*)\)", re.S),
     N_("argument {name}: invalid choice: {value} (choose from {choices})")),
    (re.compile(r"argument (?P<name>.+?): invalid int value: (?P<value>.*)", re.S), N_("argument {name}: invalid int value: {value}")),
    (re.compile(r"argument (?P<name>.+?): ignored explicit argument (?P<value>.*)", re.S),
     N_("argument {name}: ignored explicit argument {value}")),
)


def translate_argparse_error(message: str) -> str:
    """argparse's `message` in the language in use when it is one of the few kswap can meet, else as it came."""
    for pattern, msgid in _ARGPARSE_ERRORS:
        found = pattern.fullmatch(message)
        if found:
            return _(msgid, **found.groupdict())
    return message


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(translate_argparse_error(message))


class _Formatter(argparse.RawDescriptionHelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, _("usage: ") if prefix is None else prefix)


_HELP_ENTRIES = (  # msgids: each is one command of the help, its left column is never translated
    N_("  list (ls)                  accounts, credits and which one is active"),
    N_("  status                     the live login, its account and kiro-cli facts"),
    N_("  switch [ACCOUNT]           switch the login (no account: rotate, or --strategy)"),
    N_("  add                        save the live kiro-cli login as an account"),
    N_("  login [ACCOUNT]            log in through kiro-cli without touching the live login"),
    N_("  remove (rm) ACCOUNT        delete an account and its saved login"),
    N_("  disable | enable ACCOUNT   take an account out of, or back into, the rotation"),
    N_("  alias [ACCOUNT] [NAME]     show, list or set an alias (--unset clears it)"),
    N_("  priority [ACCOUNT] [TIER]  show, list or set a priority (--unset resets it)"),
    N_("  threshold [ACCOUNT] [PCT]  show, list or set the credit % used that makes `auto` leave the account\n"
       "                             (40-99.9; --unset clears it; default: config autoswitch.threshold)"),
    N_("  auto [--once]              leave the active account when its credit passes the limit (threshold)\n"
       "                             [--interval S] [--threshold PCT] [--cooldown S] [--strategy best|next-available]\n"
       "                             [--dry-run] [--json]; --once exits 0 switched, 1 error, 2 nothing to do, 3 blocked"),
    N_("  tui [--interval S] [--auto]\n"
       "                             a terminal dashboard (the same as `kswap` alone on a terminal): up/down or j/k move,\n"
       "                             Enter switches, r reads again, d disables or enables, a turns auto on or off, w opens\n"
       "                             the watch, q quits; --auto starts with auto on (needs Python's curses module)"),
    N_("  watch [--interval S] [--auto]\n"
       "                             a live, read-only panel of the accounts and their credits (r reads now, q quits);\n"
       "                             --auto also lets it switch, like `kswap auto` (default interval 30 s)"),
    N_("  run [ACCOUNT] [-- ARGS]    EXPERIMENTAL: run kiro-cli as ACCOUNT in this process only (the login stays as it is);\n"
       "                             without ACCOUNT, the one mapped to this directory"),
    N_("  exec -- ARGS              run kiro-cli on the live login; when it fails for lack of credit (UsageLimitReachedError),\n"
       "                             switch with --strategy best|next-available and run ARGS again, once per account left\n"
       "                             (non-interactive use: stderr is passed through; --resume is never added)"),
    N_("  completion bash|zsh|fish   print a shell completion script (eval \"$(kswap completion bash)\")"),
    N_("  map [ACCOUNT [PATH]]       map a directory (default: this one) to an account for `run`; no argument lists them"),
    N_("  unmap [PATH]               drop the mapping of a directory (default: this one)"),
    N_("  ide list|status|add|switch|remove [ACCOUNT]\n"
       "                             EXPERIMENTAL: the Kiro IDE accounts, with numbers and aliases of their own\n"
       "                             (ide add [--alias NAME] [--slot N] saves the IDE login; ide switch [ACCOUNT] [--force]\n"
       "                             changes it; ide remove ACCOUNT [--yes] [--force-active]; list, status and switch take --json)"),
    N_("  swap A B                   exchange the numbers of two accounts"),
    N_("  move ACCOUNT SLOT          give an account another number"),
    N_("  config [list|get KEY|set KEY VALUE|unset KEY|path]"),
    N_("  encryption enable|disable|status\n"
       "                             OPTIONAL encryption at rest of the saved logins (needs kiro-swap[encryption] and a passphrase\n"
       "                             in KSWAP_PASSPHRASE or the keyring); status takes --json; off by default"),
    N_("  export PATH | import PATH  move accounts between machines (export '-' = stdout, needs --print-secrets;\n"
       "                             export --full adds settings, credit readings and the active number;\n"
       "                             export --encrypt seals the file with KSWAP_PASSPHRASE or the keyring (import opens it);\n"
       "                             import '-' reads stdin; --force overwrites, keeping a copy in unclaimed;\n"
       "                             --prune-unclaimed lets the oldest copies go when they do not fit;\n"
       "                             --with-settings also applies the settings of a full export, except backups.*)"),
    N_("  unclaimed [--purge ID]     logins no account owned when they were replaced"),
    N_("  purge                      remove everything kswap stores (the kiro-cli login stays)"),
    N_("  upgrade (update)           upgrade kiro-swap with the tool that installed it"),
    N_("  help                       this text"),
)
_HELP_TAIL = N_("ACCOUNT is a number, an alias or an e-mail. Exit codes: 0 ok, 1 error, 2 usage, 130 Ctrl-C.")


def help_commands() -> str:
    """The `commands:` part of the help, in the language in use."""
    return "\n".join([_("commands:"), *(_(entry) for entry in _HELP_ENTRIES)]) + "\n\n" + _(_HELP_TAIL) + "\n"

_BOOLEANS = (
    "--json", "--debug", "--refresh", "--usable-first", "--force", "--require-idle", "--yes", "--force-active",
    "--print-secrets", "--unset", "--use-device-flow", "--once", "--dry-run", "--prune-unclaimed", "--full", "--encrypt", "--with-settings",
)  # (--auto is added apart: its dest is `with_auto`, `auto` being a command)
_VALUES = ("--alias", "--account", "--identity-provider", "--region", "--license", "--social",
           "--interval", "--cooldown", "--threshold")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROG, usage=f"{PROG} [--debug] COMMAND [ARGS] [OPTIONS]", epilog=help_commands(),
                     formatter_class=_Formatter, add_help=False, allow_abbrev=False, **_PLAIN_HELP)
    parser.add_argument("command", nargs="?", help=argparse.SUPPRESS)
    parser.add_argument("operands", nargs="*", help=argparse.SUPPRESS)
    options = parser.add_argument_group(_("options"))  # the default group is titled in English by argparse itself
    options.add_argument("-h", "--help", action="store_true", help=_("show this help"))
    options.add_argument("--version", action="store_true", help=_("print the version"))
    for flag in _BOOLEANS:
        options.add_argument(flag, action="store_true", help=_flag_help(flag))
    for flag in _VALUES:
        options.add_argument(flag, help=_flag_help(flag))
    options.add_argument("--auto", dest="with_auto", action="store_true", help=_flag_help("--auto"))
    options.add_argument("--strategy", choices=("best", "next-available"), help=_("switch, auto: pick by credits instead of rotating"))
    options.add_argument("--slot", type=int, metavar="N", help=_("add: the number to store the account under"))
    options.add_argument("--purge", dest="purge_id", metavar="ID", help=_("unclaimed: delete one login"))
    parser.add_argument("--model", help=argparse.SUPPRESS)  # --model, --sso and --browser are accepted only to say
    parser.add_argument("--sso", action="store_true", help=argparse.SUPPRESS)  # they are not available here
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    return parser


_FLAG_HELP = {  # msgids
    "--json": N_("list, status, switch, config list/get: JSON on stdout; auto: one JSON object per line"),
    "--debug": N_("traceback on stderr when a command fails"),
    "--refresh": N_("list: ask kiro-cli for the active account's credits now"),
    "--usable-first": N_("list: accounts with credits left first"),
    "--force": N_("switch ACCOUNT: skip the write-back of the live login; import: overwrite existing slots"),
    "--require-idle": N_("switch: refuse while a kiro-cli runs"),
    "--yes": N_("answer yes to the [y/N] question of add, remove and purge"),
    "--force-active": N_("remove: also remove the account kiro-cli is logged in to"),
    "--print-secrets": N_("export: allow writing credentials to stdout"),
    "--encrypt": N_("export: seal the file with the passphrase (KSWAP_PASSPHRASE or the keyring); stdout then needs no --print-secrets"),
    "--full": N_("export: also the settings, each account's last credit reading and the active number"),
    "--with-settings": N_("import: also apply the settings of a full export (never the backups.* ones)"),
    "--prune-unclaimed": N_("import --force: let the oldest unclaimed logins go when the copies it keeps do not fit"),
    "--unset": N_("alias, priority, threshold: clear the value"),
    "--alias": N_("add, login: alias for the account"),
    "--account": N_("export: only this account"),
    "--identity-provider": N_("login: IAM Identity Center start URL"),
    "--region": N_("login: IAM Identity Center region"),
    "--license": N_("login: kiro license (free or pro)"),
    "--social": N_("login: google or github"),
    "--use-device-flow": N_("login: device code instead of the browser"),
    "--once": N_("auto: check once and exit (0 switched, 1 error, 2 nothing to do, 3 blocked)"),
    "--dry-run": N_("auto: say what would be switched, change nothing"),
    "--interval": N_("auto: seconds between checks (default 60); tui, watch: seconds between readings (default 30)"),
    "--auto": N_("tui, watch: switch by itself at each account's threshold, like `kswap auto`"),
    "--cooldown": N_("auto: seconds to wait after a switch before another (default 300)"),
    "--threshold": N_("auto: percent of credit used that triggers a switch (40-99.9; default per account, then config)"),
}


def _flag_help(flag: str) -> str:
    return _(_FLAG_HELP[flag]) if flag in _FLAG_HELP else _("see the commands below")


def split_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """`kswap [--debug] run [ACCOUNT] -- ARGS` (and `exec -- ARGS`): what follows the first `--` is for kiro-cli, not for kswap."""
    lead = 0
    while lead < len(argv) and argv[lead] in GLOBAL_LEADING_FLAGS:
        lead += 1
    if lead < len(argv) and argv[lead] in PASSTHROUGH_COMMANDS and "--" in argv[lead:]:
        cut = list(argv).index("--", lead)
        return list(argv[:cut]), list(argv[cut + 1:])
    return list(argv), []


def parse(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]]:
    """The parsed arguments and the translated argv; UsageError for anything unusable."""
    own, passthrough = split_passthrough(argv)
    translated = translate(own)
    if translated and translated[0] in NOT_IMPLEMENTED:
        raise UsageError(_("'{command}' is not implemented in this version", command=translated[0]))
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


def config_verb(operands: list[str]) -> str:
    return operands[0] if operands else "list"


RULES: tuple[Rule, ...] = (
    Rule("refresh", "--refresh", "'list'", _only("list")),
    Rule("usable_first", "--usable-first", "'list'", _only("list")),
    Rule("json", "--json", N_("list, status, switch, auto, config list/get, encryption status and ide list/status/switch"),
         lambda c, o: c in ("list", "status", "switch", "auto", "ide") or (c == "config" and config_verb(o) in ("list", "get"))
         or (c == "encryption" and o[:1] == ["status"])),
    Rule("strategy", "--strategy", N_("'switch' without an account, 'auto' and 'exec'"), lambda c, o: (c == "switch" and not o) or c in ("auto", "exec")),
    Rule("once", "--once", "'auto'", _only("auto")),
    Rule("dry_run", "--dry-run", "'auto'", _only("auto")),
    Rule("interval", "--interval", N_("auto, tui and watch"), _only("auto", "tui", "watch")),
    Rule("with_auto", "--auto", N_("'tui' and 'watch'"), _only("tui", "watch")),
    Rule("cooldown", "--cooldown", "'auto'", _only("auto")),
    Rule("threshold", "--threshold", "'auto'", _only("auto")),
    Rule("force", "--force", N_("'import', 'switch ACCOUNT' and 'ide switch'"), lambda c, o: c in ("import", "ide") or (c == "switch" and bool(o))),
    Rule("require_idle", "--require-idle", "'switch'", _only("switch")),
    Rule("yes", "--yes", N_("add, remove, purge, ide add and ide remove"), _only("add", "remove", "purge", "ide")),
    Rule("force_active", "--force-active", N_("'remove' and 'ide remove'"), _only("remove", "ide")),
    Rule("slot", "--slot", N_("'add' and 'ide add'"), _only("add", "ide")),
    Rule("alias", "--alias", N_("add, login and ide add"), _only("add", "login", "ide")),
    Rule("account", "--account", "'export'", _only("export")),
    Rule("print_secrets", "--print-secrets", "'export'", _only("export")),
    Rule("full", "--full", "'export'", _only("export")),
    Rule("encrypt", "--encrypt", "'export'", _only("export")),
    Rule("prune_unclaimed", "--prune-unclaimed", "'import'", _only("import")),
    Rule("with_settings", "--with-settings", "'import'", _only("import")),
    Rule("unset", "--unset", N_("alias, priority and threshold"), _only("alias", "priority", "threshold")),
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
    "purge": (0, 0, ""), "upgrade": (0, 0, ""), "auto": (0, 0, ""), "encryption": (1, 1, "VERB"),
    "tui": (0, 0, ""), "watch": (0, 0, ""), "ide": (1, 2, "VERB"),
    "run": (0, 1, "ACCOUNT"), "exec": (0, 0, ""), "completion": (1, 1, "SHELL"), "map": (0, 2, "ACCOUNT"), "unmap": (0, 1, "PATH"), "help": (0, 99, ""),
}
NON_EMPTY = ("remove", "disable", "enable", "switch", "export", "import", "run", "map")
CONFIG_OPERANDS = {"list": 0, "path": 0, "get": 1, "unset": 1, "set": 2}


def _is_set(value: object) -> bool:
    return value is not None and value is not False


def _check_operands(command: str, operands: list[str]) -> None:
    low, high, name = OPERANDS[command]
    if len(operands) < low:
        if low == 1:
            raise UsageError(_("'{command}' requires 1 argument", command=command))
        raise UsageError(_("'{command}' requires {count} arguments", command=command, count=low))
    if len(operands) > high:
        if high == 1:
            raise UsageError(_("'{command}' takes at most 1 argument", command=command))
        raise UsageError(_("'{command}' takes at most {count} arguments", command=command, count=high))
    if command in NON_EMPTY and operands and operands[0] == "":
        raise UsageError(_("'{command}' requires a non-empty {name}", command=command, name=name))


def _check_config(operands: list[str]) -> None:
    verb = config_verb(operands)
    if verb not in CONFIG_OPERANDS:
        raise UsageError(_("unknown config action {verb!r}; use list, get, set, unset or path", verb=verb))
    if len(operands[1:]) != CONFIG_OPERANDS[verb]:
        raise UsageError(_("'config {verb}' takes {count} argument(s) after the action", verb=verb, count=CONFIG_OPERANDS[verb]))


def ide_verb(operands: list[str]) -> str:
    """The canonical verb of `kswap ide VERB ...` (`ls` and `rm` are spellings of list and remove)."""
    return IDE_ALIASES.get(operands[0], operands[0]) if operands else ""


def _check_ide(args: argparse.Namespace) -> None:
    verb = ide_verb(args.operands)
    if verb not in IDE_ARGUMENTS:
        raise UsageError(_("unknown ide command {command!r}; use list, status, add, switch or remove", command=args.operands[0]))
    low, high = IDE_ARGUMENTS[verb]
    given = len(args.operands) - 1
    if not low <= given <= high:
        if high == 0:
            raise UsageError(_("'ide {verb}' takes no argument", verb=verb))
        if low:
            raise UsageError(_("'ide {verb}' takes an ACCOUNT", verb=verb))
        raise UsageError(_("'ide {verb}' takes an optional ACCOUNT", verb=verb))
    if given and args.operands[1] == "":
        raise UsageError(_("'ide {verb}' requires a non-empty ACCOUNT", verb=verb))
    for dest, verbs in IDE_FLAG_VERBS.items():
        if _is_set(getattr(args, dest)) and verb not in verbs:
            flag = next(rule.flag for rule in RULES if rule.dest == dest)
            raise UsageError(_("{flag} only applies to ide {verbs}", flag=flag, verbs=", ide ".join(verbs)))


def _check_command_specifics(args: argparse.Namespace) -> None:
    command, operands = args.command, args.operands
    if command == "ide":
        _check_ide(args)
    if command == "encryption" and operands[0] not in ENCRYPTION_VERBS:
        raise UsageError(_("unknown encryption command {command!r}; use {verbs}", command=operands[0], verbs=", ".join(ENCRYPTION_VERBS)))
    if command == "completion" and operands[0] not in (*COMPLETION_SHELLS, COMPLETION_ACCOUNTS):
        raise UsageError(_("unknown shell {shell!r}; use one of {shells}", shell=operands[0], shells=", ".join(COMPLETION_SHELLS)))
    if command == "exec" and not args.passthrough:
        raise UsageError(_("'exec' needs the kiro-cli arguments after `--`, for example: kswap exec -- chat "
                           "--no-interactive \"hi\""))
    if command == "config":
        _check_config(operands)
    if command in ("alias", "priority", "threshold") and args.unset and len(operands) != 1:
        raise UsageError(_("'{command} --unset' takes exactly one account", command=command))
    if command == "unclaimed" and args.purge_id == "":
        raise UsageError(_("'unclaimed --purge' requires a non-empty ID"))
    if command == "import" and args.prune_unclaimed and not args.force:
        raise UsageError(_("--prune-unclaimed only applies together with --force"))
    if command == "export" and operands[0] == "-" and not (args.print_secrets or args.encrypt):
        raise UsageError(_("exporting to stdout prints credentials in plain text; add --encrypt, --print-secrets or give a "
                           "file path"))


def validate(args: argparse.Namespace, translated: Sequence[str]) -> None:
    """Raise UsageError for a command or modifier that does not fit (nothing has been touched yet)."""
    for dest, flag in NOT_IMPLEMENTED_FLAGS:
        if _is_set(getattr(args, dest)):
            raise UsageError(_("{flag} is not implemented in this version", flag=flag))
    command = args.command
    if command in NOT_IMPLEMENTED:
        raise UsageError(_("'{command}' is not implemented in this version", command=command))
    if command not in OPERANDS:
        raise UsageError(_("unknown command {command!r}; try '{prog} help'", command=command, prog=PROG))
    if command in FIRST_ARGUMENT_ONLY and translated[0] != command:
        raise UsageError(_("'{command}' must be the first argument (before any option)", command=command))
    for rule in RULES:
        if _is_set(getattr(args, rule.dest)) and not rule.applies(command, args.operands):
            raise UsageError(_("{flag} only applies to {where}", flag=rule.flag, where=_(rule.where)))
    _check_operands(command, args.operands)
    _check_command_specifics(args)
