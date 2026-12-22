# kiro-swap (`kswap`)

**English** · [Português](README.pt-BR.md)

Switch between your **personal and corporate** [kiro-cli](https://kiro.dev/cli/) accounts from the command line, with one command and no browser.

`kswap` keeps the logins of several kiro-cli accounts and swaps the active one on demand. Other tools (Claude Code, Claude Desktop, scripts, an IDE) can keep using `kiro-cli` while already logged in; when one account runs out of credits you run `kswap switch` and the next call spends the credits of another account.

It is inspired by [**cswap**](https://github.com/realiti4/claude-swap) (claude-swap), the account switcher for Claude Code: `kswap` follows its command names and flags, applied to kiro-cli. It also draws on [Jahir575/kiro-swap](https://github.com/Jahir575/kiro-swap) and [jjshoe/kiro-account-switcher](https://github.com/jjshoe/kiro-account-switcher) for what they learned about where kiro-cli stores its login. No code was copied from any of them.

> **Status: alpha (0.1.0.dev0).** Phase 1 is done and was tested with real AWS IAM Identity Center accounts on Linux. See [Limitations](#limitations) and the [to-do list](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## How it works

kiro-cli keeps its login in a SQLite file (`~/.local/share/kiro-cli/data.sqlite3`). `kswap` saves a copy of the account rows of each login and, when you switch, replaces **only those rows**, inside one transaction, and reads them back before committing. The live login is written back to its own slot first (kiro-cli refreshes tokens by itself, so otherwise you would lose the new one). If the live login belongs to no saved account, it is parked in `kswap unclaimed` instead of being overwritten silently. There is no shim, no `KIRO_API_KEY` and no symlinked database.

## Requirements

- Linux, Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/) (or pipx).
- kiro-cli installed and on your `PATH` (tested with 3.13.0).
- See [Platforms](#platforms) for macOS and Windows.

## Install

```bash
uv tool install git+https://github.com/lacerdaguilherme/kiro-swap
kswap --version
```

`kswap` and `kiro-swap` are the same command. With pipx: `pipx install git+https://github.com/lacerdaguilherme/kiro-swap`. To update: `kswap upgrade`.

## Quick start

1. **Register the account you are logged in with.** Log in the normal way, then save it:

   ```bash
   kiro-cli login
   kswap add --alias work
   ```

2. **Add the other accounts** without touching the live login. `kswap login` runs kiro-cli in a temporary profile and saves the result:

   ```bash
   kswap login --identity-provider https://YOUR-ORG.awsapps.com/start --region us-east-2 --alias personal
   ```

   > Your browser reuses the AWS session that is already open, so it may log into the same user again. Add `--use-device-flow`, open the URL kiro-cli gives you in a **private window or another browser profile**, and sign in as the other user. Do one login at a time.

3. **List and switch:**

   ```bash
   kswap list                     # accounts, credits and which one is active
   kswap switch personal          # by alias, number or e-mail
   kswap switch                   # rotate to the next account
   kswap switch --strategy best   # the account with the most credits left
   kswap status                   # the live login, its account and kiro-cli facts
   ```

   The credits of an account that is not active show as `stale` (the last reading). They refresh while the account is active (`kswap list --refresh`).

## Ways to use it

**By hand.** `kswap list`, `kswap switch N`. Rename an alias any time with `kswap alias N new-name`.

**From scripts and agents.** Add `--json` to `list`, `status` and `switch`. The output has `schemaVersion: 1`; errors look like `{"schemaVersion":1,"error":{"type":"...","message":"..."}}`. Exit codes: `0` ok (no-ops included, with `switched:false` and a `reason`), `1` error, `2` bad usage, `130` Ctrl-C.

**When credits run out.** On kiro-cli 3.13.0, `kiro-cli chat --no-interactive` on an exhausted account exits with code `1` and prints `You've reached your monthly usage limit ... UsageLimitReachedError`. Today you react to that yourself; `kswap run` and `kswap auto` (phase 2) will do it for you.

```bash
# switch to the account with the most credits left, then call kiro-cli again
kswap switch --strategy best --json
```

**Move accounts to another machine.** `kswap export file.json` and `kswap import file.json` (credentials in plain text, mode 0600; `export -` needs `--print-secrets`).

### Commands

| Command | What it does |
|---|---|
| `list` (`ls`) | Accounts, credits, active one. `--refresh` reads credits now; `--usable-first` reorders |
| `status` | Live login, owning account, kiro-cli facts |
| `switch [ACCOUNT]` | Switch the login. No account: rotate, or `--strategy best\|next-available`. `--require-idle` refuses while kiro-cli runs; `--force` skips the write-back of the live login |
| `add` | Save the live login as an account (running it again refreshes it, keeping alias and priority) |
| `login [ACCOUNT]` | Log in through kiro-cli without touching the live login (`--identity-provider`, `--region`, `--license`, `--social`, `--use-device-flow`, `--alias`) |
| `remove` (`rm`) | Delete an account and its saved login (`--yes`; the active one needs `--force-active`) |
| `disable` / `enable` | Take an account out of, or back into, the rotation |
| `alias`, `priority` | Alias (lowercase, not numeric) and priority 0-1000 |
| `swap A B`, `move ACCOUNT N` | Renumber accounts |
| `config` | `list`, `get`, `set`, `unset`, `path` for `usage.cacheSeconds`, `strategy.default`, `backups.keep` |
| `export` / `import` | Move accounts between machines |
| `unclaimed` | Logins that no account owned when they were replaced (`--purge ID`) |
| `purge` | Delete everything kswap stores (the kiro-cli login stays) |
| `upgrade` | Upgrade with the tool that installed it |

`ACCOUNT` is a number, an alias or an e-mail. The cswap spellings `--list`, `--status`, `--switch`, `--switch-to N`, `--add-account`, `--login` and `--remove-account N` also work.

kswap keeps its data in `~/.local/share/kiro-swap/` (override with `KSWAP_HOME`): `sequence.json`, `credentials/`, `backups/`, `cache/`.

## Platforms

| Platform | Status |
|---|---|
| **Linux** | Supported. Developed and tested on Ubuntu with Python 3.12 and kiro-cli 3.13.0. |
| **macOS** | **Not tested.** kswap assumes kiro-cli keeps its data in `~/.local/share/kiro-cli`; whether that holds on macOS was not checked. It also reads `/proc` to find a running kiro-cli, and macOS has none, so that warning would not work. |
| **Windows** | **Does not run.** The code imports `fcntl` and uses `os.geteuid`, `signal.SIGHUP`, `O_NOFOLLOW` and `/proc`, which are Unix-only. A port is on the [to-do list](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do). |
| **WSL** | Runs as Linux, but only sees a kiro-cli installed **inside** WSL, not one installed on Windows. Not tested. |

## Development

```bash
git clone https://github.com/lacerdaguilherme/kiro-swap
cd kiro-swap

uv run --python 3.12 --with pytest --with pytest-cov pytest --cov=src/kiro_swap -q   # run the tests
uv run --python 3.12 kswap --help                                                     # run from source
uv tool install --editable .                                                          # kswap on your PATH, from this folder
```

There are no runtime dependencies (Python standard library only). The build tool is hatchling. Layout: `src/kiro_swap/` (one module per concern: `kirodb` reads and replaces the account rows, `switcher` and `accounts` hold the logic, `cli` is the parser) and `tests/`.

**The tests never touch your real login.** They point `HOME`, `XDG_DATA_HOME` and `KSWAP_HOME` at a temporary directory and use a fake kiro-cli (`KSWAP_KIRO_CLI`). When you try something by hand, do the same:

```bash
export KSWAP_HOME=$(mktemp -d) XDG_DATA_HOME=$(mktemp -d) KSWAP_KIRO_CLI=/path/to/fake-kiro-cli
```

Pull requests are welcome. Write a test that fails first, keep the suite green, and never put a real token, e-mail or SSO start URL in code, tests or commit messages.

## Security

- Saved logins are plain text (files 0600, directories 0700), like kiro-cli's own database. There is no encryption yet.
- **`backups/` holds copies of kiro-cli's whole database**, not only the login: tokens (including those of accounts you later removed) and conversation history. It keeps at least the last 5 (`backups.keep`). Treat it like a credential; `kswap purge` deletes it.
- kswap never prints a token, refresh token or client secret, not even with `--debug`.
- If kiro-cli's `data.sqlite3` is a symlink, kswap reads it but refuses to write, and tells you how to make it a regular file.
- kswap refuses to run as root outside a container (`KSWAP_ALLOW_ROOT=1` overrides).

## Limitations

- Tested with AWS IAM Identity Center accounts. Google, GitHub and external-IdP logins have a weaker ownership proof and were not tested.
- Switching does not restart a running kiro-cli. Whether a running `kiro-cli acp` re-reads the token after a switch was not measured; `kswap switch` warns with the PIDs.
- A power loss between saving a slot and saving `sequence.json`, when the login fingerprint changes, leaves them disagreeing (nothing is lost; the error tells you to run `kswap add` or `kswap login N`).
- Not implemented yet: `auto`, `threshold`, `run`, `map`, `unmap`, `tui`, `watch`, `export --full`, `import -`. Kiro IDE and Kiro Crew support are planned. Full list: [to-do](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## License

[MIT](LICENSE).
