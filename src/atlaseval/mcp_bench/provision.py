"""Provision a one-use test deployment. Never reuse a real service's credentials."""

import datetime as dt
import ipaddress
import os
import secrets
from pathlib import Path

from ..storage import write_json
from .protocol import DEFAULT_HOST, DEFAULT_IP, VERSION, validate_host


def private_file(path: Path, value: bytes) -> None:
    with path.open("xb") as file:
        os.chmod(path, 0o600)
        file.write(value)


def initialize(root: Path, *, host=DEFAULT_HOST, address=DEFAULT_IP, port=8443) -> dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    validate_host(host, address, port)
    now = dt.datetime.now(dt.UTC)

    def issue(name, authority=None):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(authority[1].subject if authority else subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=2))
            .add_extension(
                x509.BasicConstraints(
                    ca=authority is None, path_length=0 if not authority else None
                ),
                True,
            )
        )
        if authority:
            san = (
                x509.IPAddress(ipaddress.ip_address(address))
                if host == address
                else x509.DNSName(host)
            )
            builder = builder.add_extension(
                x509.SubjectAlternativeName([san]), False
            ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        return key, builder.sign(authority[0] if authority else key, hashes.SHA256())

    ca = issue("AtlasEval temporary fixture root")
    pair = issue("AtlasEval MCP fixture", ca)
    signing_key = ed25519.Ed25519PrivateKey.generate()
    config = {
        "version": VERSION,
        "session": secrets.token_hex(16),
        "public_key": signing_key.public_key().public_bytes_raw().hex(),
        "host": host,
        "address": address,
        "port": port,
    }
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    client, service = root / "client", root / "service"
    token = secrets.token_urlsafe(32).encode()
    for side in (service, client):
        side.mkdir(mode=0o700)
        private_file(side / "token", token)
        write_json(side / "settings.json", config)
    pem = serialization.Encoding.PEM
    private_file(service / "server.pem", pair[1].public_bytes(pem))
    private_file(
        service / "server.key",
        pair[0].private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    )
    private_file(service / "signing.key", signing_key.private_bytes_raw())
    private_file(client / "ca.pem", ca[1].public_bytes(pem))
    # The CA private key is discarded, not saved to either machine.
    return {key: config[key] for key in ("version", "session", "public_key")}
