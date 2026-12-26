# Contributing

Thanks for helping. kiro-swap is a small tool that edits a login file, so the rules below are mostly about not breaking anyone's login.

## Set up

```bash
git clone https://github.com/lacerdaguilherme/kiro-swap
cd kiro-swap
uv run --python 3.12 --with pytest --with pytest-cov pytest --cov=src/kiro_swap --cov-fail-under=95 -q   # the whole suite
uv run --python 3.12 kswap --help                                                                         # run from source
```

Python 3.10 or newer, **standard library only** at runtime (no dependencies). The build tool is hatchling.

## Never touch a real login

The tests never read or write your real kiro-cli login. They point `HOME`, `XDG_DATA_HOME`, `XDG_CONFIG_HOME` and `KSWAP_HOME` at a temporary directory and use a fake kiro-cli (`KSWAP_KIRO_CLI`). When you try something by hand, do the same:

```bash
export KSWAP_HOME=$(mktemp -d) XDG_DATA_HOME=$(mktemp -d) KSWAP_KIRO_CLI=/path/to/fake-kiro-cli
```

Do not run the real `kiro-cli` from a test, and do not put a real token, e-mail address or SSO start URL in code, tests, fixtures, issues or commit messages. Use obviously fake values (`FAKE-ACCESS-a`, `user@example.com`, `https://example.awsapps.com/start`).

## Rules

- **Test first.** Write a test that fails, then the code that makes it pass. A bug fix gets a test that fails before the fix, in its own `fix:` commit.
- **Keep the suite green and coverage at 95% or more** (CI enforces it on Python 3.10 to 3.14).
- **Simple and small.** The simplest thing that works; files under 800 lines; short functions. No new runtime dependency.
- **Linux, x86_64 and arm64, glibc or musl.** Nothing may depend on an architecture or on a tool that a minimal distribution lacks, unless its absence is handled.
- **Secrets stay out of output.** A token, refresh token or client secret is never printed, logged, put in `argv` or in an exception message. `AccountRows` prints key names only; keep it that way.
- **Files:** 0600 in directories 0700, written atomically with `fsutil`, never through a symlink.
- **Docs travel with the code.** A user-visible change updates `README.md` **and** `README.pt-BR.md`, `CHANGELOG.md` (under *Unreleased*), and `docs/formats.md` when a file or `--json` format changes. Fields in `--json` and in the export file only grow inside one `schemaVersion`.
- **Language:** code, comments, commits and docs in English (the Portuguese README is the one exception). Every message a person reads is `_("English text {name}", name=value)` (`from .i18n import _`; `N_("...")` marks a text that is translated later, where it is shown): named placeholders only, no f-strings, no sentence glued from fragments. Then `python tools/compile_messages.py --update`, translate the new entries in `src/kiro_swap/locales/pt_BR/LC_MESSAGES/kswap.po` (natural Brazilian Portuguese, with accents, the same `{placeholders}`), and `python tools/compile_messages.py` to rebuild the committed `.mo`. `--json` and the exit codes never depend on the language.

## Commits and pull requests

[Conventional Commits](https://www.conventionalcommits.org/): `feat(scope): ...`, `fix(scope): ...`, `docs`, `test`, `refactor`, `chore`, `ci`. One logical change per commit, imperative mood, a subject under about 72 characters. Open a pull request against `main` with what changed and why; mention what you could **not** prove (for example, behavior that needs a real kiro-cli account) so it can be marked as such.

## Reporting a problem

Use the issue templates. Never paste `data.sqlite3`, a file from `credentials/`, `backups/` or `unclaimed/`, or an export file: they hold logins. `kswap status --json` and `kswap list --json` are safe to paste (they carry no token), but replace your e-mail addresses. For a security problem, do not open a public issue: contact the maintainer privately through the e-mail on the GitHub profile.
