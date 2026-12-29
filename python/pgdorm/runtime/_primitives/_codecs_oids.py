"""PostgreSQL 18/19 built-in type OID registry for binary wire encoding & decoding."""

from collections.abc import Sequence
from functools import lru_cache

from pgdorm._compat import frozendict

STALE_PLAN_SQLSTATES: frozenset[str] = frozenset({"0A000", "26000"})

OID_BOOL = 16
OID_BYTEA = 17
OID_CHAR = 18
OID_NAME = 19
OID_INT8 = 20
OID_INT2 = 21
OID_INT2VECTOR = 22
OID_INT4 = 23
OID_REGPROC = 24
OID_TEXT = 25
OID_OID = 26
OID_TID = 27
OID_XID = 28
OID_CID = 29
OID_OIDVECTOR = 30
OID_JSON = 114
OID_POINT = 600
OID_BOX = 603
OID_CIDR = 650
OID_FLOAT4 = 700
OID_FLOAT8 = 701
OID_UNKNOWN = 705
OID_MACADDR = 829
OID_INET = 869
OID_MACADDR8 = 774
OID_BPCHAR = 1042
OID_VARCHAR = 1043
OID_DATE = 1082
OID_TIME = 1083
OID_TIMESTAMP = 1114
OID_TIMESTAMPTZ = 1184
OID_INTERVAL = 1186
OID_TIMETZ = 1266
OID_NUMERIC = 1700
OID_REGPROCEDURE = 2202
OID_REGOPER = 2203
OID_REGOPERATOR = 2204
OID_REGCLASS = 2205
OID_REGTYPE = 2206
OID_RECORD = 2249
OID_VOID = 2278
OID_UUID = 2950
OID_PG_LSN = 3220
OID_TSVECTOR = 3614
OID_TSQUERY = 3615
OID_REGCONFIG = 3734
OID_JSONB = 3802
OID_INT4RANGE = 3904
OID_NUMRANGE = 3906
OID_TSRANGE = 3908
OID_TSTZRANGE = 3910
OID_DATERANGE = 3912
OID_INT8RANGE = 3926
OID_JSONPATH = 4072
OID_INT4MULTIRANGE = 4451
OID_NUMMULTIRANGE = 4532
OID_TSMULTIRANGE = 4533
OID_TSTZMULTIRANGE = 4534
OID_DATEMULTIRANGE = 4535
OID_INT8MULTIRANGE = 4536
OID_XID8 = 5069
OID_OID8 = 6437

# Array OIDs
OID_BOOL_ARRAY = 1000
OID_BYTEA_ARRAY = 1001
OID_CHAR_ARRAY = 1002
OID_NAME_ARRAY = 1003
OID_INT2_ARRAY = 1005
OID_INT4_ARRAY = 1007
OID_TEXT_ARRAY = 1009
OID_TID_ARRAY = 1010
OID_XID_ARRAY = 1011
OID_OID_ARRAY = 1028
OID_BPCHAR_ARRAY = 1014
OID_VARCHAR_ARRAY = 1015
OID_INT8_ARRAY = 1016
OID_POINT_ARRAY = 1017
OID_BOX_ARRAY = 1020
OID_FLOAT4_ARRAY = 1021
OID_FLOAT8_ARRAY = 1022
OID_INET_ARRAY = 1041
OID_CIDR_ARRAY = 651
OID_JSON_ARRAY = 199
OID_DATE_ARRAY = 1182
OID_TIME_ARRAY = 1183
OID_TIMESTAMP_ARRAY = 1115
OID_TIMESTAMPTZ_ARRAY = 1185
OID_INTERVAL_ARRAY = 1187
OID_NUMERIC_ARRAY = 1231
OID_UUID_ARRAY = 2951
OID_PG_LSN_ARRAY = 3221
OID_TSVECTOR_ARRAY = 3643
OID_TSQUERY_ARRAY = 3645
OID_JSONB_ARRAY = 3807
OID_INT4RANGE_ARRAY = 3905
OID_NUMRANGE_ARRAY = 3907
OID_TSRANGE_ARRAY = 3909
OID_TSTZRANGE_ARRAY = 3911
OID_DATERANGE_ARRAY = 3913
OID_INT8RANGE_ARRAY = 3927
OID_XID8_ARRAY = 271
OID_OID8_ARRAY = 6442
OID_RECORD_ARRAY = 2287
OID_MACADDR_ARRAY = 1040
OID_MACADDR8_ARRAY = 775

ARRAY_TO_ELEM_OID: frozendict[int, int] = frozendict(
    {
        OID_BOOL_ARRAY: OID_BOOL,
        OID_BYTEA_ARRAY: OID_BYTEA,
        OID_CHAR_ARRAY: OID_CHAR,
        OID_NAME_ARRAY: OID_NAME,
        OID_INT2_ARRAY: OID_INT2,
        OID_INT4_ARRAY: OID_INT4,
        OID_TEXT_ARRAY: OID_TEXT,
        OID_TID_ARRAY: OID_TID,
        OID_XID_ARRAY: OID_XID,
        OID_OID_ARRAY: OID_OID,
        OID_BPCHAR_ARRAY: OID_BPCHAR,
        OID_VARCHAR_ARRAY: OID_VARCHAR,
        OID_INT8_ARRAY: OID_INT8,
        OID_POINT_ARRAY: OID_POINT,
        OID_BOX_ARRAY: OID_BOX,
        OID_FLOAT4_ARRAY: OID_FLOAT4,
        OID_FLOAT8_ARRAY: OID_FLOAT8,
        OID_INET_ARRAY: OID_INET,
        OID_CIDR_ARRAY: OID_CIDR,
        OID_JSON_ARRAY: OID_JSON,
        OID_DATE_ARRAY: OID_DATE,
        OID_TIME_ARRAY: OID_TIME,
        OID_TIMESTAMP_ARRAY: OID_TIMESTAMP,
        OID_TIMESTAMPTZ_ARRAY: OID_TIMESTAMPTZ,
        OID_INTERVAL_ARRAY: OID_INTERVAL,
        OID_NUMERIC_ARRAY: OID_NUMERIC,
        OID_UUID_ARRAY: OID_UUID,
        OID_PG_LSN_ARRAY: OID_PG_LSN,
        OID_TSVECTOR_ARRAY: OID_TSVECTOR,
        OID_TSQUERY_ARRAY: OID_TSQUERY,
        OID_JSONB_ARRAY: OID_JSONB,
        OID_INT4RANGE_ARRAY: OID_INT4RANGE,
        OID_NUMRANGE_ARRAY: OID_NUMRANGE,
        OID_TSRANGE_ARRAY: OID_TSRANGE,
        OID_TSTZRANGE_ARRAY: OID_TSTZRANGE,
        OID_DATERANGE_ARRAY: OID_DATERANGE,
        OID_INT8RANGE_ARRAY: OID_INT8RANGE,
        OID_XID8_ARRAY: OID_XID8,
        OID_OID8_ARRAY: OID_OID8,
        OID_RECORD_ARRAY: OID_RECORD,
        OID_MACADDR_ARRAY: OID_MACADDR,
        OID_MACADDR8_ARRAY: OID_MACADDR8,
    }
)

ELEM_TO_ARRAY_OID: frozendict[int, int] = frozendict({v: k for k, v in ARRAY_TO_ELEM_OID.items()})

RANGE_TO_SUBTYPE_OID: frozendict[int, int] = frozendict(
    {
        OID_INT4RANGE: OID_INT4,
        OID_INT8RANGE: OID_INT8,
        OID_NUMRANGE: OID_NUMERIC,
        OID_TSRANGE: OID_TIMESTAMP,
        OID_TSTZRANGE: OID_TIMESTAMPTZ,
        OID_DATERANGE: OID_DATE,
    }
)

MULTIRANGE_TO_RANGE_OID: frozendict[int, int] = frozendict(
    {
        OID_INT4MULTIRANGE: OID_INT4RANGE,
        OID_INT8MULTIRANGE: OID_INT8RANGE,
        OID_NUMMULTIRANGE: OID_NUMRANGE,
        OID_TSMULTIRANGE: OID_TSRANGE,
        OID_TSTZMULTIRANGE: OID_TSTZRANGE,
        OID_DATEMULTIRANGE: OID_DATERANGE,
    }
)

TYPE_NAME_TO_OID: frozendict[str, int] = frozendict(
    {
        "bool": OID_BOOL,
        "boolean": OID_BOOL,
        "bytea": OID_BYTEA,
        "char": OID_CHAR,
        "name": OID_NAME,
        "int2": OID_INT2,
        "smallint": OID_INT2,
        "int4": OID_INT4,
        "integer": OID_INT4,
        "int": OID_INT4,
        "int8": OID_INT8,
        "bigint": OID_INT8,
        "oid": OID_OID,
        "tid": OID_TID,
        "xid": OID_XID,
        "xid8": OID_XID8,
        "oid8": OID_OID8,
        "float4": OID_FLOAT4,
        "real": OID_FLOAT4,
        "float8": OID_FLOAT8,
        "double precision": OID_FLOAT8,
        "text": OID_TEXT,
        "varchar": OID_VARCHAR,
        "character varying": OID_VARCHAR,
        "bpchar": OID_BPCHAR,
        "character": OID_BPCHAR,
        "numeric": OID_NUMERIC,
        "decimal": OID_NUMERIC,
        "date": OID_DATE,
        "time": OID_TIME,
        "time without time zone": OID_TIME,
        "timestamp": OID_TIMESTAMP,
        "timestamp without time zone": OID_TIMESTAMP,
        "timestamptz": OID_TIMESTAMPTZ,
        "timestamp with time zone": OID_TIMESTAMPTZ,
        "interval": OID_INTERVAL,
        "uuid": OID_UUID,
        "json": OID_JSON,
        "jsonb": OID_JSONB,
        "jsonpath": OID_JSONPATH,
        "inet": OID_INET,
        "cidr": OID_CIDR,
        "macaddr": OID_MACADDR,
        "macaddr8": OID_MACADDR8,
        "point": OID_POINT,
        "box": OID_BOX,
        "pg_lsn": OID_PG_LSN,
        "tsvector": OID_TSVECTOR,
        "tsquery": OID_TSQUERY,
        "regconfig": OID_REGCONFIG,
        "int4range": OID_INT4RANGE,
        "int8range": OID_INT8RANGE,
        "numrange": OID_NUMRANGE,
        "tsrange": OID_TSRANGE,
        "tstzrange": OID_TSTZRANGE,
        "daterange": OID_DATERANGE,
        "int4multirange": OID_INT4MULTIRANGE,
        "int8multirange": OID_INT8MULTIRANGE,
        "nummultirange": OID_NUMMULTIRANGE,
        "tsmultirange": OID_TSMULTIRANGE,
        "tstzmultirange": OID_TSTZMULTIRANGE,
        "datemultirange": OID_DATEMULTIRANGE,
    }
)

BINARY_CAPABLE_OIDS: frozenset[int] = frozenset(
    {
        OID_BOOL,
        OID_BYTEA,
        OID_CHAR,
        OID_NAME,
        OID_INT2,
        OID_INT4,
        OID_INT8,
        OID_OID,
        OID_TID,
        OID_XID,
        OID_XID8,
        OID_OID8,
        OID_FLOAT4,
        OID_FLOAT8,
        OID_TEXT,
        OID_VARCHAR,
        OID_BPCHAR,
        OID_NUMERIC,
        OID_DATE,
        OID_TIME,
        OID_TIMESTAMP,
        OID_TIMESTAMPTZ,
        OID_INTERVAL,
        OID_UUID,
        OID_JSON,
        OID_JSONB,
        OID_INET,
        OID_CIDR,
        OID_MACADDR,
        OID_MACADDR8,
        OID_POINT,
        OID_BOX,
        OID_PG_LSN,
        OID_TSVECTOR,
        OID_INT4RANGE,
        OID_INT8RANGE,
        OID_NUMRANGE,
        OID_TSRANGE,
        OID_TSTZRANGE,
        OID_DATERANGE,
        OID_INT4MULTIRANGE,
        OID_INT8MULTIRANGE,
        OID_NUMMULTIRANGE,
        OID_TSMULTIRANGE,
        OID_TSTZMULTIRANGE,
        OID_DATEMULTIRANGE,
        OID_RECORD,
        *ARRAY_TO_ELEM_OID,
    }
)


@lru_cache(maxsize=512)
def oid_for_pg_type_name(pg_type: str) -> int:
    """Resolve canonical PG type string (e.g. 'varchar(32)', 'int4[]') to a PG OID, or 0."""
    norm = pg_type.strip().lower().removeprefix("custom:")
    if norm.endswith("[]"):
        base = norm[:-2]
        while base.endswith("[]"):
            base = base[:-2]
        elem = oid_for_pg_type_name(base)
        return ELEM_TO_ARRAY_OID.get(elem, 0)
    paren = norm.find("(")
    if paren > 0:
        norm = norm[:paren].strip()
    return TYPE_NAME_TO_OID.get(norm, 0)


def resolve_param_oids(
    param_count: int,
    param_oids: Sequence[int],
    param_types: Sequence[str],
) -> tuple[int, ...]:
    """Resolve PostgreSQL parameter OIDs using pre-collected OIDs with type-name fallback."""
    if param_count == 0:
        return ()
    if len(param_oids) == param_count and all(param_oids):
        return param_oids if isinstance(param_oids, tuple) else tuple(param_oids)
    n_oids = len(param_oids)
    n_types = len(param_types)
    return tuple(
        (param_oids[i] if i < n_oids else 0)
        or (oid_for_pg_type_name(param_types[i]) if i < n_types else 0)
        for i in range(param_count)
    )


_COMPATIBLE_OID_GROUPS: tuple[frozenset[int], ...] = (
    frozenset({18, 19, 25, 1042, 1043}),
    frozenset({20, 21, 23, 24, 26, 28, 29, 2202, 2203, 2204, 2205, 2206, 5069, 6437}),
    frozenset({700, 701}),
    frozenset({114, 3802}),
    frozenset({1114, 1184}),
    frozenset({650, 869}),
    frozenset({1560, 1562}),
    frozenset({22, 30, 1005, 1007, 1011, 1016, 1028, 6442}),
    frozenset({1009, 1014, 1015}),
)


def oids_compatible(expected_oid: int, live_oid: int) -> bool:
    """Return True when a live PG result OID is compatible with the declared column OID."""
    if expected_oid == 0 or live_oid in (0, expected_oid):
        return True
    if live_oid >= 16384 or expected_oid >= 16384:
        return True
    return any(expected_oid in grp and live_oid in grp for grp in _COMPATIBLE_OID_GROUPS)
