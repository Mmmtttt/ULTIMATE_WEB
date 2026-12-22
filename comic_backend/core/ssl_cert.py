"""
Self-signed SSL certificate management.

Generates and persists self-signed certificates for local HTTPS.
Certificates are stored under APP_CONFIG_DIR/ssl/.

The cryptography library is imported lazily so that platforms without
it (e.g. Android Chaquopy) can still import this module as long as
certificate generation is not triggered.
"""

from __future__ import annotations

import os
import socket
import ssl
import tempfile
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Network
from pathlib import Path
from typing import List, Optional, Tuple

from core.config_paths import APP_CONFIG_DIR
from core.startup_lock import startup_lock


SSL_DIR_NAME = "ssl"
CERT_FILENAME = "cert.pem"
KEY_FILENAME = "key.pem"
CERT_VALIDITY_DAYS = 3650  # ~10 years
RENEW_BEFORE = timedelta(days=30)
LAN_NETWORKS = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))

_cryptography_available: Optional[bool] = None


def _check_cryptography() -> bool:
    global _cryptography_available
    if _cryptography_available is not None:
        return _cryptography_available
    try:
        import cryptography  # noqa: F401
        _cryptography_available = True
    except Exception:
        _cryptography_available = False
    return _cryptography_available


def get_ssl_dir() -> str:
    """Return the absolute path to the SSL certificate directory."""
    return os.path.abspath(os.path.join(APP_CONFIG_DIR, SSL_DIR_NAME))


def get_cert_path() -> str:
    return os.path.join(get_ssl_dir(), CERT_FILENAME)


def get_key_path() -> str:
    return os.path.join(get_ssl_dir(), KEY_FILENAME)


def _collect_san_names() -> List[str]:
    """Collect Subject Alternative Names for the certificate."""
    names = {"localhost", "127.0.0.1", "0.0.0.0"}

    try:
        hostname = socket.gethostname()
        if hostname:
            names.add(hostname)
    except Exception:
        pass

    try:
        fqdn = socket.getfqdn()
        if fqdn:
            names.add(fqdn)
    except Exception:
        pass

    try:
        _, _, ip_addresses = socket.gethostbyname_ex(socket.gethostname())
        for ip in ip_addresses:
            if ip:
                names.add(ip)
    except Exception:
        pass

    # The hostname can resolve only to loopback on Linux. UDP connect selects
    # a local address without sending a packet or requiring Internet access.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            names.add(probe.getsockname()[0])
    except OSError:
        pass
    return sorted(names)


def _looks_like_ip(value: str) -> bool:
    if not value:
        return False
    parts = value.split(".")
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return True
    return False


def _generate_private_key():
    """Generate a 2048-bit RSA private key."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    return rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )


def _generate_self_signed_cert(private_key, san_names: List[str]):
    """Generate a self-signed X.509 certificate."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "ULTIMATE_WEB"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ULTIMATE_WEB"),
        x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "Self-Signed"),
    ])

    now = datetime.now(timezone.utc)
    cert_builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=CERT_VALIDITY_DAYS))
    )

    # 标记为 CA 证书，浏览器才允许将其作为受信任根使用
    cert_builder = cert_builder.add_extension(
        x509.BasicConstraints(ca=True, path_length=None),
        critical=True,
    )

    if san_names:
        san_entries = []
        for name in san_names:
            if _looks_like_ip(name):
                try:
                    from ipaddress import ip_address
                    san_entries.append(x509.IPAddress(ip_address(name)))
                except Exception:
                    san_entries.append(x509.DNSName(name))
            else:
                san_entries.append(x509.DNSName(name.encode("idna").decode("ascii")))
        cert_builder = cert_builder.add_extension(
            x509.SubjectAlternativeName(san_entries),
            critical=False,
        )

    cert = cert_builder.sign(private_key, hashes.SHA256())
    return cert


def _validate_pair(cert_path, key_path):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path, password=lambda: b"")


def _write_pem_files(cert, private_key, cert_path: str, key_path: str) -> None:
    """Validate the staged pair before replacing any live file."""
    from cryptography.hazmat.primitives import serialization
    cp, kp = Path(cert_path), Path(key_path)
    cp.parent.mkdir(parents=True, exist_ok=True)
    kp.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cp.parent) as staging:
        staged_cert = Path(staging) / CERT_FILENAME
        staged_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        if private_key is None:
            _validate_pair(staged_cert, kp)
        else:
            with tempfile.TemporaryDirectory(dir=kp.parent) as key_staging:
                staged_key = Path(key_staging) / KEY_FILENAME
                staged_key.write_bytes(private_key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                    serialization.NoEncryption(),
                ))
                if os.name != "nt":
                    staged_key.chmod(0o600)
                _validate_pair(staged_cert, staged_key)
                os.replace(staged_key, kp)
        os.replace(staged_cert, cp)


def _managed_pair_is_current(cp, kp, names):
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.x509.oid import NameOID
    from ipaddress import IPv4Address

    try:
        cert = x509.load_pem_x509_certificate(Path(cp).read_bytes())
    except (FileNotFoundError, ValueError):
        return False
    # Respect user-provided PEM pairs even when installed in the default directory.
    if cert.issuer != cert.subject or not any(
        attr.value == "ULTIMATE_WEB" for attr in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    ):
        _validate_pair(cp, kp)
        return True
    try:
        _validate_pair(cp, kp)
        cert.verify_directly_issued_by(cert)
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (FileNotFoundError, ssl.SSLError, InvalidSignature, x509.ExtensionNotFound, ValueError):
        return False
    now = datetime.now(timezone.utc)
    if hasattr(cert, "not_valid_after_utc"):
        start, end = cert.not_valid_before_utc, cert.not_valid_after_utc
    else:  # cryptography 41
        start = cert.not_valid_before.replace(tzinfo=timezone.utc)
        end = cert.not_valid_after.replace(tzinfo=timezone.utc)
    if not start <= now < end - RENEW_BEFORE:
        return False
    ips = set(san.get_values_for_type(x509.IPAddress))
    required = {IPv4Address("127.0.0.1")}
    for name in names:
        if _looks_like_ip(name):
            addr = IPv4Address(name)
            if any(addr in network for network in LAN_NETWORKS):
                required.add(addr)
    return required <= ips and "localhost" in san.get_values_for_type(x509.DNSName)


def cert_files_exist(cert_path: Optional[str] = None, key_path: Optional[str] = None) -> bool:
    """Check if both certificate and key files exist."""
    cp = cert_path or get_cert_path()
    kp = key_path or get_key_path()
    return os.path.isfile(cp) and os.path.isfile(kp)


def generate_self_signed_cert(cert_path: Optional[str] = None,
                              key_path: Optional[str] = None) -> Tuple[str, str]:
    """
    Generate a self-signed certificate and write it to disk.

    Returns (cert_path, key_path).
    Raises RuntimeError if the cryptography library is not available.
    """
    if not _check_cryptography():
        raise RuntimeError("cryptography library is not available; cannot generate SSL certificate")

    cp = cert_path or get_cert_path()
    kp = key_path or get_key_path()

    os.makedirs(os.path.dirname(cp), exist_ok=True)

    private_key = _generate_private_key()
    san_names = _collect_san_names()
    cert = _generate_self_signed_cert(private_key, san_names)
    _write_pem_files(cert, private_key, cp, kp)
    return cp, kp


def ensure_ssl_cert(cert_path: Optional[str] = None,
                    key_path: Optional[str] = None,
                    auto_generate: bool = True) -> Optional[Tuple[str, str]]:
    """Only auto-maintain the application's own default certificate."""
    cp = cert_path or get_cert_path()
    kp = key_path or get_key_path()

    if cert_path or key_path or not auto_generate or not _check_cryptography():
        if bool(cert_path) != bool(key_path) or not cert_files_exist(cp, kp):
            return None
        _validate_pair(cp, kp)
        return cp, kp

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    with startup_lock(Path(get_ssl_dir()) / ".generation.lock"):
        names = _collect_san_names()
        if _managed_pair_is_current(cp, kp, names):
            return cp, kp
        # Renewal normally replaces only the certificate. Readers never see
        # a mismatched pair during an address change.
        try:
            key = serialization.load_pem_private_key(Path(kp).read_bytes(), password=None)
        except (FileNotFoundError, ValueError, TypeError):
            key = None
        reuse = isinstance(key, rsa.RSAPrivateKey) and key.key_size >= 2048
        if not reuse:
            key = _generate_private_key()
        cert = _generate_self_signed_cert(key, names)
        _write_pem_files(cert, None if reuse else key, cp, kp)
        return cp, kp


def get_ssl_context_tuple(cert_path: Optional[str] = None,
                          key_path: Optional[str] = None,
                          auto_generate: bool = True) -> Tuple[str, str]:
    """
    Return a (cert_path, key_path) tuple suitable for Flask ssl_context.

    Never silently serve plaintext when HTTPS was requested.
    """
    pair = ensure_ssl_cert(cert_path, key_path, auto_generate)
    if not pair:
        raise RuntimeError("HTTPS 证书不可用，请检查证书和私钥路径、自动生成设置及 cryptography 依赖")
    return pair
