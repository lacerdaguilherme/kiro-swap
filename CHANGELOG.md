# Changelog

All notable changes to kiro-swap. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [semantic versioning](https://semver.org/) while it is in alpha (a `0.x` minor may change behavior; the `--json` schemas and the export file only grow inside one `schemaVersion`, see [docs/formats.md](docs/formats.md)).

## [Unreleased]

## [0.3.0] - 2026-12-26

### Added
- **Brazilian Portuguese** (`pt_BR`), with Python's `gettext` and a committed catalog: the help, tables, questions, warnings and errors. Chosen by `KSWAP_LANG`, then the new setting `ui.language` (`auto`, `en`, `pt_BR`), then `LC_ALL`/`LC_MESSAGES`/`LANG`. `--json` and exit codes do not change; with `--json` the messages stay in English. A confirmation takes `s`/`sim` in Portuguese. `tools/compile_messages.py` builds the `.mo` without `msgfmt`; tests fail on a stale `.mo`, an untranslated text, a changed placeholder or a message left out of the catalog. A terminal that cannot show accents gets `?` instead of an error; the completion descriptions keep letters of any language.
- **Optional encryption at rest** (off by default; extra `kiro-swap[encryption]`, which brings `cryptography`): `kswap encryption enable|disable|status`. AES-256-GCM with a random data key wrapped by a scrypt-derived key; the passphrase comes from `KSWAP_PASSPHRASE` or the desktop keyring (`secret-tool`), never from argv. `credentials/`, `unclaimed/` and the backups (made as `data-<stamp>.sqlite3.enc`, built in memory, so no plain copy reaches the disk) are sealed one file at a time, each converted copy read back and compared before it replaces the original, so a failure never loses a login and either direction can be run again. kiro-cli's own database stays plain text. The experimental `kswap ide` slots, unclaimed logins and backup files are sealed the same way. A `kswap run` profile's database cannot be sealed either, so with encryption on the login is removed from it after each run (and by `enable`) and put back by the next run.
- **Experimental:** `kswap ide list|status|add|switch|remove`, the accounts of the Kiro IDE, with a roster, numbers and aliases of their own (`ls` and `rm` also work; `list`, `status` and `switch` take `--json`). The IDE keeps its login in `~/.aws/sso/cache` (`kiro-auth-token.json`, `kiro-connection.json` and the `<clientIdHash>.json` registration it names, and their `-code` variants): kswap saves those files per account and swaps only them, never the other files of that folder. Before a switch the live login is written back to its owner's slot (the IDE renews its token by itself), proven by start URL plus client id hash, or by the very same refresh token for a login without a registration; a login nobody owns is refused (`--force` keeps it in `ide/unclaimed/`). Files are written atomically with mode 0600 after a backup, read back, and put back as they were on any failure; a symlink in the way is refused; `amplitudeDeviceId` stays as the live login has it; a running IDE (a process named `kiro`) is warned about. **Not tested with a real IDE switch.** Kiro Crew is not implemented (the README says what the docs claim).
- `kswap tui` and `kswap watch` (curses, nothing to install): a dashboard of the accounts with credit, reset, alias, threshold and notes. `tui`: `up`/`down`/`j`/`k`, `Enter` switches (the code of `switch`), `r`, `d` enable/disable, `a` auto, `w` watch, `q`. `watch`: a live read-only panel (`--interval`, default 30; `--auto` lets it switch like `auto`). `kswap` alone on a terminal opens `tui`. A missing `_curses`, `TERM` unset or `dumb`, no TTY or a terminal under 40x8 give a one-line message and exit `1`.
- `kswap exec -- ARGS`: runs kiro-cli on the live login and, when it exits with `1` and `UsageLimitReachedError` on stderr, switches (`--strategy best` by default, or `next-available`) and runs the same arguments again, once per account that is left. It skips accounts a `kswap run` holds, passes stderr through, returns the last exit code and never adds `--resume`.
- `kswap export --full` (settings you set, each account's last credit reading, the active number) and `kswap import -` (read the export from standard input).
- `kswap completion bash|zsh|fish`: completion scripts generated from the parser, completing commands, flags, values, `config` keys, files and account numbers, aliases and e-mails.
- Settings `backups.mode` (`full` or `accounts`: copy only the login rows) and `backups.maxAgeDays` (expire old backups; `0` never). The defaults keep the old behavior.
- `import --prune-unclaimed`, and `import --with-settings` (the settings of a full export are no longer applied by default; `backups.*` never).
- `docs/formats.md`, `CONTRIBUTING.md` and issue templates.
- `kswap export --encrypt`: the export sealed under the passphrase (stdout needs no `--print-secrets`); `import` detects a sealed file and opens it.

### Changed
- Python 3.10 and newer (it was 3.12): the suite runs on 3.10, 3.11, 3.12, 3.13 and 3.14 in CI. On 3.10 a sealed backup is first built in its private 0600 file (`Connection.serialize` needs 3.11), then replaced by the sealed copy.
- `import --force` refuses, instead of silently deleting older `unclaimed` copies, when the copies it keeps would not fit in the cap of 5; add `--prune-unclaimed` to let the oldest go.
- `purge` refuses a `KSWAP_HOME` that is not owned by the current user.
- The command line grammar moved to its own module (`cliparse`); behavior is the same.

### Fixed
- **Security, from the review of this branch.** Bash completion no longer passes account words through `compgen -W` (an e-mail such as `x@y.z$(...)` ran a command on TAB); it compares them as text, only plain words are offered, and only plain words are offered (`import` accepts what `add` accepts: clean text without whitespace). `KSWAP_PASSPHRASE` is no longer handed to kiro-cli or to the upgrade tool. A login taken out of a `kswap run` profile is now overwritten in the file (`secure_delete`, `VACUUM`, WAL checkpoint). A backup is sealed by what it holds, not by its name, and a plain copy a killed run left under an `.enc` name is sealed. Kiro IDE: a slot that another refresh token overwrites is first kept in `ide/unclaimed/` unless it is provably a refresh of the same login (same proof, later `expiresAt`), and `ide add --alias` for another user of the same client is refused. `secret-tool` is looked up only in absolute `PATH` entries. New seals use scrypt N=2**17 (files may ask up to 2**18) and a passphrase under 12 characters does not seal a new state or export. `import` applies settings only with the new `--with-settings`, and never `backups.*`.
- **Correctness, from the review.** The crash-repair note is kept when the slot could not be read (no passphrase, I/O error) instead of being deleted; a damaged file in `unclaimed/` no longer breaks the list and every stash, a sealed file the key does not open is never deleted by the cap, and a missing `encryption.json` still raises the restore error; `encryption disable` is no longer stuck for good by an empty or damaged backup (empty placeholders and staged copies are cleared, an unreadable sealed file goes to `quarantine/`); `enable` refuses a new key over sealed files when `encryption.json` is gone; a strategy switch with no passphrase says so; a backup name with an impossible date no longer stops expiry; the keyring is asked once per process; a reader that meets the end of `disable` gets the plain file; an import problem with the settings file is found before any account is written; `kswap exec` gives the retry the same stdin (a regular file is rewound, a pipe is consumed and teed; documented) and no longer hangs when stderr is closed or a descendant holds the stdin pipe.
- **UI, from the review.** `Enter`, `d` and `a` do nothing while the terminal is too small to show the table; `Reading...` and `Refreshing...` are translated; `kswap` alone on a terminal that cannot draw the dashboard prints the help (as before) instead of failing; with `--json`, argparse's own errors stay in English; an unknown `KSWAP_LANG` reads as `auto`; pt_BR says `frase-senha` for passphrase, `Trocou de`, `ligado/desligado`; `compile_messages.py` also checks `!r`/`!s`; the pty test no longer reads half a frame.
- A file system that refuses `fsync` on a directory (some FUSE, 9p and network file systems) no longer makes every write fail; a user with no home folder (no `HOME` and no passwd entry, as under `docker run --user 1234`) gets one clear line instead of `unexpected error (RuntimeError)`.
- A message that starts with an account (`auto`) no longer lowercases its e-mail.
- The terminal dashboard tests skip on a system with no terminfo.
- Removing an account and reading a credit cache no longer fail on Python 3.10 and 3.11 (`shutil.rmtree(onexc=)` and a `Z` or nanoseconds in a timestamp need 3.12).
- The help stays plain text on Python 3.14, which colors argparse output on a terminal.
- A kiro-cli that times out is killed with its whole process group, not only the direct child (the v3 runtime may be a grandchild).
- The credit cache is written under a lock, so two kswap processes no longer lose one another's reading.
- A kswap killed between writing a slot and saving `sequence.json` (a login whose registration changed: `add`, `login`, `switch` write-back, `import --force`) now repairs itself on the next command instead of failing until `kswap add` is run.

## [0.2.1] - 2026-12-22

### Changed
- README: install from PyPI, absolute links.
- Release 0.2.1.

## [0.2.0] - 2026-12-21

### Added
- `kswap auto`: leaves the active account when its percent of credit used reaches the limit (`--once`, `--interval`, `--cooldown`, `--strategy`, `--dry-run`, `--json`).
- `kswap threshold` and the `autoswitch.threshold` setting (default 99).
- `kswap run`, `map` and `unmap` (experimental): kiro-cli as one account in one process, with a profile per account and a run lock.
- CI (tests on Python 3.12 and 3.13) and a tag-driven release to PyPI and GitHub.

### Fixed
- The run lock outlives a killed kswap, refuses symlinks and survives probes.
- A running account is never left or entered half-way; strategies and `auto` go around busy accounts.
- A token a killed run left in its profile is used by `switch`, `auto` and `export`; refused logins are kept in `unclaimed`.
- `purge` removes profiles and `maps.json` and waits for runs; `remove` never orphans a profile.
- `run` refuses an account whose slot holds no login, as `switch` does.
- Strategies keep old readings: an exhausted account holds until `resets_on`, and stale credit still counts.

## [0.1.0] - 2026-12-21

The first usable version (never tagged; published as the base of 0.2.0).

### Added
- `list`, `status`, `switch` (rotate, `best`, `next-available`), `add`, `login`, `remove`, `disable`, `enable`, `alias`, `priority`, `swap`, `move`, `config`, `export`, `import`, `unclaimed`, `purge`, `upgrade`, with the cswap spellings (`--switch-to`, `--list`, ...).
- Switching replaces only the account rows of kiro-cli's SQLite, in one transaction that is read back before it commits; the live login is written back to its own slot first, and a login that belongs to no saved account is parked in `unclaimed`.
- `--json` for `list`, `status` and `switch` (`schemaVersion: 1`), a credit reading per account (the first `/usage` number is credits **used**), and a disaster backup before every write.
- Files 0600 in directories 0700, atomic writes, nothing written through a symlink, every kiro-cli child run in a private directory, control characters from outside never reach the terminal.

### Fixed
- Several rounds of review and security fixes before the first release: one owner rule for a live login, a stale `whoami` never proves an owner, a one-statement snapshot read, strict validation of priority and threshold, bounded and regular-file-only import.

[Unreleased]: https://github.com/lacerdaguilherme/kiro-swap/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/lacerdaguilherme/kiro-swap/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/lacerdaguilherme/kiro-swap/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/lacerdaguilherme/kiro-swap/releases/tag/v0.2.0
