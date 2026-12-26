# File and JSON formats

Everything here carries a `schemaVersion`. For `--json` output the rule is: **fields only grow**. A field is never renamed or removed inside one `schemaVersion`; a reader must ignore fields it does not know. No document below ever holds a token, refresh token or client secret, except the export file (see [Export file](#export-file)), which is made of them.

## Export file

`kswap export --encrypt` writes the same document sealed: an envelope with a `kdf` object, see [Encryption at rest](#encryption-at-rest-optional). `kswap import` detects it by its `kswapEncrypted` field and opens it with the passphrase (`KSWAP_PASSPHRASE` or the keyring); everything below describes the document inside.

Written by `kswap export PATH` (or `-` for stdout, which needs `--print-secrets` or `--encrypt`) and read by `kswap import PATH` (or `-` for stdin). It is **plain JSON holding the login rows of every exported account**: treat it as a credential. A file is written atomically with mode `0600` and is never written through a symlink.

```json
{
  "schemaVersion": 1,
  "exportedAt": "2026-12-26T12:00:00Z",
  "accounts": [
    {
      "number": 1,
      "email": "user@example.com",
      "startUrl": "https://example.awsapps.com/start",
      "region": "us-east-1",
      "profileArn": null,
      "fingerprint": "0123456789abcdef",
      "tokenType": "odic",
      "kiroCliVersion": "3.13.0",
      "added": "2026-12-21T10:00:00Z",
      "alias": "work",
      "disabled": true,
      "priority": 10,
      "threshold": 90.0,
      "rows": {
        "auth_kv": {"kirocli:odic:token": "<JSON text>", "kirocli:odic:device-registration": "<JSON text>"},
        "state": {"auth.idc.start-url": "\"https://...\"", "auth.idc.region": "\"us-east-1\""}
      }
    }
  ]
}
```

| Field | Type | Notes |
|---|---|---|
| `schemaVersion` | integer | `1`. Import refuses any other value (a boolean is not a number here). |
| `exportedAt` | text | UTC, informational. |
| `accounts` | list | Not empty. Order is the rotation order. |
| `accounts[].number` | integer | The slot number on the machine that exported. Informational: import gives the account the next free number. |
| `email` | text | Required, not empty, and only ASCII letters, digits and `@ . _ + -` (it is offered to shell completion, so nothing a shell could expand is accepted). |
| `startUrl`, `region`, `profileArn`, `kiroCliVersion` | text or `null` | Metadata of the account. |
| `fingerprint` | text or `null` | First 16 hex digits of `sha256(client_id)` of the OIDC registration in the rows. Import checks that it matches `rows`. |
| `tokenType` | text | `odic`, `social` or `external-idp` (`odic` is kiro-cli's own spelling). Must match the token in `rows`. |
| `added` | text | Informational. |
| `alias`, `disabled`, `priority`, `threshold` | optional | Written only when they differ from the default (no alias, `false`, `0`, none). Same rules as the commands: alias `[a-z0-9_.-]`, not numeric, no leading `-`; priority 0-1000; threshold 40-99.9. |
| `rows.auth_kv` | object, text to text | Only these keys are allowed: `kirocli:odic:token`, `kirocli:social:token`, `kirocli:external-idp:token`, `kirocli:odic:device-registration`. Values are JSON objects kept as text. At most one token type. |
| `rows.state` | object, text to text | Only: `auth.idc.start-url` (must start with `https://`), `auth.idc.region`, `api.codewhisperer.profile`, `api.selectedCustomization`. |

Any other key in `rows` is refused. Control characters in text fields are refused.

### `export --full`

Adds fields that a plain export leaves out:

| Field | Where | Notes |
|---|---|---|
| `full` | top level | `true`. |
| `activeAccountNumber` | top level | The active number on the exporting machine, or `null`. Information only: import does not use it. |
| `settings` | top level | The settings the user has set (`kswap config`), as `{"key": value}`. Keys that were never set are not listed. |
| `usage` | each account, when a reading is cached | The last credit reading: `status`, `used`, `limit`, `percent`, `plan`, `resetsOn`, `overages`, `fetchedAt`, `semantics`. |

`import` reads `settings` only with `--with-settings`. It takes a key only if it is one this kswap knows and its value is valid (otherwise the whole import is refused), never a `backups.*` key, and a key that is already set here is kept unless `--force`. A `usage` reading goes to the credit cache when this machine has none for the account, or an older one. Never exported, because they belong to one machine: unclaimed logins, `maps.json`, `kswap run` profiles, backups and the `auto` cooldown.

### What import checks

The whole file is validated before anything is written (all or nothing): size (at most 64 MiB, regular file or stdin), JSON, `schemaVersion`, every field above, and that no two accounts share an alias, a fingerprint, or an e-mail and start URL. An account that already exists here (same fingerprint, or same e-mail and start URL) is skipped, or its login is replaced with `--force`, after a copy of the old login is kept in `kswap unclaimed`.

## `--json` documents

`--json` is accepted by `list`, `status`, `switch`, `auto` and `config list|get`. Exit codes: `0` ok (a no-op included), `1` error, `2` bad usage, `130` Ctrl-C. Optional fields are omitted when empty, not sent as `null`, unless the table says otherwise.

### Error envelope

On exit code 1 with `--json`, stdout holds:

```json
{"schemaVersion": 1, "error": {"type": "ConfigError", "message": "no account matches 'x'"}}
```

`type` is the exception class name (`ConfigError`, `StoreError`, `DbError`, `ValidationError`, `KiroCliError`, ...); match on it loosely and show `message` to a person.

### `list --json`

```json
{
  "schemaVersion": 1,
  "activeAccountNumber": 1,
  "accounts": [
    {
      "number": 1, "email": "user@example.com", "alias": "work", "active": true, "disabled": false, "priority": 0,
      "plan": "KIRO POWER", "usageStatus": "ok",
      "usage": {"resetsOn": "2027-01-01", "fetchedAt": "2026-12-26T12:00:00+00:00",
                "used": 2310.0, "limit": 10000.0, "percent": 23.1, "remaining": 7690.0, "exhausted": false}
    }
  ]
}
```

| Field | Notes |
|---|---|
| `activeAccountNumber` | The account that owns the live login (by fingerprint), or `null`. |
| `accounts[].usageStatus` | `ok` (read now), `stale` (an older reading), `unknown` (never read) or `unavailable` (kiro-cli could not answer). |
| `usage.resetsOn`, `usage.fetchedAt` | Text or `null`. |
| `usage.used`, `limit`, `percent` | Present when a reading exists. `used` is **credits spent**. |
| `usage.remaining`, `exhausted` | Present when the reading's meaning is known. |
| `threshold` | Present when the account has its own `auto` limit. |
| `usableAt` | Present for an exhausted account: its reset date. |
| `slotProblem` | `slot-mismatch` when the saved login cannot be read as that account's. |
| `activeUnverified` | `true` when the account is active only by the roster's marker (a login without a fingerprint). |
| `databaseError` (top level) | Present when kiro-cli's database could not be read. |

### `status --json`

```json
{
  "schemaVersion": 1,
  "loggedIn": true,
  "active": {"number": 1, "email": "user@example.com", "managed": true, "whoamiEmail": "user@example.com", "...": "same fields as a list account"},
  "totalManagedAccounts": 2,
  "kiroCli": {"version": "3.13.0", "running": false, "pids": []},
  "databaseIsSymlink": false
}
```

`active` is `null` when there is no live login, and `{"email": ..., "managed": false}` when the live login belongs to no saved account. `databaseError` may be present as in `list`.

### `switch --json`

```json
{
  "schemaVersion": 1, "switched": true,
  "from": {"number": 1, "email": "a@example.com"}, "to": {"number": 2, "email": "b@example.com"},
  "strategy": "best", "reason": "switched", "message": "Switched to account 2 (b@example.com)",
  "warnings": [], "kiroCliRunning": false
}
```

`from` and `to` are `null` when there is none. `strategy` is `direct` (an account was named), `rotate`, `best` or `next-available`. `reason` is one of `switched`, `activated`, `already-active`, `only-one-account`, `no-valid-target`, `candidates-exhausted`, `unmanaged-account`. `switched: false` is exit code 0.

### `auto --json`

One object per line (`kswap auto --json` prints a stream; `--once` prints one):

```json
{"schemaVersion": 1, "at": "2026-12-26T12:00:00+00:00", "action": "switched", "exitCode": 0, "reason": "over-threshold",
 "message": "...", "dryRun": false, "strategy": "best", "from": {"number": 1, "email": "a@example.com"},
 "to": {"number": 2, "email": "b@example.com"}, "usedPercent": 99.2, "threshold": 99.0, "warnings": []}
```

`action` is `switched`, `would-switch`, `none`, `blocked`, `error` or `stopped`; `exitCode` is what `auto --once` exits with (`0`, `0`, `2`, `3`, `1`, `0`). `reason` says why: `below-threshold`, `over-threshold`, `exhausted`, `cooldown`, `no-live-login`, `unmanaged-account`, `usage-unavailable`, `no-accounts`, `failed`, `account-busy`, `interrupted`, or a switch reason.

### `config list --json` and `config get KEY --json`

```json
{"schemaVersion": 1, "path": "/home/me/.local/share/kiro-swap/settings.json",
 "settings": [{"key": "backups.keep", "value": 5, "isSet": false}],
 "unrecognized": [{"key": "backups.kepp", "suggestion": "backups.keep"}]}
```

`config get` prints `{"schemaVersion": 1, "key": ..., "value": ..., "isSet": ...}`. `value` is the user's value, else the default.

## Kiro IDE `--json` documents (experimental)

`kswap ide list|status|switch --json`. Same rules as above (`schemaVersion: 1`, fields only grow), plus `"experimental": true`. They never hold a token, refresh token or client secret.

`ide list --json`:

```json
{"schemaVersion": 1, "experimental": true, "activeAccountNumber": 1, "unclaimed": 0,
 "accounts": [{"number": 1, "alias": "work", "active": true, "provider": "Enterprise", "authMethod": "IdC",
               "region": "us-east-2", "startUrl": "https://example.awsapps.com/start", "expiresAt": "2030-01-01T00:00:00.000Z"}]}
```

`slotProblem` (text) is added to an account whose saved login is missing or unreadable, and `liveProblem` (text) at the top when the IDE's own login files cannot be read. `activeAccountNumber` is `null` when the live IDE login belongs to no account.

`ide status --json`: `loggedIn`, `login` (`provider`, `authMethod`, `region`, `startUrl`, `expiresAt`, `variants`, and `provable`: whether the login carries a start URL and a client id hash, the proof of ownership; `null` without a login), `managed`, `active` (`number`, `alias`, or `null`), `totalManagedAccounts`, `ide` (`running`, `pids`), `unclaimed`, and `loginProblem` when the files cannot be read.

`ide switch --json`: `switched`, `from` and `to` (`number`, `alias`, or `null`), `reason` (`switched`, `activated`, `already-active`, `unmanaged-account`, `only-one-account`, `no-valid-target`), `message`, `warnings`, `ideRunning`.

## Encryption at rest (optional)

Off until `kswap encryption enable`. Nothing below holds a passphrase or a plain token.

`encryption.json` (in the kswap data root) is the state: `{"schemaVersion": 1, "created": "...", "kdf": {"name": "scrypt", "n": 131072, "r": 8, "p": 1, "salt": "<base64>"}, "wrapped": <envelope>}`. `wrapped` is the random 32-byte data key, sealed under the key derived from the passphrase. New seals use `n` 131072 (2**17); states and exports made earlier have 32768 and still open. A reader refuses `n` above 1048576 (2**20), `r` above 8 and `p` above 4.

A sealed file is one line of JSON, an envelope: `{"kswapEncrypted": 1, "nonce": "<base64, 12 bytes>", "data": "<base64: AES-256-GCM ciphertext followed by the 16-byte tag>"}`. The associated data is the text `kiro-swap file v1` for files, `kiro-swap data key v1` for the wrapped key and `kiro-swap export v1` for an export. A sealed export also carries the `kdf` object (same shape as above) so that it opens anywhere with the passphrase.

`kswap encryption status --json`:

```json
{"schemaVersion": 1, "enabled": true, "backendInstalled": true, "keySource": "env", "keyOk": true,
 "files": {"credentials": {"sealed": 2, "plain": 0}, "unclaimed": {"sealed": 1, "plain": 0}, "backups": {"sealed": 1, "plain": 0},
           "ide": {"sealed": 3, "plain": 0}}, "profilesWithLogin": 0}
```

`ide` counts the files of the Kiro IDE accounts (slots, unclaimed logins, and the login files inside each backup folder). `profilesWithLogin` counts the `kswap run` profiles whose database still holds a login (kiro-cli opens it as plain SQLite, so it cannot be sealed; the login is removed from it after each run and by `enable`). `keySource` is `env`, `keyring` or `null` (no passphrase found); `keyOk` is whether it opens the data key (`null` while encryption is off or there is no passphrase). The exit code is `1` when encryption is on and the data cannot be opened.

## Files kswap keeps

Under `~/.local/share/kiro-swap/` (or `KSWAP_HOME`), all mode `0600` in `0700` directories, written atomically. These are internal, not an interface: do not edit them while kswap runs, and do not depend on their layout.

| Path | What |
|---|---|
| `sequence.json` | The roster: `schemaVersion`, `activeAccountNumber`, `sequence`, and `accounts` by number. |
| `credentials/<id>.json` | One saved login per account (`schemaVersion`, `savedAt`, `rows`); a sealed envelope while encryption is on. |
| `unclaimed/<id>.json` | Logins no account owned when they were replaced (same shape). |
| `pending/<id>.json` | A note that a slot got a new registration before `sequence.json` knew; the next command settles it. |
| `encryption.json` | The encryption state (see above); present only while encryption is on. |
| `settings.json` | `{"schemaVersion": 1, "settings": {...}}`, only the keys you set. |
| `backups/data-YYYYMMDD-HHMMSS.sqlite3` | A copy of kiro-cli's database (or, with `backups.mode accounts`, of its login rows) from before each switch. With encryption on: `data-YYYYMMDD-HHMMSS.sqlite3.enc`, the same SQLite image inside an envelope. |
| `cache/` | Credit readings and the `auto` cooldown. Disposable. |
| `profiles/`, `maps.json` | `kswap run` profiles and directory mappings. |
| `ide/` | The Kiro IDE accounts (experimental): its own `sequence.json` (numbers, aliases, owner proof), `credentials/<id>.json` (`schemaVersion`, `savedAt`, `files`: the IDE's login files by name), `unclaimed/` and `backups/<stamp>-<id>/` (copies of the IDE files from before each switch). The IDE's own files in `~/.aws/sso/cache` are not kswap's data. |
