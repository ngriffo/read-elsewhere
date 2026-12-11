"""EPUB delivery through the user's mail account, with macOS Keychain storage."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import smtplib
import ssl
import threading
import sys
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

MAX_ATTACHMENT_BYTES = 35 * 1024 * 1024
PUBLIC_KEYS = ("host", "port", "security", "username", "sender", "kindle_address")
_PASSWORDS = {}
_LOCK = threading.RLock()
_STORAGE = {}


class _MacKeychain:
    """Small native Security.framework wrapper: no secrets enter shell arguments."""
    def __init__(self):
        if sys.platform != "darwin":
            raise OSError("macOS Keychain is unavailable")
        self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.sec = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        ptr, count = ctypes.c_void_p, ctypes.c_long
        self.cf.CFStringCreateWithCString.argtypes = [ptr, ctypes.c_char_p, ctypes.c_uint32]
        self.cf.CFStringCreateWithCString.restype = ptr
        self.cf.CFDataCreate.argtypes = [ptr, ctypes.c_void_p, count]
        self.cf.CFDataCreate.restype = ptr
        self.cf.CFDictionaryCreate.argtypes = [ptr, ctypes.POINTER(ptr), ctypes.POINTER(ptr), count, ptr, ptr]
        self.cf.CFDictionaryCreate.restype = ptr
        self.cf.CFDataGetLength.argtypes = [ptr]
        self.cf.CFDataGetLength.restype = count
        self.cf.CFDataGetBytePtr.argtypes = [ptr]
        self.cf.CFDataGetBytePtr.restype = ptr
        self.cf.CFRelease.argtypes = [ptr]
        self.cf.CFRelease.restype = None
        self.sec.SecItemCopyMatching.argtypes = [ptr, ctypes.POINTER(ptr)]
        self.sec.SecItemCopyMatching.restype = ctypes.c_int32
        self.sec.SecItemAdd.argtypes = [ptr, ctypes.POINTER(ptr)]
        self.sec.SecItemAdd.restype = ctypes.c_int32
        self.sec.SecItemUpdate.argtypes = [ptr, ptr]
        self.sec.SecItemUpdate.restype = ctypes.c_int32
        self.sec.SecItemDelete.argtypes = [ptr]
        self.sec.SecItemDelete.restype = ctypes.c_int32

    def constant(self, name):
        return ctypes.c_void_p.in_dll(self.sec, name).value

    def string(self, text):
        return self.cf.CFStringCreateWithCString(None, text.encode("utf-8"), 0x08000100)

    def dictionary(self, pairs):
        # CFDictionary has no retain callbacks; callers retain/release values.
        keys = (ctypes.c_void_p * len(pairs))(*(key for key, value in pairs))
        values = (ctypes.c_void_p * len(pairs))(*(value for key, value in pairs))
        return self.cf.CFDictionaryCreate(None, keys, values, len(pairs), None, None)

    def query(self, account, extras=()):
        service = self.string("com.leafline.smtp")
        account_ref = self.string(account)
        pairs = [(self.constant("kSecClass"), self.constant("kSecClassGenericPassword")),
                 (self.constant("kSecAttrService"), service),
                 (self.constant("kSecAttrAccount"), account_ref)] + list(extras)
        query = self.dictionary(pairs)
        return query, [query, service, account_ref]

    def release(self, refs):
        for ref in refs:
            if ref:
                self.cf.CFRelease(ref)

    def get(self, account):
        true_ref = ctypes.c_void_p.in_dll(self.cf, "kCFBooleanTrue").value
        query, refs = self.query(account, [(self.constant("kSecReturnData"), true_ref),
                                         (self.constant("kSecMatchLimit"), self.constant("kSecMatchLimitOne"))])
        data = ctypes.c_void_p()
        try:
            status = self.sec.SecItemCopyMatching(query, ctypes.byref(data))
            if status == -25300:
                return ""
            if status != 0:
                raise OSError("Keychain access failed")
            length = self.cf.CFDataGetLength(data)
            return ctypes.string_at(self.cf.CFDataGetBytePtr(data), length).decode("utf-8")
        finally:
            if data.value:
                refs.insert(0, data.value)
            self.release(refs)

    def set(self, account, password):
        secret = password.encode("utf-8")
        buffer = ctypes.create_string_buffer(secret)
        data = self.cf.CFDataCreate(None, buffer, len(secret))
        query, refs = self.query(account)
        attrs = self.dictionary([(self.constant("kSecValueData"), data)])
        try:
            status = self.sec.SecItemUpdate(query, attrs)
            if status == -25300:
                addition, addition_refs = self.query(account, [(self.constant("kSecValueData"), data)])
                try:
                    status = self.sec.SecItemAdd(addition, None)
                finally:
                    self.release(addition_refs)
            if status != 0:
                raise OSError("Keychain storage failed")
        finally:
            self.release([attrs, data] + refs)
            ctypes.memset(buffer, 0, len(buffer))

    def delete(self, account):
        query, refs = self.query(account)
        try:
            status = self.sec.SecItemDelete(query)
            if status not in (0, -25300):
                raise OSError("Keychain removal failed")
        finally:
            self.release(refs)


def _secret_account(config_dir, settings):
    identity = "|".join([_config_key(config_dir), str(settings.get("host", "")), str(settings.get("username", ""))])
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _read_secret(account):
    return _MacKeychain().get(account)


def _write_secret(account, password):
    _MacKeychain().set(account, password)


def _delete_secret(account):
    _MacKeychain().delete(account)


class DeliveryError(ValueError):
    """Safe, actionable delivery error without mail-server response details."""


def _email(value, label):
    value = str(value or "").strip()
    if len(value) > 254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", value):
        raise DeliveryError("Enter a valid %s email address." % label)
    return value


def _validate(settings, require_password=False):
    host = str(settings.get("host", "")).strip().lower().rstrip(".")
    if not host or len(host) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or "." not in host:
        raise DeliveryError("Enter your email provider’s SMTP hostname, such as smtp.gmail.com.")
    try:
        port = int(settings.get("port", 587))
    except (ValueError, TypeError):
        raise DeliveryError("Enter a valid SMTP port.") from None
    if not 1 <= port <= 65535:
        raise DeliveryError("Enter a valid SMTP port.")
    security = settings.get("security", "starttls")
    if security not in ("ssl", "starttls"):
        raise DeliveryError("SMTP delivery requires SSL/TLS or STARTTLS.")
    username = str(settings.get("username", "")).strip()
    if not username or len(username) > 1000 or any(ord(c) < 32 for c in username):
        raise DeliveryError("Enter your SMTP username, usually your email address.")
    sender = _email(settings.get("sender"), "sender")
    recipient = _email(settings.get("kindle_address"), "Kindle")
    if recipient.rsplit("@", 1)[1].lower() not in ("kindle.com", "free.kindle.com"):
        raise DeliveryError("Use your device’s @kindle.com email address from Amazon Personal Document Settings.")
    password = str(settings.get("password", ""))
    if len(password) > 4096:
        raise DeliveryError("The SMTP password is too long.")
    if require_password and not password:
        raise DeliveryError("Enter your email app password in Kindle setup.")
    return dict(host=host, port=port, security=security, username=username,
                sender=sender, kindle_address=recipient, password=password)


def _config_key(config_dir):
    return str(Path(config_dir).resolve())


def load_settings(config_dir: Path, include_password: bool = False) -> dict:
    path = Path(config_dir) / "settings.json"
    with _LOCK:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            result = {key: saved[key] for key in PUBLIC_KEYS if key in saved}
        except (OSError, ValueError, TypeError):
            saved, result = {}, {}
        key = _config_key(config_dir)
        password = _PASSWORDS.get(key, "")
        storage = _STORAGE.get(key, saved.get("password_storage", "session"))
        if storage == "keychain" and not password:
            try:
                password = _read_secret(_secret_account(config_dir, result))
            except (OSError, ValueError):
                storage = "session"
            if password:
                _PASSWORDS[key] = password
        result.update(password_configured=bool(password), password_storage=storage)
        if include_password:
            result["password"] = password
        return result


def save_settings(config_dir: Path, settings: dict) -> None:
    """Persist non-secret settings; store password in Keychain with RAM fallback."""
    directory = Path(config_dir)
    with _LOCK:
        previous = load_settings(directory, include_password=True)
        merged = {key: settings.get(key, previous.get(key)) for key in PUBLIC_KEYS}
        same_account = all(merged.get(key) == previous.get(key) for key in ("host", "username"))
        supplied = settings.get("password")
        merged["password"] = str(supplied) if supplied else (previous.get("password", "") if same_account else "")
        validated = _validate(merged)
        storage = "session"
        if validated["password"]:
            try:
                _write_secret(_secret_account(directory, validated), validated["password"])
                storage = "keychain"
            except (OSError, ValueError):
                pass
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        path = directory / "settings.json"
        temporary = directory / ".settings.tmp"
        public = {key: validated[key] for key in PUBLIC_KEYS}
        public["password_storage"] = storage
        descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(public, stream, indent=2)
                stream.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        _PASSWORDS[_config_key(directory)] = validated["password"]
        _STORAGE[_config_key(directory)] = storage


def clear_password(config_dir: Path) -> None:
    with _LOCK:
        current = load_settings(config_dir)
        if current.get("password_storage") == "keychain":
            try:
                _delete_secret(_secret_account(config_dir, current))
            except (OSError, ValueError):
                raise DeliveryError("The saved Keychain password could not be removed. Open macOS Keychain Access and remove the com.leafline.smtp entry.") from None
        _PASSWORDS.pop(_config_key(config_dir), None)
        _STORAGE[_config_key(config_dir)] = "session"


def build_message(epub_bytes: bytes, filename: str, title: str, settings: dict) -> EmailMessage:
    config = _validate(settings)
    if not epub_bytes:
        raise DeliveryError("The EPUB is empty. Export it again before sending.")
    if len(epub_bytes) > MAX_ATTACHMENT_BYTES:
        raise DeliveryError("This EPUB is too large for email delivery. Download it and use Amazon’s Send to Kindle website instead.")
    filename = Path(str(filename)).name
    filename = re.sub(r"[\x00-\x1f\x7f]", "", filename)[:180] or "book.epub"
    if not filename.lower().endswith(".epub"):
        filename += ".epub"
    subject = re.sub(r"[\r\n\x00-\x1f\x7f]", " ", str(title or "Read Elsewhere reading"))[:200]
    message = EmailMessage()
    message["From"] = config["sender"]
    message["To"] = config["kindle_address"]
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=config["sender"].rsplit("@", 1)[1])
    message.set_content("Sent from Read Elsewhere. The attached EPUB is ready for Kindle conversion.")
    message.add_attachment(epub_bytes, maintype="application", subtype="epub+zip", filename=filename)
    return message


def send_epub(epub_bytes: bytes, filename: str, title: str, settings: dict) -> dict:
    config = _validate(settings, require_password=True)
    message = build_message(epub_bytes, filename, title, config)
    context = ssl.create_default_context()
    try:
        import certifi
        context.load_verify_locations(certifi.where())
    except ImportError:
        pass
    try:
        if config["security"] == "ssl":
            connection = smtplib.SMTP_SSL(config["host"], config["port"], timeout=30, context=context)
        else:
            connection = smtplib.SMTP(config["host"], config["port"], timeout=30)
        with connection as smtp:
            smtp.ehlo()
            if config["security"] == "starttls":
                smtp.starttls(context=context)
                smtp.ehlo()
            smtp.login(config["username"], config["password"])
            refused = smtp.send_message(message, from_addr=config["sender"], to_addrs=[config["kindle_address"]])
            if refused:
                raise DeliveryError("Your mail provider did not accept the Kindle recipient. Check the address in Kindle setup.")
    except DeliveryError:
        raise
    except smtplib.SMTPAuthenticationError:
        raise DeliveryError("Your mail provider rejected the login. Use an app password if your provider requires one, and check your SMTP username.") from None
    except smtplib.SMTPRecipientsRefused:
        raise DeliveryError("Your mail provider rejected the Kindle address. Check it in Kindle setup.") from None
    except smtplib.SMTPNotSupportedError:
        raise DeliveryError("The mail server does not support the required secure login. Check the SMTP port and TLS setting.") from None
    except (smtplib.SMTPException, OSError):
        raise DeliveryError("Email delivery could not be confirmed. Check your connection and SMTP settings. Before retrying, check your Kindle to avoid duplicate copies.") from None
    return {"status": "accepted", "recipient": config["kindle_address"],
            "message": "Your mail server accepted the EPUB. Amazon still needs to process it; check your Kindle library and any verification email. Make sure your sender address is on Amazon’s approved list."}
