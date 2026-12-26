"""`kswap completion bash|zsh|fish`: shell completion scripts generated from the parser (UC-17).

The tables (commands, the flags each command accepts, which flags take a value) are read from `cliparse`:
the parser's own options and the cross-flag RULES that say where each one applies. Nothing is written by hand,
so a new flag or command shows up in the scripts by itself. Account names are not baked in: the scripts ask
`kswap completion accounts` while you press TAB, which prints the numbers, aliases and e-mails of the saved
accounts, one per line, reading only sequence.json (no kiro-cli, no lock, no write, and no output on any
error). What is completed: commands (and their aliases), flags, the values of `--strategy`, `--social` and
`--license`, accounts after `--account` and where a command takes one, `config` actions and keys, files for
export, import and map. The legacy spellings (`--switch-to`, ...) are not completed.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from typing import Mapping

from . import settings
from .cliparse import COMPLETION_ACCOUNTS, COMPLETION_SHELLS, ENCRYPTION_VERBS, IDE_ARGUMENTS, OPERANDS, PROG, RULES, SUBCOMMAND_ALIASES, build_parser
from .exceptions import KswapError, ValidationError
from .i18n import _
from .store import Store
from .textsafe import is_safe_word

SHELLS = COMPLETION_SHELLS
ACCOUNTS_VERB = COMPLETION_ACCOUNTS
GLOBAL_FLAGS = ("--debug", "--help", "--version")
FIXED_VALUES: Mapping[str, tuple[str, ...]] = {"--social": ("google", "github"), "--license": ("free", "pro")}
PATH_POSITIONS: Mapping[str, tuple[int, ...]] = {"export": (0,), "import": (0,), "map": (1,), "unmap": (0,)}
CONFIG_ACTIONS = ("list", "get", "set", "unset", "path")
IDE_VERBS = tuple(IDE_ARGUMENTS)  # `kswap ide VERB`: the verbs are completed, the IDE accounts are not
_SAFE_HELP = re.compile(r"[^\w ,.%()/=-]")  # letters of any language are fine in a description; quotes, $, backticks and : are not


@dataclass(frozen=True)
class Flag:
    name: str
    takes_value: bool
    values: tuple[str, ...]  # fixed choices; empty: free text (or accounts for --account)
    help: str


@dataclass(frozen=True)
class Model:
    commands: tuple[str, ...]  # canonical commands and their aliases
    aliases: Mapping[str, str]  # alias -> canonical
    flags: Mapping[str, tuple[Flag, ...]]  # canonical command -> flags it accepts
    account_positions: Mapping[str, tuple[int, ...]]  # command -> operand positions that are accounts
    path_positions: Mapping[str, tuple[int, ...]]
    config_keys: tuple[str, ...]
    strategy_values: tuple[str, ...]


def _applies(rule_applies, command: str) -> bool:
    return any(rule_applies(command, ["x"] * count) for count in range(3))


def _option_flags(parser: argparse.ArgumentParser) -> dict[str, Flag]:
    found: dict[str, Flag] = {}
    for action in parser._actions:  # the parser is ours: its actions are the single source of the flags
        if not action.option_strings or action.help == argparse.SUPPRESS:
            continue
        name = action.option_strings[-1]
        values = tuple(action.choices or FIXED_VALUES.get(name, ()))
        found[name] = Flag(name, action.nargs != 0, values, _SAFE_HELP.sub("", action.help or "").strip()[:70])
    return found


def build_model() -> Model:
    options = _option_flags(build_parser())
    by_dest = {rule.dest: rule for rule in RULES}
    dests = {a.option_strings[-1]: a.dest for a in build_parser()._actions if a.option_strings}
    flags: dict[str, tuple[Flag, ...]] = {}
    for command in OPERANDS:
        chosen = []
        for name, flag in options.items():
            rule = by_dest.get(dests[name])
            if rule is None and name in GLOBAL_FLAGS or rule is not None and _applies(rule.applies, command):
                chosen.append(flag)
        flags[command] = tuple(chosen)
    accounts = {c: (0,) for c, (_, _, name) in OPERANDS.items() if name == "ACCOUNT"}
    accounts["swap"] = (0, 1)
    paths_ = dict(PATH_POSITIONS)
    for alias, target in SUBCOMMAND_ALIASES.items():  # `rm` completes like `remove`
        flags[alias] = flags[target]
        if target in accounts:
            accounts[alias] = accounts[target]
        if target in paths_:
            paths_[alias] = paths_[target]
    return Model(tuple(sorted({*OPERANDS, *SUBCOMMAND_ALIASES})), dict(SUBCOMMAND_ALIASES), flags, accounts,
                 paths_, tuple(settings.KEYS), options["--strategy"].values)


# --- what the scripts ask for while you type ----------------------------------------------------------------


def account_words(store: Store) -> list[str]:
    """Numbers, aliases and e-mails of the saved accounts, one each, in account order. Empty on any problem.

    Only plain words are offered (letters, digits and `@ . _ + -`): the shells treat the list as text, but a
    word that cannot hold a quote, `$`, a backtick or a glob is safe whatever a script does with it."""
    try:
        roster = store.load()
    except (KswapError, OSError):
        return []
    words: list[str] = []
    for number in roster.sequence:
        account = roster.accounts[number]
        for word in (str(number), account.alias, account.email):
            if word and word not in words and is_safe_word(word):
                words.append(word)
    return words


# --- renderers ------------------------------------------------------------------------------------------------


def _bash_case(model: Model) -> str:
    lines = []
    for command in sorted(model.flags):
        lines.append(f'    {command}) flags="{" ".join(dict.fromkeys([*(f.name for f in model.flags[command]), *GLOBAL_FLAGS]))}";;')
    return "\n".join(lines)


def _bash_positions(table: Mapping[str, tuple[int, ...]]) -> str:
    return "\n".join(f"    {command}) case $pos in {'|'.join(map(str, positions))}) return 0;; esac;;" for command, positions in sorted(table.items()))


def render_bash(model: Model) -> str:
    value_flags = " ".join(sorted({f.name for fl in model.flags.values() for f in fl if f.takes_value}))
    fixed = "\n".join(f'    {f.name}) COMPREPLY=($(compgen -W "{" ".join(f.values)}" -- "$cur")); return;;'
                      for f in {f.name: f for fl in model.flags.values() for f in fl if f.values}.values())
    return f'''# bash completion for {PROG} (generated by `{PROG} completion bash`)
# install: eval "$({PROG} completion bash)"   or save it as ~/.local/share/bash-completion/completions/{PROG}
# the words are compared as text, never handed to compgen -W (which would expand `$(...)` inside them)
_{PROG}_reply_accounts() {{
  local word
  while IFS= read -r word; do
    [[ "$word" == "$1"* ]] && COMPREPLY+=("$word")
  done < <({PROG} completion {ACCOUNTS_VERB} 2>/dev/null)
  return 0
}}

_{PROG}_is_account_position() {{
  local cmd="$1" pos="$2"
  case "$cmd" in
{_bash_positions(model.account_positions)}
  esac
  return 1
}}

_{PROG}_is_path_position() {{
  local cmd="$1" pos="$2"
  case "$cmd" in
{_bash_positions(model.path_positions)}
  esac
  return 1
}}

_{PROG}() {{
  local cur="${{COMP_WORDS[COMP_CWORD]}}" prev="" cmd="" pos=0 i word skip=0 flags=""
  COMPREPLY=()
  (( COMP_CWORD > 1 )) && prev="${{COMP_WORDS[COMP_CWORD-1]}}"
  for (( i = 1; i < COMP_CWORD; i++ )); do
    word="${{COMP_WORDS[i]}}"
    if (( skip )); then skip=0; continue; fi
    case "$word" in
      --) break;;
      -*) case " {value_flags} " in *" $word "*) skip=1;; esac;;
      *) if [[ -z "$cmd" ]]; then cmd="$word"; else pos=$((pos + 1)); fi;;
    esac
  done
  case "$prev" in
    --account) _{PROG}_reply_accounts "$cur"; return;;
{fixed}
  esac
  if [[ -z "$cmd" ]]; then
    COMPREPLY=($(compgen -W "{" ".join(model.commands)} {" ".join(GLOBAL_FLAGS)}" -- "$cur"))
    return
  fi
  case "$cmd" in
{_bash_case(model)}
    *) flags="{" ".join(GLOBAL_FLAGS)}";;
  esac
  if [[ "$cur" == -* ]]; then
    COMPREPLY=($(compgen -W "$flags" -- "$cur"))
  elif [[ "$cmd" == config ]]; then
    case $pos in
      0) COMPREPLY=($(compgen -W "{" ".join(CONFIG_ACTIONS)}" -- "$cur"));;
      1) COMPREPLY=($(compgen -W "{" ".join(model.config_keys)}" -- "$cur"));;
    esac
  elif [[ "$cmd" == completion ]]; then
    COMPREPLY=($(compgen -W "{" ".join(SHELLS)}" -- "$cur"))
  elif [[ "$cmd" == ide ]]; then
    (( pos == 0 )) && COMPREPLY=($(compgen -W "{" ".join(IDE_VERBS)}" -- "$cur"))
  elif [[ "$cmd" == encryption ]]; then
    (( pos == 0 )) && COMPREPLY=($(compgen -W "{" ".join(ENCRYPTION_VERBS)}" -- "$cur"))
  elif _{PROG}_is_account_position "$cmd" "$pos"; then
    _{PROG}_reply_accounts "$cur"
  elif _{PROG}_is_path_position "$cmd" "$pos"; then
    compopt -o filenames 2>/dev/null
    COMPREPLY=($(compgen -f -- "$cur"))
  fi
}}
complete -F _{PROG} {PROG}
complete -F _{PROG} kiro-swap
'''


def _zsh_spec(flag: Flag) -> str:
    text = f"[{flag.help}]" if flag.help else ""
    if not flag.takes_value:
        return f"'{flag.name}{text}'"
    if flag.values:
        return f"'{flag.name}{text}:{flag.name.lstrip('-')}:({' '.join(flag.values)})'"
    if flag.name == "--account":
        return f"'{flag.name}{text}:account:_{PROG}_accounts'"
    return f"'{flag.name}{text}:{flag.name.lstrip('-')}:'"


def _zsh_command(model: Model, command: str) -> str:
    specs = [_zsh_spec(flag) for flag in model.flags[command]] + [f"'{flag}[{flag[2:]}]'" for flag in GLOBAL_FLAGS]
    positions = []
    for index in model.account_positions.get(command, ()):
        positions.append(f"'{index + 1}:account:_{PROG}_accounts'")
    for index in model.path_positions.get(command, ()):
        positions.append(f"'{index + 1}:file:_files'")
    if command == "config":
        positions += [f"'1:action:({' '.join(CONFIG_ACTIONS)})'", f"'2:key:({' '.join(model.config_keys)})'"]
    if command == "completion":
        positions.append(f"'1:shell:({' '.join(SHELLS)})'")
    if command == "ide":
        positions.append(f"'1:verb:({' '.join(IDE_VERBS)})'")
    if command == "encryption":
        positions.append(f"'1:verb:({' '.join(ENCRYPTION_VERBS)})'")
    body = " \\\n          ".join([*specs, *positions])
    return f"    {command}) _arguments {body};;"


def render_zsh(model: Model) -> str:
    cases = "\n".join(_zsh_command(model, command) for command in sorted(model.flags))
    return f'''#compdef {PROG} kiro-swap
# zsh completion for {PROG} (generated by `{PROG} completion zsh`)
# install: save it as _{PROG} in a directory of $fpath, or: eval "$({PROG} completion zsh)"

_{PROG}_accounts() {{
  local -a accounts
  accounts=(${{(f)"$({PROG} completion {ACCOUNTS_VERB} 2>/dev/null)"}})
  compadd -a accounts
}}

_{PROG}() {{
  local -a commands
  commands=({" ".join(model.commands)})
  local state
  _arguments -C '1: :->command' '*:: :->args' && return
  case $state in
    command) _describe -t commands 'command' commands; compadd -- {" ".join(GLOBAL_FLAGS)};;
    args)
      case ${{words[1]}} in
{cases}
      esac;;
  esac
}}

if [[ "${{funcstack[1]}}" == "_{PROG}" ]]; then
  _{PROG} "$@"
else
  compdef _{PROG} {PROG} kiro-swap
fi
'''


def _fish_flag(command: str, flag: Flag) -> str:
    long = flag.name.lstrip("-")
    parts = [f"complete -c {PROG} -n '__fish_seen_subcommand_from {command}' -l {long}"]
    if flag.takes_value:
        if flag.values:
            parts.append(f"-x -a '{' '.join(flag.values)}'")
        elif flag.name == "--account":
            parts.append(f"-x -a '({PROG} completion {ACCOUNTS_VERB} 2>/dev/null)'")
        else:
            parts.append("-r")
    if flag.help:
        parts.append(f"-d '{flag.help}'")
    return " ".join(parts)


def render_fish(model: Model) -> str:
    lines = [f"# fish completion for {PROG} (generated by `{PROG} completion fish`)",
             f"# install: {PROG} completion fish | source   or save it as ~/.config/fish/completions/{PROG}.fish",
             f"complete -c {PROG} -f",
             f"complete -c {PROG} -n '__fish_use_subcommand' -a '{' '.join(model.commands)}'"]
    lines += [f"complete -c {PROG} -n '__fish_use_subcommand' -l {flag[2:]}" for flag in GLOBAL_FLAGS]
    for command in sorted(model.flags):
        lines += [_fish_flag(command, flag) for flag in model.flags[command]]
        if command in model.account_positions:
            lines.append(f"complete -c {PROG} -n '__fish_seen_subcommand_from {command}' -a '({PROG} completion {ACCOUNTS_VERB} 2>/dev/null)'")
        if command in model.path_positions:
            lines.append(f"complete -c {PROG} -n '__fish_seen_subcommand_from {command}' -F")
    lines.append(f"complete -c {PROG} -n '__fish_seen_subcommand_from config' -a '{' '.join(CONFIG_ACTIONS)} {' '.join(model.config_keys)}'")
    lines.append(f"complete -c {PROG} -n '__fish_seen_subcommand_from completion' -a '{' '.join(SHELLS)}'")
    lines.append(f"complete -c {PROG} -n '__fish_seen_subcommand_from ide' -a '{' '.join(IDE_VERBS)}'")
    lines.append(f"complete -c {PROG} -n '__fish_seen_subcommand_from encryption' -a '{' '.join(ENCRYPTION_VERBS)}'")
    return "\n".join(lines) + "\n"


RENDERERS = {"bash": render_bash, "zsh": render_zsh, "fish": render_fish}


def script(shell: str) -> str:
    """The completion script for `shell`."""
    if shell not in RENDERERS:
        raise ValidationError(_("unknown shell {shell!r}; use one of {shells}", shell=shell, shells=", ".join(SHELLS)))
    return RENDERERS[shell](build_model())
