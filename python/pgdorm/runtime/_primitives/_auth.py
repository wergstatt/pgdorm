"""Pure-Python PostgreSQL 18+ TLS (ALPN & SSLRequest), SCRAM-SHA-256(+PLUS), and OAUTHBEARER."""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import secrets
import socket
import ssl
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pgdorm.runtime._primitives._dsn import ParsedDsn, ParsedHost
from pgdorm.runtime._primitives._wire_types import (
    HandshakeResult,
    PgErrorFields,
    parse_error_fields,
)

_U32 = struct.Struct("!I")
_I32 = struct.Struct("!i")
_HDR = struct.Struct("!BI")
_SSL_REQUEST_BYTES = struct.pack("!II", 8, 80877103)
_MIN_PG_VERSION_NUM = 180_000

_SHA384_OIDS = (
    b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x01\x0c",
    b"\x06\x08\x2a\x86\x48\xce\x3d\x04\x03\x03",
)
_SHA512_OIDS = (
    b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x01\x0d",
    b"\x06\x08\x2a\x86\x48\xce\x3d\x04\x03\x04",
)


class _AuthTransportError(RuntimeError):
    """Internal transport/TLS error converted to WireTransportError at the pool boundary."""


class _AuthPgError(RuntimeError):
    """Internal PG ErrorResponse during startup converted to PostgresError at the pool boundary."""

    def __init__(self, fields: PgErrorFields) -> None:
        super().__init__(fields.message)
        self.fields = fields


@dataclass(frozen=True, kw_only=True, slots=True)
class HandshakeConfig:
    dsn: ParsedDsn
    password: str
    oauth_token: str | None = None
    application_name: str | None = None
    search_path_option: str | None = None
    startup_timeout_options: str | None = None
    tls_active: bool = False
    cert_der: bytes | None = None


def _frame(tag: int, payload: bytes) -> bytes:
    return _HDR.pack(tag, len(payload) + 4) + payload


def _parse_server_version_num(version_str: str) -> int:
    parts = version_str.split(maxsplit=1)[0].split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    except ValueError:
        return 0
    return major * 10_000 + minor


def _tls_server_end_point(cert_der: bytes) -> bytes:
    for oid in _SHA512_OIDS:
        if oid in cert_der:
            return hashlib.sha512(cert_der).digest()
    for oid in _SHA384_OIDS:
        if oid in cert_der:
            return hashlib.sha384(cert_der).digest()
    return hashlib.sha256(cert_der).digest()


def _build_ssl_context(dsn: ParsedDsn, *, alpn: bool) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if dsn.sslmode in ("verify-ca", "verify-full"):
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = dsn.sslmode == "verify-full"
        if dsn.sslrootcert and dsn.sslrootcert != "system":
            ctx.load_verify_locations(cafile=dsn.sslrootcert)
        else:
            ctx.load_default_certs()
    else:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if dsn.sslcert and dsn.sslkey:
        ctx.load_cert_chain(certfile=dsn.sslcert, keyfile=dsn.sslkey)
    if alpn:
        ctx.set_alpn_protocols(["postgresql"])
    return ctx


def _set_nodelay(transport: asyncio.BaseTransport) -> None:
    sock = transport.get_extra_info("socket")
    if sock is not None:
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


def _extract_peer_cert(transport: asyncio.BaseTransport) -> bytes | None:
    ssl_obj = transport.get_extra_info("ssl_object")
    if ssl_obj is None:
        return None
    cert = ssl_obj.getpeercert(binary_form=True)
    return cert if isinstance(cert, bytes) else None


async def _upgrade_to_tls(
    loop: asyncio.AbstractEventLoop,
    transport: asyncio.Transport,
    proto: asyncio.Protocol,
    dsn: ParsedDsn,
    host: str,
) -> tuple[asyncio.Transport, bytes | None]:
    ctx = _build_ssl_context(dsn, alpn=False)
    try:
        tls_transport = await loop.start_tls(
            transport,
            proto,
            ctx,
            server_hostname=host,
        )
    except (ssl.SSLError, OSError) as exc:
        raise _AuthTransportError(f"TLS handshake failed: {exc}") from exc
    if tls_transport is None:
        raise _AuthTransportError("TLS handshake failed: start_tls returned None")
    return tls_transport, _extract_peer_cert(tls_transport)


async def open_pg_transport[P: asyncio.Protocol](
    host_entry: ParsedHost,
    dsn: ParsedDsn,
    protocol_factory: Callable[[], P],
    *,
    read_one_byte: Callable[[P], Awaitable[int]],
) -> tuple[asyncio.Transport, P, bool, bytes | None]:
    """Open TCP transport and negotiate TLS according to sslmode and sslnegotiation."""
    loop = asyncio.get_running_loop()
    mode = dsn.sslmode
    if mode == "disable":
        transport, proto = await loop.create_connection(
            protocol_factory, host_entry.host, host_entry.port
        )
        _set_nodelay(transport)
        return transport, proto, False, None

    if dsn.sslnegotiation == "direct":
        ctx = _build_ssl_context(dsn, alpn=True)
        try:
            transport, proto = await loop.create_connection(
                protocol_factory,
                host_entry.host,
                host_entry.port,
                ssl=ctx,
                server_hostname=host_entry.host,
            )
        except (ssl.SSLError, OSError) as exc:
            raise _AuthTransportError(f"TLS handshake failed: {exc}") from exc
        _set_nodelay(transport)
        return transport, proto, True, _extract_peer_cert(transport)

    transport, proto = await loop.create_connection(
        protocol_factory, host_entry.host, host_entry.port
    )
    _set_nodelay(transport)
    transport.write(_SSL_REQUEST_BYTES)
    reply = await read_one_byte(proto)
    if reply == ord("S"):
        tls_transport, cert_der = await _upgrade_to_tls(
            loop, transport, proto, dsn, host_entry.host
        )
        return tls_transport, proto, True, cert_der
    if mode in ("require", "verify-ca", "verify-full"):
        transport.close()
        raise _AuthTransportError(f"Server does not support SSL/TLS (required by sslmode={mode!r})")
    return transport, proto, False, None


def _build_startup_packet(cfg: HandshakeConfig) -> bytes:
    pairs: list[tuple[str, str]] = [
        ("user", cfg.dsn.user),
        ("database", cfg.dsn.database),
        ("client_encoding", "UTF8"),
        ("DateStyle", "ISO, MDY"),
    ]
    app = cfg.application_name or cfg.dsn.application_name
    if app:
        pairs.append(("application_name", app))
    opt_parts: list[str] = []
    if cfg.dsn.options:
        opt_parts.append(cfg.dsn.options)
    if cfg.search_path_option:
        opt_parts.append(cfg.search_path_option)
    if cfg.startup_timeout_options:
        opt_parts.append(cfg.startup_timeout_options)
    if opt_parts:
        pairs.append(("options", " ".join(opt_parts)))
    body = b"".join(f"{k}\x00{v}\x00".encode() for k, v in pairs) + b"\x00"
    return _U32.pack(len(body) + 8) + _U32.pack(196608) + body


def _parse_sasl_mechanisms(payload: bytes) -> list[str]:
    mechs: list[str] = []
    pos = 4
    while pos < len(payload):
        nul = payload.find(0, pos)
        if nul <= pos:
            break
        mechs.append(payload[pos:nul].decode("ascii"))
        pos = nul + 1
    return mechs


def _choose_scram_mode(mechs: list[str], cfg: HandshakeConfig) -> tuple[bool, str]:
    can_plus = cfg.cert_der is not None and "SCRAM-SHA-256-PLUS" in mechs
    cb = cfg.dsn.channel_binding
    if cb == "require":
        if not can_plus:
            raise _AuthTransportError(
                "channel_binding=require requested but server/TLS does not support "
                "SCRAM-SHA-256-PLUS"
            )
        return True, "SCRAM-SHA-256-PLUS"
    use_plus = False if cb == "disable" else can_plus
    mech = "SCRAM-SHA-256-PLUS" if use_plus else "SCRAM-SHA-256"
    if mech not in mechs:
        raise _AuthTransportError(f"Unsupported SASL mechanisms: {mechs!r}")
    return use_plus, mech


def _scram_compute_final(
    *,
    password: str,
    client_first_bare: str,
    server_first: str,
    cb_data: bytes,
) -> tuple[bytes, bytes]:
    kv = dict(part.split("=", 1) for part in server_first.split(",") if "=" in part)
    s_nonce = kv.get("r", "")
    salt = base64.b64decode(kv.get("s", ""))
    iters = int(kv.get("i", "4096"))
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    c_val = base64.b64encode(cb_data).decode("ascii")
    client_final_no_proof = f"c={c_val},r={s_nonce}"
    auth_msg = f"{client_first_bare},{server_first},{client_final_no_proof}".encode()
    client_sig = hmac.new(stored_key, auth_msg, hashlib.sha256).digest()
    expected_server_sig = hmac.new(server_key, auth_msg, hashlib.sha256).digest()
    proof = bytes(a ^ b for a, b in zip(client_key, client_sig, strict=True))
    msg = f"{client_final_no_proof},p={base64.b64encode(proof).decode('ascii')}".encode("ascii")
    return msg, expected_server_sig


async def _do_sasl_auth(
    mechs: list[str],
    cfg: HandshakeConfig,
    send_fn: Callable[[bytes], None],
    read_msg_fn: Callable[[], Awaitable[tuple[int, bytes]]],
) -> bool:
    if cfg.oauth_token is not None and "OAUTHBEARER" in mechs:
        initial = f"n,,\x01auth=Bearer {cfg.oauth_token}\x01\x01".encode()
        send_fn(_frame(ord("p"), b"OAUTHBEARER\x00" + _I32.pack(len(initial)) + initial))
        return False

    use_plus, mech_name = _choose_scram_mode(mechs, cfg)
    if use_plus:
        assert cfg.cert_der is not None
        gs2 = "p=tls-server-end-point,,"
        cb_data = gs2.encode("ascii") + _tls_server_end_point(cfg.cert_der)
    else:
        gs2 = "n,,"
        cb_data = b"n,,"

    nonce = base64.b64encode(secrets.token_bytes(18)).decode("ascii")
    client_first_bare = f"n=,r={nonce}"
    client_first = f"{gs2}{client_first_bare}".encode("ascii")
    body = mech_name.encode("ascii") + b"\x00" + _I32.pack(len(client_first)) + client_first
    send_fn(_frame(ord("p"), body))

    tag, payload = await read_msg_fn()
    if tag == ord("E"):
        raise _AuthPgError(parse_error_fields(payload))
    if tag != ord("R") or _U32.unpack_from(payload, 0)[0] != 11:
        raise _AuthTransportError(f"Expected SASLContinue, got tag={tag!r}")
    client_final, expected_sig = _scram_compute_final(
        password=cfg.password,
        client_first_bare=client_first_bare,
        server_first=payload[4:].decode("utf-8"),
        cb_data=cb_data,
    )
    send_fn(_frame(ord("p"), client_final))

    tag2, payload2 = await read_msg_fn()
    if tag2 == ord("E"):
        raise _AuthPgError(parse_error_fields(payload2))
    if tag2 != ord("R") or _U32.unpack_from(payload2, 0)[0] != 12:
        raise _AuthTransportError(f"Expected SASLFinal, got tag={tag2!r}")
    server_final = payload2[4:].decode("utf-8")
    if server_final.startswith("v="):
        got_sig = base64.b64decode(server_final[2:])
        if not hmac.compare_digest(got_sig, expected_sig):
            raise _AuthTransportError("SCRAM server signature verification failed")
    return use_plus


async def _handle_auth_request(
    payload: bytes,
    cfg: HandshakeConfig,
    send_fn: Callable[[bytes], None],
    read_msg_fn: Callable[[], Awaitable[tuple[int, bytes]]],
) -> bool:
    auth_type = _U32.unpack_from(payload, 0)[0]
    if auth_type == 0:
        return False
    if auth_type == 3:
        send_fn(_frame(ord("p"), cfg.password.encode("utf-8") + b"\x00"))
        return False
    if auth_type == 5:
        salt = payload[4:8]
        h1 = hashlib.md5(cfg.password.encode() + cfg.dsn.user.encode()).hexdigest().encode()  # noqa: S324
        h2 = b"md5" + hashlib.md5(h1 + salt).hexdigest().encode() + b"\x00"  # noqa: S324
        send_fn(_frame(ord("p"), h2))
        return False
    if auth_type == 10:
        return await _do_sasl_auth(_parse_sasl_mechanisms(payload), cfg, send_fn, read_msg_fn)
    raise _AuthTransportError(f"Unsupported PostgreSQL auth method: {auth_type}")


async def run_startup_handshake(
    cfg: HandshakeConfig,
    send_fn: Callable[[bytes], None],
    read_msg_fn: Callable[[], Awaitable[tuple[int, bytes]]],
) -> HandshakeResult:
    """Execute PG v3 StartupMessage + Authentication + ParameterStatus + ReadyForQuery."""
    send_fn(_build_startup_packet(cfg))
    params: dict[str, str] = {}
    backend_pid = 0
    backend_secret = 0
    cb_active = False

    while True:
        tag, payload = await read_msg_fn()
        if tag == ord("R"):
            cb_active = await _handle_auth_request(payload, cfg, send_fn, read_msg_fn) or cb_active
        elif tag == ord("S"):
            parts = payload.split(b"\x00")
            if len(parts) >= 2:
                params[parts[0].decode("utf-8", errors="replace")] = parts[1].decode(
                    "utf-8", errors="replace"
                )
        elif tag == ord("K"):
            backend_pid, backend_secret = struct.unpack_from("!II", payload, 0)
        elif tag == ord("E"):
            raise _AuthPgError(parse_error_fields(payload))
        elif tag == ord("Z"):
            break

    server_version = params.get("server_version", "")
    raw_num = params.get("server_version_num", "")
    server_version_num = (
        int(raw_num) if raw_num.isdigit() else _parse_server_version_num(server_version)
    )
    if server_version_num and server_version_num < _MIN_PG_VERSION_NUM:
        raise _AuthPgError(
            PgErrorFields(
                sqlstate="0A000",
                message=(
                    f"pgdorm requires PostgreSQL 18+, got PostgreSQL {server_version} "
                    f"({server_version_num}); upgrade to postgres:19-alpine or PostgreSQL 18+"
                ),
            )
        )

    return HandshakeResult(
        server_version=server_version,
        server_version_num=server_version_num,
        backend_pid=backend_pid,
        backend_secret=backend_secret,
        tls_active=cfg.tls_active,
        channel_binding=cb_active,
        is_read_only=params.get("default_transaction_read_only", "").lower() == "on",
    )
