# kiro-swap (`kswap`)

**English** · [Português](https://github.com/lacerdaguilherme/kiro-swap/blob/main/README.pt-BR.md)

Switch between your **personal and corporate** [kiro-cli](https://kiro.dev/cli/) accounts from the command line, with one command and no browser.

`kswap` keeps the logins of several kiro-cli accounts and swaps the active one on demand. Other tools (Claude Code, Claude Desktop, scripts, an IDE) can keep using `kiro-cli` while already logged in; when one account runs out of credits you run `kswap switch` and the next call spends the credits of another account.

It is inspired by [**cswap**](https://github.com/realiti4/claude-swap) (claude-swap), the account switcher for Claude Code: `kswap` follows its command names and flags, applied to kiro-cli. It also draws on [Jahir575/kiro-swap](https://github.com/Jahir575/kiro-swap) and [jjshoe/kiro-account-switcher](https://github.com/jjshoe/kiro-account-switcher) for what they learned about where kiro-cli stores its login. No code was copied from any of them.

> **Status: alpha (0.3.0).** Phase 1 (switching) was tested with real AWS IAM Identity Center accounts on Linux. Phase 2 adds `threshold`, `auto`, and the experimental `run`/`map`/`unmap`: it is covered by automated tests with a fake kiro-cli, and what could not be proven without a real account is marked **[to be measured]** ("to be measured") in [Experimental](#experimental-run-map-and-unmap). 0.3.0 adds `exec`, `tui`/`watch`, shell completion, optional encryption at rest, the experimental Kiro IDE commands and a pt_BR translation. See [Limitations](#limitations) and the [to-do list](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## How it works

kiro-cli keeps its login in a SQLite file (`~/.local/share/kiro-cli/data.sqlite3`). `kswap` saves a copy of the account rows of each login and, when you switch, replaces **only those rows**, inside one transaction, and reads them back before committing. The live login is written back to its own slot first (kiro-cli refreshes tokens by itself, so otherwise you would lose the new one). If the live login belongs to no saved account, it is parked in `kswap unclaimed` instead of being overwritten silently. There is no shim, no `KIRO_API_KEY` and no symlinked database.

## Requirements

- Linux (x86_64 or arm64; glibc or musl), Python 3.10 or newer, and [uv](https://docs.astral.sh/uv/) (or pipx). The package is pure Python and has no dependencies, so one wheel serves every architecture.
- kiro-cli installed and on your `PATH`. Tested with real accounts on 3.13.0; for 3.14.0 the database keys it uses were compared with a list of the ones observed there (`kirocli:odic:token`, `kirocli:odic:device-registration`, `auth.idc.*`, `api.codewhisperer.profile`; `telemetry-*` and `v3Launch.existingUser` are never touched), but a whole login and switch on 3.14.0 was not run. kswap compares no version number.
- See [Platforms](#platforms) for macOS and Windows.

## Install

```bash
uv tool install kiro-swap
kswap --version
```

`kswap` and `kiro-swap` are the same command. With pipx: `pipx install kiro-swap`. To update: `kswap upgrade`. For the unreleased `main` branch: `uv tool install git+https://github.com/lacerdaguilherme/kiro-swap`.

### Shell completion

```bash
eval "$(kswap completion bash)"     # bash: add it to ~/.bashrc
eval "$(kswap completion zsh)"      # zsh: add it to ~/.zshrc (after compinit)
kswap completion fish | source      # fish: or save it as ~/.config/fish/completions/kswap.fish
```

The scripts are generated from the command line parser, so they always match this version. They complete commands, flags, the values of `--strategy`, `--social` and `--license`, `config` actions and keys, files for `export`, `import` and `map`, and **accounts** (numbers, aliases and e-mails) wherever a command takes one: the script asks `kswap completion accounts`, which only reads `sequence.json`. The bash script is tested against a real bash; the zsh and fish ones are checked for structure only (see [Limitations](#limitations)).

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

**From scripts and agents.** Add `--json` to `list`, `status`, `switch` and `auto`. The output has `schemaVersion: 1`; errors look like `{"schemaVersion":1,"error":{"type":"...","message":"..."}}`. Exit codes: `0` ok (no-ops included, with `switched:false` and a `reason`), `1` error, `2` bad usage, `130` Ctrl-C.

**When credits run out.** On kiro-cli 3.13.0, `kiro-cli chat --no-interactive` on an exhausted account exits with code `1` and prints `You've reached your monthly usage limit ... UsageLimitReachedError`. Let `kswap auto` react to it (below), or do it yourself:

```bash
# switch to the account with the most credits left, then call kiro-cli again
kswap switch --strategy best --json
```

**See and switch from a terminal: `kswap tui` and `kswap watch`.** `kswap` alone on a terminal (stdin and stdout both a TTY) opens `kswap tui`; where the terminal cannot draw the dashboard (`TERM` unset or `dumb`, smaller than 40x8, no `_curses`, no TTY on stdin) it prints the help instead, and with stdout not on a terminal it still answers `no command given`; `kswap tui` itself says what is missing and exits `1`. The `tui` lists every account with its plan, credits, percent used, reset date, alias, threshold (in parentheses when it is the `autoswitch.threshold` setting rather than the account's own) and notes (`disabled`, `exhausted`, `stale`...). Keys: `up`/`down` or `j`/`k` move, `Enter` switches to the account under the cursor, `r` reads the credits again, `d` disables or enables it, `a` turns `auto` on or off, `w` opens the watch (`t` comes back), `q` quits. `kswap watch` is the same table as a live panel that reads the credits again every `--interval` seconds (default 30) and is **read-only**: only `r` and `q` do anything, unless you start it with `--auto`. With `--auto` (or `a` in the `tui`) each reading is preceded by the same check `kswap auto` makes (the account's own threshold, then `autoswitch.threshold`; strategy from `strategy.default`; the same cooldown) and a switch it makes is reported in the message line. Every change goes through the code of the commands: Enter is `switch ACCOUNT` (the file lock, the refusal of an account a `kswap run` holds, the backup), `d` is `disable`/`enable`. It uses Python's `curses` module, so there is nothing to install; if the module is missing, `TERM` is unset or `dumb`, there is no TTY or the terminal is smaller than 40x8, kswap says so in one line and exits `1` (use `list` and `status` there). `Ctrl-C` and SIGTERM put the terminal back and exit `130`. While the terminal is too small to show the table, `Enter`, `d` and `a` do nothing (`r` and `q` still work), so no account changes without being seen.

**Run again on another account: `kswap exec`.** `kswap exec -- chat --no-interactive "..."` runs `kiro-cli` with those arguments on the live login. When it exits with `1` and `UsageLimitReachedError` on stderr, kswap marks that account as exhausted, switches with `--strategy best` (or `next-available`), and runs the **same arguments** again, once per account that is left (an account that refused is not tried twice, so it always ends). stdout and stdin are yours, stderr is passed through as it arrives, and the exit code is the last run's. `--resume` is never added for you: the arguments are repeated as you typed them. It skips an account that a `kswap run` is using, and, like `auto` with an exhausted account, it does not wait for the cooldown (the switch is recorded, so a later `auto` waits from it). It is meant for scripts and `--no-interactive`; for a terminal session use plain `kiro-cli` or `kswap run`. A regular file as standard input goes to the command as it is (nothing is read ahead) and is put back at its starting offset for the retry, so the run as the next account reads the same prompt. A pipe cannot be rewound: `exec` **consumes a piped standard input** (all of it, or the first 64 MiB, and kswap says so) whether or not kiro-cli reads it, and gives it again to every run; if a loop feeds `exec` from a pipe, pass the prompt as an argument or redirect a file instead. A terminal is left to the command.

**Switch by itself: `kswap auto`.** It reads the credits of the **active** account from kiro-cli (never the cache) and switches when the percent **used** reaches the limit, or the account is exhausted. The limit is, in this order: `--threshold PCT`, the account's own `kswap threshold ACCOUNT PCT`, then the setting `autoswitch.threshold` (default 99). A candidate that is itself at or over its own limit is not chosen.

```bash
kswap threshold work 90                 # leave account "work" at 90% used (40-99.9; --unset clears it)
kswap config set autoswitch.threshold 95   # the default for accounts without their own limit
kswap auto --once --dry-run             # look, change nothing
kswap auto                              # a loop: check every 60 s, Ctrl-C or SIGTERM stops it
kswap auto --interval 120 --cooldown 600 --strategy next-available --json
```

`--once` exits `0` when it switched (or, with `--dry-run`, would switch), `1` on an error, `2` when there is nothing to do and `3` when it is blocked (cooldown, no account to go to, a candidate that a `kswap run` is using, or the active account itself being used by a `kswap run`: moving the live login away would change it under that run). A live login that is missing or belongs to no managed account is an error (`1`). After a switch no other one happens for `--cooldown` seconds (default 300; also across `--once` runs), except when the active account is exhausted: kiro-cli refuses it, so waiting would only keep you on a dead account. Ctrl-C or SIGTERM ends the loop with `0`. The `autoswitch.threshold`, `usage.cacheSeconds` and `strategy.default` settings are read once, when `auto` starts (restart it after `kswap config set`); an account's own `kswap threshold` is read at every check. The loop survives a failing check and says so; with `--json` it prints one object per line (`schemaVersion: 1`, fields `at`, `action`, `exitCode`, `reason`, `message`, `from`, `to`, `usedPercent`, `threshold`, `strategy`, `dryRun`, `warnings`). A kiro-cli that is already running keeps what it loaded: `auto` warns with the PIDs, like `switch`.

**Why `--strategy best` works after the cache goes stale.** An account that is not active is never read again, so its reading only gets older. The credit goes back to zero on the reading's `resets_on` date and not before, so `best` and `next-available` keep every reading that was not exhausted (with the credit it showed), keep an exhausted one out until `resets_on` has passed (an exhausted reading with no `resets_on` date is trusted only while it is fresh, then the account counts as unknown), and use an account with no reading only as the last resort. `kswap switch` without an account skips accounts that a `kswap run` is using.

**Move accounts to another machine.** `kswap export file.json` and `kswap import file.json` (credentials in plain text, mode 0600, or sealed with `export --encrypt`; `export -` needs `--print-secrets` or `--encrypt`; `import -` reads the file from standard input: `ssh other kswap export - --print-secrets | kswap import -`). The format is in [docs/formats.md](docs/formats.md).

`export --full` adds what a plain export leaves out and still makes sense on another machine: the settings you have set (`kswap config`), each account's last credit reading, and the active account number (information only). `import` leaves the settings alone unless you add `--with-settings`; then it takes the settings you have not set here (`--force` also overwrites the ones you have), never the `backups.*` ones (a file from someone else must not decide how long your backups live), and a settings problem is found before any account is written or reported as a warning after them and a credit reading when it is newer than the one cached here. It never carries, because they belong to one machine: unclaimed logins, `maps.json`, `kswap run` profiles, backups and the `auto` cooldown.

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
| `threshold [ACCOUNT] [PCT]` | Percent of credit **used** at which `auto` leaves the account (40-99.9). No argument lists them; `--unset` clears one |
| `auto` | Switch away from the active account at its limit: `--once`, `--interval S`, `--threshold PCT`, `--cooldown S`, `--strategy best\|next-available`, `--dry-run`, `--json` |
| `tui`, `watch` | Terminal dashboard (curses): `tui` lists accounts and switches, `watch` is a live read-only panel. `--interval S` (default 30), `--auto`. `kswap` alone on a terminal opens `tui` |
| `completion bash\|zsh\|fish` | Print a shell completion script |
| `exec -- ARGS` | Run kiro-cli on the live login; on `UsageLimitReachedError` switch (`--strategy best\|next-available`) and run the same ARGS again, once per account left |
| `ide list\|status\|add\|switch\|remove` | **Experimental.** The Kiro IDE accounts, a roster of their own: see [Experimental: the Kiro IDE](#experimental-the-kiro-ide-kswap-ide) |
| `run [ACCOUNT] [-- ARGS]` | **Experimental.** Run kiro-cli as that account in this process only |
| `map [ACCOUNT [PATH]]`, `unmap [PATH]` | **Experimental.** Choose the account `run` uses in a directory (no argument: list) |
| `swap A B`, `move ACCOUNT N` | Renumber accounts |
| `config` | `list`, `get`, `set`, `unset`, `path` for `usage.cacheSeconds`, `strategy.default`, `backups.keep`, `backups.mode`, `backups.maxAgeDays`, `autoswitch.threshold`, `ui.language` |
| `encryption enable\|disable\|status` | **Optional** encryption at rest of the saved logins: [see below](#optional-encryption-at-rest) (`status --json`) |
| `export` / `import` | Move accounts between machines. `import --force` keeps a copy of each overwritten login in `unclaimed` (at most 5); it refuses when that would delete older copies, unless you add `--prune-unclaimed`; the settings of a full export are applied only with `--with-settings` |
| `unclaimed` | Logins that no account owned when they were replaced (`--purge ID`) |
| `purge` | Delete everything kswap stores (the kiro-cli login stays); refuses a `KSWAP_HOME` that is not owned by you |
| `upgrade` | Upgrade with the tool that installed it |

`ACCOUNT` is a number, an alias or an e-mail. The cswap spellings `--list`, `--status`, `--switch`, `--switch-to N`, `--add-account`, `--login` and `--remove-account N` also work.

kswap keeps its data in `~/.local/share/kiro-swap/` (override with `KSWAP_HOME`): `sequence.json`, `credentials/`, `backups/`, `cache/`, `profiles/` and `maps.json` (for `run`).

## Language

kswap speaks English and Brazilian Portuguese (`pt_BR`): the help, the tables, the questions, the warnings and the errors. The language is chosen, in this order, by:

1. the `KSWAP_LANG` variable (`en`, `pt_BR` or `auto`);
2. the setting `ui.language` (`auto`, the default, `en` or `pt_BR`): `kswap config set ui.language pt_BR`;
3. the locale: `LC_ALL`, then `LC_MESSAGES`, then `LANG` (`pt_BR.UTF-8`, `pt_PT`, `pt` read as Portuguese; `C`, `POSIX` and any other language as English). A `KSWAP_LANG` (or `ui.language`) that is none of `en`, `pt_BR`, `auto`, `C`, `POSIX` or a `pt`/`en` locale is ignored, as if it were `auto`.

`auto` means "ask the next one". **A script never sees a difference:** the `--json` documents and the exit codes are the same in every language, and with `--json` the messages (the error envelope, and the warnings on stderr) stay in English. In Portuguese a question reads `[s/N]` and takes `s`, `sim`, `y` or `yes`; in English only `y` or `yes` are a yes. The commands, flags, settings and `--json` field names are never translated.

The messages are English texts in the code (`_("...")`, with named placeholders such as `{label}`) and a gettext catalog, `src/kiro_swap/locales/pt_BR/LC_MESSAGES/kswap.po`, with its compiled `.mo` committed next to it (Python's `gettext`, nothing to install). `python tools/compile_messages.py` rebuilds the `.mo` without needing `msgfmt`; `--update` adds the new texts to the `.po` and `--check` lists what is missing. A test fails when the `.mo` is out of date, when a marked text has no translation, or when a translation changes a placeholder. A terminal that cannot show an accent (an ASCII locale) gets `?` in its place instead of an error.

## Optional: encryption at rest

Off by default. It protects the logins kswap keeps (`credentials/`, `unclaimed/`) and the backups kswap makes (`backups/`) against someone who reads your disk or your backups, not against a process running as you that also knows the passphrase.

```bash
uv tool install 'kiro-swap[encryption]'     # or: pipx install 'kiro-swap[encryption]'
export KSWAP_PASSPHRASE='a long passphrase'  # or let kswap keep one in the desktop keyring (see below)
kswap encryption enable
kswap encryption status     # on/off, where the passphrase comes from, how many files are sealed
kswap encryption disable    # opens every file again
```

- **Cipher.** AES-256-GCM (the optional `cryptography` package, imported only when needed); the key is a random data key wrapped by a key derived from your passphrase with scrypt (standard library). Sealed files are one line of JSON; the format is in [docs/formats.md](docs/formats.md).
- **The passphrase never goes on a command line.** kswap reads `KSWAP_PASSPHRASE`, or else the desktop keyring through `secret-tool` (libsecret) when that tool exists. If there is neither when you run `enable` but a keyring is available, kswap makes a random passphrase and keeps it in the keyring (service `kiro-swap`; `secret-tool lookup service kiro-swap account default` shows it). Lose the passphrase and the sealed logins are gone; you can log in again with kiro-cli. kswap never hands `KSWAP_PASSPHRASE` to kiro-cli (or to the upgrade tool) in the environment it starts, and `secret-tool` is looked up only in the absolute entries of `PATH`. A passphrase under 12 characters does not seal a new state or export (what it already sealed still opens), and a new seal derives its key with scrypt N=2**17 (a file may ask for N up to 2**18, 256 MiB, so a hostile export cannot take more).
- **Migration is safe and reversible.** `enable` and `disable` convert one file at a time: the new form is written next to the old one, read back and compared, and only then replaces it. `encryption.json` is written before the first file is sealed and removed after the last one is opened, so a failure in the middle leaves a mix that every command still reads; run the command again to finish, or the opposite one to go back. A backup counts as sealed by what it holds, not by its name; a plain copy or an empty placeholder that a killed run left (`.<name>.new`, an empty `.enc`, the scratch file Python 3.10 builds) is shown by `status` and removed by the next `enable` or `disable`; a sealed file that cannot be opened is moved to `quarantine/` by `disable` (nothing deleted, said in the output); `enable` refuses to make a new key when files are already sealed and `encryption.json` is gone.
- **Without the passphrase** the commands that need a login stop with exit code 1 and a message that names `KSWAP_PASSPHRASE`; `kswap auto` reports it as an error tick (exit 1) and keeps looping. `kswap encryption status` exits 1 while encryption is on and the data cannot be opened. Without the extra installed, `enable` stops with the install command. A damaged plain file in `unclaimed/` is listed as `unreadable` and is the first to be dropped; a sealed file that the key does not open is also listed as `unreadable` but is never deleted by the cap of 5 (and does not count in it), and with `encryption.json` gone the command stops with "restore encryption.json" and deletes nothing.
- **Backups.** While encryption is on, each backup is built in memory and written as `backups/data-<stamp>.sqlite3.enc`: no plain copy of the database touches the disk (the whole image is held in memory for a moment; with a very large database prefer `backups.mode accounts`). `enable` seals the backups that already exist and `disable` opens them again; pruning (`backups.keep`, `backups.maxAgeDays`) counts both kinds.
- **Export.** `kswap export file.json --encrypt` seals the export with the passphrase (`KSWAP_PASSPHRASE` or the keyring), and `kswap import file.json` notices a sealed file and opens it with the same passphrase, so it works on a machine where encryption at rest is off. `export - --encrypt` needs no `--print-secrets`. The sealed file carries its own scrypt parameters and salt; a wrong passphrase imports nothing. A passphrase kept by kswap in the keyring is a random one: to open the export elsewhere, read it with `secret-tool lookup service kiro-swap account default`, or use `KSWAP_PASSPHRASE` of your own.
- **The Kiro IDE accounts** (`kswap ide`, experimental) follow the same rule: their slots, unclaimed logins and the login files inside their backups are sealed too (`ide/` in the data root). The IDE's own files in `~/.aws/sso/cache` are not kswap's and stay as they are.
- **`kswap run` profiles.** The database of a run profile is opened by kiro-cli as plain SQLite, so it cannot be sealed. Instead, with encryption on, the login leaves it: after each run, once the (possibly refreshed) login is safe in the sealed slot, kswap removes the login rows from the profile's database, and the next run puts the slot's login back. `enable` does the same for the profiles that already exist (saving each one to its slot first) and skips, with a note, a profile whose run is still going. While a run is going, or if it was killed, its profile holds the login in plain text; `kswap encryption status` counts those profiles.
- **Not encrypted, on purpose:** kiro-cli's own database (`data.sqlite3`) stays plain text, because kiro-cli opens it as plain SQLite, and so does `sequence.json` (e-mails and start URLs, no tokens). The live login in kiro-cli's database is therefore exactly as exposed as before.

## Experimental: `run`, `map` and `unmap`

`kswap run 2 -- chat` runs `kiro-cli chat` as account 2 **only in that process**; the global login does not change, so a terminal can use the personal account while another uses the corporate one. `kswap map 2` (or `kswap map 2 ~/work/project`) makes account 2 the one `kswap run` uses in that directory and below it, so `cd ~/work/project && kswap run -- chat` needs no account. `kswap map` lists the mappings and `kswap unmap` drops one. Everything after `--` goes to kiro-cli unchanged; the child runs in your current directory, and its exit code is the command's.

How it works:

- The child runs with `XDG_DATA_HOME` pointing at a profile of that account in kswap's own directory (`profiles/<id>/xdg`, mode 0700). kiro-cli creates the profile's database itself, then kswap puts the account's saved login in. The profile keeps a copy of that login between runs (files 0600).
- **Refresh tokens.** kiro-cli renews its token while it runs, and the old one may stop working. When the child ends, the renewed login is written back to the account's slot, unless the slot already holds a later one. If a run was killed, the later token stays in the profile and is saved to the slot before anything reads it: by the next `run`, and also by `switch`, `auto` and `export` (`export` only reads: it carries the later token and changes no slot). A login that the slot refuses (another token type, an unreadable expiry) is kept in `kswap unclaimed` instead of being overwritten. A login without a device registration (social, external idp) cannot be told from another account's, so it is never taken from a profile by `switch` or `export`. If the profile ends up logged in as another account, that login goes to `kswap unclaimed` and a warning says so.
- **No two copies of one login.** The account that holds the **live** login is run on the live login, never on an isolated copy. While a run is in progress, `switch` to that account, `switch` away from it when it holds the live login, `remove`, `purge` and `auto` refuse it (the run holds a lock that kiro-cli inherits, so it lasts as long as kiro-cli does even if kswap is killed; the kernel drops it when the last of them dies). `kswap run` also refuses an account whose slot holds no login. A second `run` of the same account is refused too.
- **Disk.** On a new data directory the interactive kiro-cli (v3) unpacks **656 MB** (measured on 3.13.0): `runtime/` 447 MB and `run/chat-cli-3.13.0` 209 MB, a copy of the binary. kswap links the profile's `runtime/` to the real one with a symlink, and hard-links `run/chat-cli-*` (the same file on the same filesystem). Measured: kiro-cli keeps both and writes nothing through them; a symlinked `chat-cli` is replaced by a 209 MB copy, a hard link is not. Without a real runtime to link, or across filesystems, kiro-cli unpacks its own copy. `kiro-cli chat --no-interactive` (the v2 engine, which kswap uses to read `/usage`) unpacks nothing.
- `remove` deletes the account's profile and mappings (it tells you if one of them could not be deleted); `purge` deletes all profiles and `maps.json`, and refuses while a run is in progress.

What was **not** proven without a real account, all **[to be measured]**:

- Whether a refresh in the profile invalidates the older refresh token still in the slot (whether the token is single-use). The write-back is built for the worst case; the check is the real refresh-then-reuse test.
- Whether the hard-linked `chat-cli-*` and the symlinked `runtime/` survive a kiro-cli update (an in-place rewrite would reach the real data directory; a new version should unpack into the symlinked `runtime/`, which is shared too).
- A whole interactive session with a **real** login in a profile. The extraction was measured with a fake login that kiro-cli rejected; chat, tools and MCP servers in a profile were not.
- Google, GitHub and external-IdP logins in a profile (only IdC was considered), and macOS.
- `HOME` stays the user's, so `~/.kiro` (settings, agents, sessions) and kiro-cli's 88 MB search model under `~/.semantic_search` are **shared** by every profile; that they are safe to share was not tested.
- A kiro-cli started by `run` shows up as a running kiro-cli in `switch` warnings; how kiro-cli behaves when two of them share a profile is not measured, which is why a second `run` of an account is refused.

## Experimental: the Kiro IDE (`kswap ide`)

> **Experimental, and not tested with a real switch in the IDE.** It was written from the files the IDE leaves on Linux and is covered by automated tests that use a fake folder; nobody has yet logged in to a real Kiro IDE, run `kswap ide switch` and used the IDE afterwards. Use it with the IDE closed, and expect to find problems.

The Kiro IDE signs in on its own, apart from kiro-cli, so it has its own accounts here: `kswap ide list`, `status`, `add`, `switch [ACCOUNT]` and `remove ACCOUNT` (`ls` and `rm` also work). The roster is separate from the kiro-cli one (its own numbers and aliases; `kswap list` does not show it), but the rules are the same: `ACCOUNT` is a number or an alias (there is no e-mail in the IDE's files), `ide add --alias NAME` names an account, `--slot N` picks its number (asking before it overwrites another one), `--yes` skips the question, `ide remove` of the login the IDE is using now needs `--force-active`, `--json` works on `list`, `status` and `switch`, and `ide switch` with no account rotates to the next one.

```bash
# in the IDE: sign in as the first account, then
kswap ide add --alias work
# sign in again as the other account (the IDE replaces its files), then
kswap ide add --alias personal
kswap ide switch work        # or: kswap ide switch   (the next one)
kswap ide status             # the live IDE login, its account, whether the IDE runs
```

What it touches. The IDE keeps its login in `~/.aws/sso/cache`, a folder that other AWS tools share. kswap reads and writes only these files there, and never any other `*.json`: `kiro-auth-token.json`, `kiro-connection.json`, the registration file `<clientIdHash>.json` that the token names, and the same for the `-code` variants (`kiro-auth-token-code.json`, `kiro-connection-code.json`), which are treated as a second login of the same account. A saved account is a copy of those files in `~/.local/share/kiro-swap/ide/`.

How a switch works, in the order of the kiro-cli switch:

1. **Who owns the live login.** The IDE renews its token by itself, so the live files are newer than the saved ones. The owner is the account with the same proof: **start URL plus client id hash** (from `kiro-connection.json` and the token). A Google or GitHub login has no client registration, so it has no proof: it belongs to an account only while that account's slot holds the very same refresh token. Two accounts with the same proof prove nothing, so nobody owns the login. Nothing is guessed.
2. **Save it back.** The live login is written to its owner's slot first, unless it is older than the slot, unreadable or incomplete; then it is kept in `ide/unclaimed/` (at most 5, oldest dropped) instead of being lost, and a warning says so. A live login that no account owns is **not** overwritten: `ide switch` says so and changes nothing, and `--force` keeps it in `ide/unclaimed/` and switches (an unclaimed file has the same shape as a slot; there is no command to list or restore it yet).
3. **Replace the files.** They are backed up first (`ide/backups/`, the newest 5 at least, `backups.keep` and `backups.maxAgeDays` apply), written one by one through a temporary file with mode 0600, and read back; if anything fails, every file goes back as it was. A symlink in the way (the folder or one of the files) is refused. A login file of a variant the target does not have is removed; registration files and everything else are left alone. `amplitudeDeviceId` is an id of the machine, not of the account: it is never saved in a slot and the live value is kept.
4. **Warn if the IDE is running.** A process named `kiro` (the IDE and its helpers; `kiro-cli` is another name) makes `ide switch` warn with the PIDs: the IDE may keep the old login in memory or write it back. Close and open the IDE after the switch. That name was not measured on every distribution **[to be measured]**.

What was **not** proven: a switch in a real IDE (whether it picks up the new files at start, whether a running IDE writes the old token back, whether the refresh token is single-use), what the `-code` variant is and whether the IDE uses it, whether `clientIdHash` tells two users of the same organization apart (if it does not, only one of them can be an account), macOS and Windows (Linux only; the paths are `~/.aws/sso/cache`), and the process name of the IDE. The formats are in [docs/formats.md](docs/formats.md). Two users of the same Kiro IDE client share the login proof, so they cannot be two accounts yet: `ide add --alias bob` over alice's account (another refresh token, another alias) is refused, and whenever a slot is about to be overwritten by a login with another refresh token (`ide add` again, or the write-back of a switch) the old slot is first kept in `ide/unclaimed/` and its id said, unless it is provably a refresh of the same login (same proof, later `expiresAt`): that replaces the slot silently, so rotations never push other logins out of the cap of 5.

**Kiro Crew** is not implemented. It is not installed here, so nothing was observed. Kiro's documentation says Crew uses the kiro-cli account when it has no login of its own; if that is right, `kswap switch` already covers it. This is what the documentation says, **not verified**.

## Platforms

| Platform | Status |
|---|---|
| **Linux** | Supported. Developed on Ubuntu with Python 3.12 and kiro-cli 3.13.0; the test suite also runs on Python 3.10, 3.11, 3.13 and 3.14. |
| **Linux, minimal systems** | The package is pure Python (one wheel for x86_64 and arm64, glibc and musl). The suite also ran on Python 3.12 for musl (Alpine) on x86_64 without the system terminfo; **arm64 was not run**. What a minimal system may lack is handled: no readable `/proc` (the "a kiro-cli is running" warnings stay silent), no terminfo (the dashboard says so and exits `1`), a `C`/`POSIX` or ASCII locale (an accent prints as `?`, never an error), no `HOME` entry for the user (one clear line), no `XDG_*` variable (the XDG default is used), a file system without hard links, symbolic links or directory `fsync` (`run` only loses its shortcut, writes still work), and a folder you cannot write (read-only commands still run). |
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

There are no runtime dependencies (Python standard library only). The build tool is hatchling. Layout: `src/kiro_swap/` (one module per concern: `kirodb` reads and replaces the account rows, `switcher` and `accounts` hold the logic, `cli` is the parser, `autoswitch` is `auto`, `runs` and `pathmap` are `run`, `map` and `unmap`, `tuimodel`, `tuiloop`, `tuiapp` and `tuiscreen` are the dashboard: the state and text, the key loop, the actions and the curses drawing; `idefiles`, `idestore`, `ide` and `ideprint` are `kswap ide`: the IDE's login files, its roster and slots, the operations and the output) and `tests/`.

**The tests never touch your real login.** They point `HOME`, `XDG_DATA_HOME` and `KSWAP_HOME` at a temporary directory and use a fake kiro-cli (`KSWAP_KIRO_CLI`). When you try something by hand, do the same:

```bash
export KSWAP_HOME=$(mktemp -d) XDG_DATA_HOME=$(mktemp -d) KSWAP_KIRO_CLI=/path/to/fake-kiro-cli
```

Pull requests are welcome; read [CONTRIBUTING.md](CONTRIBUTING.md) first. Write a test that fails first, keep the suite green, and never put a real token, e-mail or SSO start URL in code, tests or commit messages. What changed in each version is in [CHANGELOG.md](CHANGELOG.md); the file and `--json` formats are in [docs/formats.md](docs/formats.md).

## Security

- Saved logins are plain text by default (files 0600, directories 0700), like kiro-cli's own database. [Encryption at rest](#optional-encryption-at-rest) is optional (`kswap encryption enable`).
- **`backups/` holds copies of kiro-cli's whole database**, not only the login: tokens (including those of accounts you later removed) and conversation history. It keeps at least the last 5 (`backups.keep`). Treat it like a credential; `kswap purge` deletes it. Two settings make it smaller and shorter-lived (the defaults do not change anything): `kswap config set backups.mode accounts` copies only the login rows (`auth_kv` and `state` with the same table definitions, so you can read them with `sqlite3`) instead of the whole database, and `kswap config set backups.maxAgeDays 30` deletes backups older than 30 days when the next one is made, even if that leaves fewer than 5 (the new one is always kept; `0`, the default, never expires). A rows-only backup restores the login, not the history.
- kswap never prints a token, refresh token or client secret, not even with `--debug`.
- If kiro-cli's `data.sqlite3` is a symlink, kswap reads it but refuses to write, and tells you how to make it a regular file.
- kswap refuses to run as root outside a container (`KSWAP_ALLOW_ROOT=1` overrides).

## Limitations

- Tested with AWS IAM Identity Center accounts. Google, GitHub and external-IdP logins have a weaker ownership proof and were not tested.
- Switching does not restart a running kiro-cli. Whether a running `kiro-cli acp` re-reads the token after a switch was not measured; `kswap switch` warns with the PIDs.
- A power loss between saving a slot and saving `sequence.json`, when the login fingerprint changes, leaves them disagreeing for a moment: kswap writes a note in `pending/` first, and the next command (any command except `help` and `upgrade`) brings `sequence.json` in line and says so on stderr. Nothing is lost.
- `auto` reads the credit of the active account and counts the reset at the start of the `resets_on` day in UTC; that the credit really resets then is [to be measured]. It does not restart a running kiro-cli.
- The zsh and fish completion scripts are generated and checked for structure only; they were not run in a real zsh or fish.
- `tui` and `watch` read the credit of the active account through kiro-cli (a few seconds) while they draw "Reading..."; the keys do not respond during that moment. They were tested in a pseudo-terminal with a fake kiro-cli, not in every terminal emulator. Not implemented yet: the other cswap commands (`tokens`, `desktop`, `menubar`, ...). The Kiro IDE is supported as an experiment (`kswap ide`, not tested with a real switch; see above); Kiro Crew is not implemented. Full list: [to-do](https://github.com/lacerdaguilherme/kiro-swap/wiki/To-do).

## License

[MIT](https://github.com/lacerdaguilherme/kiro-swap/blob/main/LICENSE).
