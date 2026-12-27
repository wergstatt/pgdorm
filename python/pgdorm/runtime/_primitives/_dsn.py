"""PostgreSQL multi-host DSN parser and credential redactor."""

from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

_VALID_SCHEMES = frozenset({"postgresql", "postgres"})
_VALID_SSLMODES = frozenset({"disable", "allow", "prefer", "require", "verify-ca", "verify-full"})
_VALID_SSLNEG = frozenset({"postgres", "direct"})
_VALID_CB = frozenset({"disable", "prefer", "require"})
_VALID_TSA = frozenset({"any", "read-write", "read-only", "primary", "standby", "prefer-standby"})


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedHost:
    host: str
    port: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedDsn:
    hosts: tuple[ParsedHost, ...]
    user: str
    password: str | None
    database: str
    sslmode: str
    sslrootcert: str | None
    sslcert: str | None
    sslkey: str | None
    sslnegotiation: str
    channel_binding: str
    target_session_attrs: str
    connect_timeout: float | None
    application_name: str | None
    options: str | None


def _parse_host_port(item: str) -> ParsedHost:
    if not item:
        raise ValueError("Empty host entry in PostgreSQL DSN")
    if item.startswith("["):
        end = item.find("]")
        if end < 0:
            raise ValueError(f"Malformed IPv6 host in DSN: {item!r}")
        host = item[1:end]
        rest = item[end + 1 :]
        if not rest:
            return ParsedHost(host=host, port=5432)
        if not rest.startswith(":"):
            raise ValueError(f"Malformed IPv6 host/port in DSN: {item!r}")
        return ParsedHost(host=host, port=_parse_port(rest[1:]))
    if ":" in item:
        host, port_s = item.rsplit(":", 1)
        return ParsedHost(host=host or "127.0.0.1", port=_parse_port(port_s))
    return ParsedHost(host=item, port=5432)


def _parse_port(raw: str) -> int:
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid port in PostgreSQL DSN: {raw!r}") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"Port out of range in PostgreSQL DSN: {port}")
    return port


def _parse_authority(netloc: str) -> tuple[str, str | None, tuple[ParsedHost, ...]]:
    if "@" in netloc:
        userinfo, hostpart = netloc.rsplit("@", 1)
        if ":" in userinfo:
            raw_user, raw_pw = userinfo.split(":", 1)
            user = unquote(raw_user)
            password: str | None = unquote(raw_pw)
        else:
            user = unquote(userinfo)
            password = None
    else:
        user = ""
        password = None
        hostpart = netloc
    if not hostpart:
        raise ValueError("Missing host in PostgreSQL DSN")
    hosts = tuple(_parse_host_port(h.strip()) for h in hostpart.split(","))
    return user, password, hosts


def _query_one(qs: dict[str, list[str]], key: str) -> str | None:
    vals = qs.get(key)
    if not vals:
        return None
    return vals[-1]


def _validate_choice(name: str, value: str, valid: frozenset[str]) -> str:
    if value not in valid:
        raise ValueError(f"Invalid {name}={value!r} in PostgreSQL DSN")
    return value


def _parse_timeout(raw: str | None) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid connect_timeout={raw!r} in PostgreSQL DSN") from exc
    if val <= 0:
        raise ValueError(f"connect_timeout must be > 0, got {val}")
    return val


def parse_dsn(dsn: str) -> ParsedDsn:
    if not isinstance(dsn, str) or "://" not in dsn:
        raise ValueError(f"Invalid PostgreSQL DSN: {dsn!r}")
    parsed = urlparse(dsn)
    if parsed.scheme not in _VALID_SCHEMES:
        raise ValueError(f"Unsupported PostgreSQL DSN scheme: {parsed.scheme!r}")
    user, password, hosts = _parse_authority(parsed.netloc)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    if not user:
        user = _query_one(qs, "user") or "postgres"
    if password is None:
        password = _query_one(qs, "password")
    database = unquote(parsed.path.lstrip("/")) or _query_one(qs, "dbname") or user

    sslmode = _validate_choice("sslmode", _query_one(qs, "sslmode") or "prefer", _VALID_SSLMODES)
    sslnegotiation = _validate_choice(
        "sslnegotiation",
        _query_one(qs, "sslnegotiation") or "postgres",
        _VALID_SSLNEG,
    )
    channel_binding = _validate_choice(
        "channel_binding",
        _query_one(qs, "channel_binding") or "prefer",
        _VALID_CB,
    )
    tsa = _validate_choice(
        "target_session_attrs",
        _query_one(qs, "target_session_attrs") or "any",
        _VALID_TSA,
    )
    return ParsedDsn(
        hosts=hosts,
        user=user,
        password=password,
        database=database,
        sslmode=sslmode,
        sslrootcert=_query_one(qs, "sslrootcert"),
        sslcert=_query_one(qs, "sslcert"),
        sslkey=_query_one(qs, "sslkey"),
        sslnegotiation=sslnegotiation,
        channel_binding=channel_binding,
        target_session_attrs=tsa,
        connect_timeout=_parse_timeout(_query_one(qs, "connect_timeout")),
        application_name=_query_one(qs, "application_name"),
        options=_query_one(qs, "options"),
    )


def redact_dsn(dsn: str) -> str:
    """Return a display-safe DSN with any password replaced by '***'."""
    try:
        parsed = urlparse(dsn)
    except ValueError:
        return "<invalid-dsn>"
    if "@" not in parsed.netloc:
        return dsn
    userinfo, hostpart = parsed.netloc.rsplit("@", 1)
    if ":" not in userinfo:
        return dsn
    user = userinfo.split(":", 1)[0]
    return urlunparse(parsed._replace(netloc=f"{user}:***@{hostpart}"))
