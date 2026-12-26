"""The `kswap` command line grammar: legacy spellings, the parser, the cross-flag rules and the validation.

The contract is the cswap's (cswap-spec.md section 1): a subcommand is the first argument, legacy flag
spellings (`--switch-to`, `--list`, ...) are translated to it, and a table of rules rejects a modifier that
does not belong to the command. Nothing here runs a command: `cli` dispatches.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from typing import Callable, Sequence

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
  tui [--interval S] [--auto]
                             a terminal dashboard (the same as `kswap` alone on a terminal): up/down or j/k move,
                             Enter switches, r reads again, d disables or enables, a turns auto on or off, w opens
                             the watch, q quits; --auto starts with auto on (needs Python's curses module)
  watch [--interval S] [--auto]
                             a live, read-only panel of the accounts and their credits (r reads now, q quits);
                             --auto also lets it switch, like `kswap auto` (default interval 30 s)
  run [ACCOUNT] [-- ARGS]    EXPERIMENTAL: run kiro-cli as ACCOUNT in this process only (the login stays as it is);
                             without ACCOUNT, the one mapped to this directory
  exec -- ARGS              run kiro-cli on the live login; when it fails for lack of credit (UsageLimitReachedError),
                             switch with --strategy best|next-available and run ARGS again, once per account left
                             (non-interactive use: stderr is passed through; --resume is never added)
  completion bash|zsh|fish   print a shell completion script (eval "$(kswap completion bash)")
  map [ACCOUNT [PATH]]       map a directory (default: this one) to an account for `run`; no argument lists them
  unmap [PATH]               drop the mapping of a directory (default: this one)
  ide list|status|add|switch|remove [ACCOUNT]
                             EXPERIMENTAL: the Kiro IDE accounts, with numbers and aliases of their own
                             (ide add [--alias NAME] [--slot N] saves the IDE login; ide switch [ACCOUNT] [--force]
                             changes it; ide remove ACCOUNT [--yes] [--force-active]; list, status and switch take --json)
  swap A B                   exchange the numbers of two accounts
  move ACCOUNT SLOT          give an account another number
  config [list|get KEY|set KEY VALUE|unset KEY|path]
  encryption enable|disable|status
                             OPTIONAL encryption at rest of the saved logins (needs kiro-swap[encryption] and a passphrase
                             in KSWAP_PASSPHRASE or the keyring); status takes --json; off by default
  export PATH | import PATH  move accounts between machines (export '-' = stdout, needs --print-secrets;
                             export --full adds settings, credit readings and the active number;
                             export --encrypt seals the file with KSWAP_PASSPHRASE or the keyring (import opens it);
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
    "--print-secrets", "--unset", "--use-device-flow", "--once", "--dry-run", "--prune-unclaimed", "--full", "--encrypt",
)  # (--auto is added apart: its dest is `with_auto`, `auto` being a command)
_VALUES = ("--alias", "--account", "--identity-provider", "--region", "--license", "--social",
           "--interval", "--cooldown", "--threshold")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROG, usage=f"{PROG} [--debug] COMMAND [ARGS] [OPTIONS]", epilog=_HELP_COMMANDS,
                     formatter_class=argparse.RawDescriptionHelpFormatter, add_help=False, allow_abbrev=False, **_PLAIN_HELP)
    parser.add_argument("command", nargs="?", help=argparse.SUPPRESS)
    parser.add_argument("operands", nargs="*", help=argparse.SUPPRESS)
    parser.add_argument("-h", "--help", action="store_true", help="show this help")
    parser.add_argument("--version", action="store_true", help="print the version")
    for flag in _BOOLEANS:
        parser.add_argument(flag, action="store_true", help=_FLAG_HELP.get(flag, "see the commands below"))
    for flag in _VALUES:
        parser.add_argument(flag, help=_FLAG_HELP.get(flag, "see the commands below"))
    parser.add_argument("--auto", dest="with_auto", action="store_true", help=_FLAG_HELP["--auto"])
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
    "--encrypt": "export: seal the file with the passphrase (KSWAP_PASSPHRASE or the keyring); stdout then needs no --print-secrets",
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
    "--interval": "auto: seconds between checks (default 60); tui, watch: seconds between readings (default 30)",
    "--auto": "tui, watch: switch by itself at each account's threshold, like `kswap auto`",
    "--cooldown": "auto: seconds to wait after a switch before another (default 300)",
    "--threshold": "auto: percent of credit used that triggers a switch (40-99.9; default per account, then config)",
}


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


def config_verb(operands: list[str]) -> str:
    return operands[0] if operands else "list"


RULES: tuple[Rule, ...] = (
    Rule("refresh", "--refresh", "'list'", _only("list")),
    Rule("usable_first", "--usable-first", "'list'", _only("list")),
    Rule("json", "--json", "list, status, switch, auto, config list/get, encryption status and ide list/status/switch",
         lambda c, o: c in ("list", "status", "switch", "auto", "ide") or (c == "config" and config_verb(o) in ("list", "get"))
         or (c == "encryption" and o[:1] == ["status"])),
    Rule("strategy", "--strategy", "'switch' without an account, 'auto' and 'exec'", lambda c, o: (c == "switch" and not o) or c in ("auto", "exec")),
    Rule("once", "--once", "'auto'", _only("auto")),
    Rule("dry_run", "--dry-run", "'auto'", _only("auto")),
    Rule("interval", "--interval", "auto, tui and watch", _only("auto", "tui", "watch")),
    Rule("with_auto", "--auto", "'tui' and 'watch'", _only("tui", "watch")),
    Rule("cooldown", "--cooldown", "'auto'", _only("auto")),
    Rule("threshold", "--threshold", "'auto'", _only("auto")),
    Rule("force", "--force", "'import', 'switch ACCOUNT' and 'ide switch'", lambda c, o: c in ("import", "ide") or (c == "switch" and bool(o))),
    Rule("require_idle", "--require-idle", "'switch'", _only("switch")),
    Rule("yes", "--yes", "add, remove, purge, ide add and ide remove", _only("add", "remove", "purge", "ide")),
    Rule("force_active", "--force-active", "'remove' and 'ide remove'", _only("remove", "ide")),
    Rule("slot", "--slot", "'add' and 'ide add'", _only("add", "ide")),
    Rule("alias", "--alias", "add, login and ide add", _only("add", "login", "ide")),
    Rule("account", "--account", "'export'", _only("export")),
    Rule("print_secrets", "--print-secrets", "'export'", _only("export")),
    Rule("full", "--full", "'export'", _only("export")),
    Rule("encrypt", "--encrypt", "'export'", _only("export")),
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
        raise UsageError(f"'{command}' requires {low} argument{'s' if low != 1 else ''}")
    if len(operands) > high:
        raise UsageError(f"'{command}' takes at most {high} argument{'s' if high != 1 else ''}")
    if command in NON_EMPTY and operands and operands[0] == "":
        raise UsageError(f"'{command}' requires a non-empty {name}")


def _check_config(operands: list[str]) -> None:
    verb = config_verb(operands)
    if verb not in CONFIG_OPERANDS:
        raise UsageError(f"unknown config action {verb!r}; use list, get, set, unset or path")
    if len(operands[1:]) != CONFIG_OPERANDS[verb]:
        raise UsageError(f"'config {verb}' takes {CONFIG_OPERANDS[verb]} argument(s) after the action")


def ide_verb(operands: list[str]) -> str:
    """The canonical verb of `kswap ide VERB ...` (`ls` and `rm` are spellings of list and remove)."""
    return IDE_ALIASES.get(operands[0], operands[0]) if operands else ""


def _check_ide(args: argparse.Namespace) -> None:
    verb = ide_verb(args.operands)
    if verb not in IDE_ARGUMENTS:
        raise UsageError(f"unknown ide command {args.operands[0]!r}; use list, status, add, switch or remove")
    low, high = IDE_ARGUMENTS[verb]
    given = len(args.operands) - 1
    if not low <= given <= high:
        raise UsageError(f"'ide {verb}' takes {'no argument' if high == 0 else 'an ACCOUNT' if low else 'an optional ACCOUNT'}")
    if given and args.operands[1] == "":
        raise UsageError(f"'ide {verb}' requires a non-empty ACCOUNT")
    for dest, verbs in IDE_FLAG_VERBS.items():
        if _is_set(getattr(args, dest)) and verb not in verbs:
            flag = next(rule.flag for rule in RULES if rule.dest == dest)
            raise UsageError(f"{flag} only applies to ide {', ide '.join(verbs)}")


def _check_command_specifics(args: argparse.Namespace) -> None:
    command, operands = args.command, args.operands
    if command == "ide":
        _check_ide(args)
    if command == "encryption" and operands[0] not in ENCRYPTION_VERBS:
        raise UsageError(f"unknown encryption command {operands[0]!r}; use {', '.join(ENCRYPTION_VERBS)}")
    if command == "completion" and operands[0] not in (*COMPLETION_SHELLS, COMPLETION_ACCOUNTS):
        raise UsageError(f"unknown shell {operands[0]!r}; use one of {', '.join(COMPLETION_SHELLS)}")
    if command == "exec" and not args.passthrough:
        raise UsageError("'exec' needs the kiro-cli arguments after `--`, for example: kswap exec -- chat --no-interactive \"hi\"")
    if command == "config":
        _check_config(operands)
    if command in ("alias", "priority", "threshold") and args.unset and len(operands) != 1:
        raise UsageError(f"'{command} --unset' takes exactly one account")
    if command == "unclaimed" and args.purge_id == "":
        raise UsageError("'unclaimed --purge' requires a non-empty ID")
    if command == "import" and args.prune_unclaimed and not args.force:
        raise UsageError("--prune-unclaimed only applies together with --force")
    if command == "export" and operands[0] == "-" and not (args.print_secrets or args.encrypt):
        raise UsageError("exporting to stdout prints credentials in plain text; add --encrypt, --print-secrets or give a file path")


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
