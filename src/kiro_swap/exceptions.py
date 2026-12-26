"""Errors raised by kiro-swap. Every one maps to exit code 1 (cli.py)."""


class KswapError(Exception):
    """Base class: a failure the user can read and act on."""


class ConfigError(KswapError):
    """Bad settings, unknown account, ambiguous target, invalid alias."""


class ValidationError(KswapError):
    """An argument or a file failed validation before anything was written."""


class AmbiguousAccount(ConfigError):
    """An e-mail matches more than one account."""


class StoreError(KswapError):
    """sequence.json or a slot file is unreadable, of an unknown version, or inconsistent."""


class LockTimeout(KswapError):
    """Another kswap holds the lock and did not release it in time."""


class DbError(KswapError):
    """The kiro-cli database cannot be read or written safely."""


class SymlinkedDatabase(DbError):
    """The kiro-cli database path is a symlink: reads are fine, writes are refused."""


class MixedTokenTypes(DbError):
    """The database holds more than one token type; which one wins is unknown."""


class UnknownAuthKey(DbError):
    """An auth_kv key with the kirocli: prefix is not in the allowlist."""


class KiroCliError(KswapError):
    """The kiro-cli binary is missing, failed, or printed something unparseable."""


class SwitchVerifyError(KswapError):
    """The database did not read back as the slot that was just restored."""


class EmptyLiveLogin(KswapError):
    """There is no live login to save, so a switch would lose it."""


class KiroCliRunning(KswapError):
    """--require-idle was given and a kiro-cli process is running."""


class AccountBusy(KswapError):
    """A `kswap run` is in progress for the account, so it cannot be switched to or removed now."""


class TerminalUnavailable(KswapError):
    """`tui` or `watch` needs a terminal that curses can drive, and this one cannot be."""


class EncryptionError(KswapError):
    """Encryption at rest: a file cannot be sealed or opened."""


class EncryptionUnavailable(EncryptionError):
    """The optional `cryptography` package (extra `kiro-swap[encryption]`) is not installed."""


class EncryptionKeyMissing(EncryptionError):
    """Encryption is on but no passphrase is available (KSWAP_PASSPHRASE or the desktop keyring)."""


class WrongPassphrase(EncryptionError):
    """The passphrase does not open the data key (or the sealed data is damaged)."""
