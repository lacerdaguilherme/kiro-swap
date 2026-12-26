"""export --encrypt and the import that opens a sealed export by itself."""

import io
import json

import pytest
from helpers_cli import run
from helpers_data import make_store
from helpers_foundation import make_rows

from kiro_swap import crypt, transfer
from kiro_swap.exceptions import EncryptionError, EncryptionKeyMissing, EncryptionUnavailable, ValidationError, WrongPassphrase
from kiro_swap.store import Store


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path, crypto):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))


@pytest.fixture
def st(tmp_path):
    return make_store(tmp_path / "root", 2, aliases={2: "work"})


def test_an_encrypted_export_holds_no_token_and_imports_back(st, tmp_path):
    out = tmp_path / "x.enc.json"
    summary = transfer.export_accounts(st, out, encrypt=True)
    text = out.read_text()
    assert summary.encrypted and summary.warning is None
    assert "FAKE" not in text and "user1@example.com" not in text and crypt.is_sealed(text)
    assert json.loads(text)["kdf"]["name"] == "scrypt" and oct(out.stat().st_mode & 0o777) == "0o600"
    fresh = Store(tmp_path / "other")
    result = transfer.import_accounts(fresh, out)
    assert result.added == (1, 2)
    assert fresh.read_slot(fresh.load().accounts[1]).auth_kv == make_rows("client-1").auth_kv


def test_encrypted_stdout_needs_no_print_secrets_and_prints_no_warning(st):
    stream = io.StringIO()
    summary = transfer.export_accounts(st, "-", encrypt=True, stdout=stream)
    assert summary.warning is None and summary.path is None and crypt.is_sealed(stream.getvalue())
    assert "FAKE" not in stream.getvalue()


def test_a_plain_stdout_export_still_needs_print_secrets(st):
    with pytest.raises(ValidationError, match="--encrypt"):
        transfer.export_accounts(st, "-", stdout=io.StringIO())


def test_import_from_stdin_text_opens_a_sealed_export(st, tmp_path):
    stream = io.StringIO()
    transfer.export_accounts(st, "-", encrypt=True, stdout=stream)
    fresh = Store(tmp_path / "other")
    assert transfer.import_accounts(fresh, None, text=stream.getvalue()).added == (1, 2)


def test_a_wrong_passphrase_imports_nothing(st, tmp_path, monkeypatch):
    out = tmp_path / "x.enc.json"
    transfer.export_accounts(st, out, encrypt=True)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "another passphrase")
    fresh = Store(tmp_path / "other")
    with pytest.raises(WrongPassphrase):
        transfer.import_accounts(fresh, out)
    assert not (tmp_path / "other" / "credentials").exists()


def test_a_sealed_export_without_a_passphrase_says_which_one(st, tmp_path, monkeypatch):
    out = tmp_path / "x.enc.json"
    transfer.export_accounts(st, out, encrypt=True)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing, match=r"is encrypted: set KSWAP_PASSPHRASE"):
        transfer.import_accounts(Store(tmp_path / "other"), out)


def test_exporting_encrypted_without_a_passphrase_writes_nothing(st, tmp_path, monkeypatch):
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    out = tmp_path / "x.enc.json"
    with pytest.raises(EncryptionKeyMissing, match="needs a passphrase"):
        transfer.export_accounts(st, out, encrypt=True)
    assert not out.exists()


def test_without_the_extra_the_export_names_the_install_command(st, tmp_path, monkeypatch):
    from helpers_crypto import remove_cryptography

    remove_cryptography(monkeypatch)
    with pytest.raises(EncryptionUnavailable, match=r"kiro-swap\[encryption\]"):
        transfer.export_accounts(st, tmp_path / "x.json", encrypt=True)
    assert not (tmp_path / "x.json").exists()


def test_a_sealed_text_that_is_not_utf8_is_refused(st, tmp_path, monkeypatch):
    text = crypt.seal_with_passphrase(b"\xff\xfe", "xxx")
    monkeypatch.setenv("KSWAP_PASSPHRASE", "xxx")
    with pytest.raises(ValidationError, match="UTF-8"):
        transfer.import_accounts(Store(tmp_path / "other"), None, text=text)


def test_a_store_file_is_not_an_export(st, tmp_path):
    text = crypt.Cipher(crypt.new_key()).seal(b"{}")
    with pytest.raises(EncryptionError, match="key derivation"):
        transfer.import_accounts(Store(tmp_path / "other"), None, text=text)


def test_the_cli_round_trip(st, tmp_path, capsys):
    out = tmp_path / "cli.enc.json"
    done = run(capsys, "export", str(out), "--encrypt")
    assert done.code == 0 and "(encrypted" in done.out
    on_stdout = run(capsys, "export", "-", "--encrypt")
    assert on_stdout.code == 0 and on_stdout.err == "" and crypt.is_sealed(on_stdout.out)
    assert run(capsys, "export", "-").code == 2
    assert run(capsys, "list", "--encrypt").code == 2
    assert run(capsys, "import", str(out)).out.startswith("Imported: added [], updated [], skipped [1, 2]")


def test_an_export_is_not_sealed_with_a_short_passphrase_but_one_made_with_it_still_opens(st, tmp_path, monkeypatch):
    out = tmp_path / "short.json"
    monkeypatch.setenv("KSWAP_PASSPHRASE", "short")
    with pytest.raises(EncryptionError, match="12 characters"):
        transfer.export_accounts(st, out, encrypt=True)
    assert not out.exists()
    out.write_text(crypt.seal_with_passphrase(json.dumps({"schemaVersion": 1, "accounts": []}).encode(), "short"))  # made by an older kswap
    with pytest.raises(ValidationError):  # it opens (no account in it is what is refused)
        transfer.import_accounts(Store(tmp_path / "other"), out)
