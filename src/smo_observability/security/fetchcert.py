"""Read the certificate a server presents, so an operator can confirm it and trust it.

This is the only place the connector opens a TLS connection without verifying it, and it reads nothing but the
certificate: no request is sent, no token is used. The operator compares the SHA-256 fingerprint with the one the
management system shows before the certificate is trusted. All data
connections keep full verification (chain, validity, host name).
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import socket
import ssl
import tempfile
from typing import Optional
from urllib.parse import urlsplit


def _decode(der: bytes) -> dict:
    pem = ssl.DER_cert_to_PEM_cert(der)
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(pem)
        return ssl._ssl._test_decode_cert(path)   # stdlib helper, no extra dependency
    finally:
        os.unlink(path)


def _name(rdns) -> str:
    return ", ".join(f"{k}={v}" for rdn in rdns or () for k, v in rdn)


def _fp(der: bytes) -> str:
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def _host_matches(host: str, sans: list[tuple[str, str]]) -> bool:
    try:
        ip = ipaddress.ip_address(host)
        return any(k == "IP Address" and ipaddress.ip_address(v.strip()) == ip for k, v in sans)
    except ValueError:
        pass
    h = host.lower().rstrip(".")
    for k, v in sans:
        if k != "DNS":
            continue
        v = v.lower().rstrip(".")
        if v == h or (v.startswith("*.") and h.count(".") == v.count(".") and h.endswith(v[1:])):
            return True
    return False


def _describe(der: bytes) -> dict:
    d = _decode(der)
    return {"subject": _name(d.get("subject")), "issuer": _name(d.get("issuer")),
            "not_before": d.get("notBefore"), "not_after": d.get("notAfter"),
            "subject_alt_names": [f"{k}:{v}" for k, v in d.get("subjectAltName", ())],
            "sha256_fingerprint": _fp(der), "self_signed": d.get("subject") == d.get("issuer"),
            "_sans": list(d.get("subjectAltName", ()))}


def _der(cert) -> bytes:
    """DER bytes of a certificate from get_unverified_chain (bytes on 3.13+, _ssl.Certificate on 3.10-3.12)."""
    if isinstance(cert, bytes):
        return cert
    import _ssl                                  # CPython's own module; ENCODING_DER is not re-exported by ssl
    return cert.public_bytes(_ssl.ENCODING_DER)


def fetch(url: str, timeout: float = 10.0) -> dict:
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        raise ValueError("give an https URL, e.g. https://smo.example")
    host, port = u.hostname, u.port or 443
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                 # read the certificate only; see the module docstring
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as tls:
            leaf = tls.getpeercert(binary_form=True)
            chain: Optional[list] = None
            # Python 3.13+: public method. 3.10-3.12 (the image ran 3.12 until 0.2.3): the same method on the internal SSL
            # object. Without either, only the server certificate can be offered for trust.
            get_chain = (getattr(tls, "get_unverified_chain", None)
                         or getattr(getattr(tls, "_sslobj", None), "get_unverified_chain", None))
            if get_chain:
                chain = [_der(c) for c in (get_chain() or [])]
    if not leaf:
        raise ValueError("the server presented no certificate")
    leaf_info = _describe(leaf)
    anchor_der, anchor_kind = leaf, "server certificate (pinned; trust it again when the server's certificate is renewed)"
    if chain and len(chain) > 1:
        top = _describe(chain[-1])
        if top["self_signed"]:
            anchor_der, anchor_kind = chain[-1], "CA certificate sent by the server (survives server certificate renewal)"
    elif leaf_info["self_signed"]:
        anchor_kind = "self-signed server certificate"
    anchor = _describe(anchor_der) if anchor_der is not leaf else leaf_info
    host_ok = _host_matches(host, leaf_info.pop("_sans"))
    anchor.pop("_sans", None)
    out = {"url": f"https://{host}:{port}", "server_certificate": leaf_info, "to_trust": {**anchor, "kind": anchor_kind},
           "pem": ssl.DER_cert_to_PEM_cert(anchor_der), "host_name_matches": host_ok}
    if not host_ok:
        out["warning"] = (f"'{host}' is not in the server certificate; connections will fail verification. Use a "
                          f"name or address listed in subject_alt_names.")
    return out
