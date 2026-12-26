"""Who owns a login (DD-3): the one rule that switch, add and login share.

A login belongs to an account when its fingerprint (the OIDC client_id, as the roster stores it)
matches, else when the e-mail (any case) and the start URL that `whoami` reported are the
account's. Two accounts that match by e-mail and start URL prove nothing, so the answer is then
"no owner"; nothing is guessed. Nothing here reads a token value.
"""

from __future__ import annotations

import hashlib
import json

from .models import REGISTRATION_KEY, TOKEN_KEYS, Account, AccountRows
from .store import Roster
from .usage import parse_timestamp
from .i18n import N_, _

START_URL_KEY = "auth.idc.start-url"
REGION_KEY = "auth.idc.region"
PROFILE_KEY = "api.codewhisperer.profile"

WRITEBACK_OLDER = N_("the live token is older than the one in the slot (it expires earlier)")  # a msgid: callers compare with _(WRITEBACK_OLDER)

LoginIdentity = tuple[str | None, str | None, str | None, str | None, str | None]


def state_text(rows: AccountRows, key: str) -> str | None:
    """kiro-cli stores some strings JSON-quoted; return the bare text."""
    raw = rows.state.get(key)
    if raw is not None and raw.startswith('"'):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, str) else None


def profile_arn(rows: AccountRows) -> str | None:
    try:
        arn = json.loads(rows.state[PROFILE_KEY]).get("arn")
    except (KeyError, ValueError, AttributeError):
        return None
    return arn if isinstance(arn, str) else None


def live_identity(rows: AccountRows) -> LoginIdentity:
    """What a login says about itself without its tokens: (fingerprint, token type, start URL, profile ARN, token digest).

    For an IdC login the fingerprint (the registration's client_id) stays the same while kiro-cli
    refreshes the token and changes when another account logs in, so two reads tell whether `whoami`
    in between still described the same login. A social or external-idp login has no registration,
    hence no fingerprint, and often the same profile ARN: its identity then holds the sha256 of the
    whole token row, so ANY change (another account, or a refresh) makes the two reads differ and
    the e-mail from `whoami` is no longer proof. The digest is never printed or logged.
    """
    token_type = rows.token_type
    digest = None
    if rows.fingerprint is None and token_type is not None:
        digest = hashlib.sha256(rows.auth_kv[TOKEN_KEYS[token_type]].encode()).hexdigest()
    return (rows.fingerprint, token_type, state_text(rows, START_URL_KEY), profile_arn(rows), digest)


def same_account(account: Account, *, fingerprint: str | None, email: str | None, start_url: str | None) -> bool:
    """The DD-3 proof for one account: same fingerprint, or same e-mail and start URL."""
    if account.fingerprint is not None and account.fingerprint == fingerprint:
        return True
    return bool(email) and account.email.lower() == email.lower() and account.start_url == start_url


def email_matches(roster: Roster, *, email: str | None, start_url: str | None) -> list[Account]:
    """Every account with this e-mail (any case) and start URL, in sequence order."""
    accounts = (roster.accounts[n] for n in roster.sequence)
    return [a for a in accounts if same_account(a, fingerprint=None, email=email, start_url=start_url)]


def find_owner(
    roster: Roster, *, fingerprint: str | None, email: str | None, start_url: str | None
) -> Account | None:
    """The one account the login belongs to; the fingerprint wins over e-mail and start URL.

    Two accounts that share the e-mail and start URL prove nothing: no owner (`email_matches` lets
    a caller that must not guess say so).
    """
    if fingerprint is not None:
        for number in roster.sequence:
            if roster.accounts[number].fingerprint == fingerprint:
                return roster.accounts[number]
    matches = email_matches(roster, email=email, start_url=start_url)
    return matches[0] if len(matches) == 1 else None


def owner_of_live(roster: Roster, live: AccountRows) -> Account | None:
    """The account whose fingerprint is the live login's (no network, no e-mail)."""
    return find_owner(roster, fingerprint=live.fingerprint, email=None, start_url=None)


def writeback_problem(live: AccountRows, slot: AccountRows) -> str | None:
    """DD-5: why the live login must not overwrite the owner's slot, or None when it may."""
    live_type = live.token_type
    if live_type == "odic" and REGISTRATION_KEY not in live.auth_kv:
        return _("the live key set is incomplete (the device registration is missing)")
    if live_type != slot.token_type:
        return _("the token type differs (live {live_type}, slot {token_type})", live_type=live_type, token_type=slot.token_type)
    live_expiry = parse_timestamp(live.expires_at)
    if live_expiry is None:
        return _("the live token has no readable expires_at")
    slot_expiry = parse_timestamp(slot.expires_at)
    if slot_expiry is not None and live_expiry < slot_expiry:
        return _(WRITEBACK_OLDER)
    return None
