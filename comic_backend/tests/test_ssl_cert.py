import os
import ssl
import subprocess
import sys
from ipaddress import IPv4Address
from pathlib import Path

import pytest
from cryptography import x509

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from core import ssl_cert


@pytest.fixture
def names(tmp_path, monkeypatch):
    monkeypatch.setattr(ssl_cert, "APP_CONFIG_DIR", str(tmp_path))
    addresses = ["localhost", "127.0.0.1", "192.168.5.23"]
    monkeypatch.setattr(ssl_cert, "_collect_san_names", lambda: list(addresses))
    return addresses


def pair():
    paths = ssl_cert.get_ssl_context_tuple()
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(*paths)
    return tuple(map(Path, paths))


def test_lan_renewal_reuses_key_and_ignores_unrelated_changes(names):
    cp, kp = pair()
    original = cp.read_bytes(), kp.read_bytes()
    names.append("198.19.0.1")
    pair()
    assert (cp.read_bytes(), kp.read_bytes()) == original
    names[2] = "192.168.5.24"
    pair()
    assert cp.read_bytes() != original[0]
    assert kp.read_bytes() == original[1]
    cert = x509.load_pem_x509_certificate(cp.read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert IPv4Address(names[2]) in san.get_values_for_type(x509.IPAddress)
    current = cp.read_bytes()
    names.remove("192.168.5.24")
    pair()
    assert cp.read_bytes() == current


def test_expiring_cert_is_renewed(names, monkeypatch):
    with monkeypatch.context() as mp:
        mp.setattr(ssl_cert, "CERT_VALIDITY_DAYS", 3)
        cp, _ = pair()
        old = cp.read_bytes()
    pair()
    assert cp.read_bytes() != old


@pytest.mark.parametrize("problem", ["broken_cert", "broken_key", "missing_key", "mismatch"])
def test_repair_pair(names, tmp_path, problem):
    cp, kp = pair()
    if problem == "broken_cert":
        cp.write_bytes(b"not a certificate")
    elif problem == "broken_key":
        kp.write_bytes(b"not a key")
    elif problem == "missing_key":
        kp.unlink()
    else:
        ssl_cert.generate_self_signed_cert(str(tmp_path / "other.pem"), str(kp))
    pair()


def test_custom_and_disabled_pairs_are_not_replaced(names, tmp_path):
    cp, kp = pair()
    original = cp.read_bytes(), kp.read_bytes()
    names.append("10.0.0.5")
    ssl_cert.get_ssl_context_tuple(str(cp), str(kp))
    ssl_cert.get_ssl_context_tuple(auto_generate=False)
    assert (cp.read_bytes(), kp.read_bytes()) == original
    missing = tmp_path / "absent.pem"
    with pytest.raises(RuntimeError):
        ssl_cert.get_ssl_context_tuple(str(missing), str(kp))
    assert not missing.exists()
    assert kp.read_bytes() == original[1]


def test_concurrent_first_launch_uses_one_pair(names, tmp_path):
    env = dict(os.environ, ULTIMATE_CONFIG_DIR=str(tmp_path),
               SERVER_CONFIG_PATH=str(tmp_path / "server_config.json"),
               THIRD_PARTY_CONFIG_PATH=str(tmp_path / "third_party_config.json"))
    code = """
from core import ssl_cert
import hashlib, pathlib, ssl
ssl_cert._collect_san_names = lambda: ['localhost', '127.0.0.1', '192.168.5.23']
cp, kp = ssl_cert.get_ssl_context_tuple()
ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cp, kp)
print(hashlib.sha256(pathlib.Path(cp).read_bytes()).hexdigest())
"""
    workers = [subprocess.Popen([sys.executable, "-c", code], cwd=BACKEND, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)]
    results = [worker.communicate(timeout=30) for worker in workers]
    assert all(worker.returncode == 0 for worker in workers), results
    assert len({out.strip().splitlines()[-1] for out, _ in results}) == 1
    pair()
