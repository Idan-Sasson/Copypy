"""
Local Root CA and LAN HTTPS certificate generator for Copypy.
iPadOS Safari requires HTTPS (Secure Context) for both PWA installation
and the Async Clipboard API on non-localhost addresses.
"""

from __future__ import annotations

import datetime
import ipaddress
import socket
from pathlib import Path
from typing import List, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


CERTS_DIR = Path(__file__).parent / "certs"
CA_CERT_PATH = CERTS_DIR / "copypy-ca.crt"
CA_KEY_PATH = CERTS_DIR / "copypy-ca.key"
SERVER_CERT_PATH = CERTS_DIR / "server.crt"
SERVER_KEY_PATH = CERTS_DIR / "server.key"


def _is_rfc1918_lan(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
        return (
            addr in ipaddress.ip_network("192.168.0.0/16")
            or addr in ipaddress.ip_network("10.0.0.0/8")
            or addr in ipaddress.ip_network("172.16.0.0/12")
        )
    except ValueError:
        return False


def get_local_ips() -> List[str]:
    """Detect non-loopback IPv4 addresses for this machine, prioritizing LAN Wi-Fi IPs over Tailscale 100.x."""
    ips: List[str] = []

    # Primary outbound interface IP (most reliable for LAN Wi-Fi)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary_ip = s.getsockname()[0]
            if primary_ip and not primary_ip.startswith("127."):
                ips.append(primary_ip)
    except OSError:
        pass

    # Additional host interface IPs
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass

    # Always prefer real RFC1918 LAN IPs (192.168.x.x / 10.x.x.x / 172.16-31.x.x) ahead of Tailscale 100.x
    lan_first = [ip for ip in ips if _is_rfc1918_lan(ip)]
    other = [ip for ip in ips if not _is_rfc1918_lan(ip)]
    return lan_first + other


def _generate_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _ensure_ca() -> Tuple[x509.Certificate, rsa.RSAPrivateKey]:
    CERTS_DIR.mkdir(parents=True, exist_ok=True)

    if CA_CERT_PATH.exists() and CA_KEY_PATH.exists():
        ca_cert = x509.load_pem_x509_certificate(CA_CERT_PATH.read_bytes())
        ca_key = serialization.load_pem_private_key(CA_KEY_PATH.read_bytes(), password=None)
        return ca_cert, ca_key  # type: ignore[return-value]

    ca_key = _generate_key()
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Copypy Local"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Copypy Local Root CA"),
        ]
    )

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    CA_KEY_PATH.write_bytes(
        ca_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    CA_CERT_PATH.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    return ca_cert, ca_key


def _cert_covers_ips(cert: x509.Certificate, required_ips: List[str]) -> bool:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        existing = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
        now = datetime.datetime.now(datetime.timezone.utc)
        not_after = cert.not_valid_after_utc
        if not_after < now + datetime.timedelta(days=7):
            return False
        return all(ip in existing for ip in required_ips)
    except Exception:
        return False


def ensure_certificates() -> Tuple[Path, Path, Path, List[str]]:
    """
    Ensure a valid Root CA and LAN server certificate exist.
    Returns (server_cert_path, server_key_path, ca_cert_path, local_ips).
    """
    ca_cert, ca_key = _ensure_ca()
    local_ips = get_local_ips()
    required_ips = ["127.0.0.1"] + local_ips

    if SERVER_CERT_PATH.exists() and SERVER_KEY_PATH.exists():
        try:
            existing_cert = x509.load_pem_x509_certificate(SERVER_CERT_PATH.read_bytes())
            if _cert_covers_ips(existing_cert, required_ips):
                return SERVER_CERT_PATH, SERVER_KEY_PATH, CA_CERT_PATH, local_ips
        except Exception:
            pass

    server_key = _generate_key()
    hostname = socket.gethostname()
    primary_cn = local_ips[0] if local_ips else "localhost"

    san_entries: List[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.DNSName(hostname),
        x509.DNSName(f"{hostname}.local"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    for ip in local_ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass

    now = datetime.datetime.now(datetime.timezone.utc)
    # Apple iOS/iPadOS requires leaf TLS certificates to have validity <= 398 days
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Copypy Local"),
                    x509.NameAttribute(NameOID.COMMON_NAME, primary_cn),
                ]
            )
        )
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    SERVER_KEY_PATH.write_bytes(
        server_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    SERVER_CERT_PATH.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    return SERVER_CERT_PATH, SERVER_KEY_PATH, CA_CERT_PATH, local_ips
