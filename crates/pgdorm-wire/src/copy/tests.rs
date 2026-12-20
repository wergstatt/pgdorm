use bytes::BytesMut;
use pgdorm_ir::{PgNumeric, PgRange, PgType, RangeSubType, Value};
use uuid::Uuid;

use super::push_copy_data_frame;
use super::spec::{build_copy_in_sql, supports_binary_copy, CopyInSpec};
use super::text::encode_copy_text_value;
use crate::error::WireError;

fn encode_cell(val: &Value) -> Result<String, WireError> {
    let mut buf = BytesMut::new();
    encode_copy_text_value(val, &mut buf)?;
    Ok(String::from_utf8(buf.to_vec()).unwrap())
}

#[test]
fn copy_in_spec_validation_format_selection_and_sql_quoting() {
    let valid_bin = CopyInSpec {
        schema: Some("ops".into()),
        table: "events".into(),
        columns: vec!["id".into(), "order".into()],
        column_types: vec![PgType::Int8, PgType::Array(Box::new(PgType::Text))],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![
                Value::Array(PgType::Text, vec![Value::Text("a".into())]),
                Value::Null,
            ],
        ],
    };
    assert_eq!(valid_bin.validate().unwrap(), 2);
    assert!(valid_bin.uses_binary_format());
    assert_eq!(
        build_copy_in_sql(
            valid_bin.schema.as_deref(),
            &valid_bin.table,
            &valid_bin.columns,
            true
        ),
        "COPY ops.events (id, \"order\") FROM STDIN WITH (FORMAT binary)"
    );

    let custom_spec = CopyInSpec {
        schema: None,
        table: "embeddings".into(),
        columns: vec!["id".into(), "vec".into()],
        column_types: vec![PgType::Int4, PgType::Custom("vector(3)".into())],
        column_arrays: vec![vec![Value::Int4(1)], vec![Value::Text("[1,2,3]".into())]],
    };
    assert!(!custom_spec.uses_binary_format());
    assert_eq!(
        build_copy_in_sql(None, "embeddings", &custom_spec.columns, false),
        "COPY embeddings (id, vec) FROM STDIN WITH (FORMAT text)"
    );

    assert!(supports_binary_copy(&PgType::Varchar(32)));
    assert!(supports_binary_copy(&PgType::Range(RangeSubType::Int4)));
    assert!(supports_binary_copy(&PgType::Array(Box::new(PgType::Uuid))));
    assert!(!supports_binary_copy(&PgType::Custom("point".into())));
    assert!(!supports_binary_copy(&PgType::Array(Box::new(
        PgType::Custom("point".into())
    ))));
    assert!(!supports_binary_copy(&PgType::Tsvector));
    assert!(!supports_binary_copy(&PgType::Unknown));

    let too_many_cols = (0..=i16::MAX as usize)
        .map(|i| format!("c{i}"))
        .collect::<Vec<_>>();
    let bad_specs = [
        CopyInSpec {
            schema: Some(" ".into()),
            ..valid_bin.clone()
        },
        CopyInSpec {
            table: "bad\0tbl".into(),
            ..valid_bin.clone()
        },
        CopyInSpec {
            columns: vec![],
            column_types: vec![],
            column_arrays: vec![],
            ..valid_bin.clone()
        },
        CopyInSpec {
            columns: too_many_cols,
            column_types: vec![],
            column_arrays: vec![],
            ..valid_bin.clone()
        },
        CopyInSpec {
            columns: vec!["id".into(), "".into()],
            ..valid_bin.clone()
        },
        CopyInSpec {
            column_types: vec![PgType::Int8],
            ..valid_bin.clone()
        },
        CopyInSpec {
            column_arrays: vec![vec![Value::Int8(1)], vec![]],
            ..valid_bin
        },
    ];
    for bad in bad_specs {
        assert!(matches!(bad.validate(), Err(WireError::Protocol(_))));
    }

    let mut frame = BytesMut::new();
    push_copy_data_frame(&[], &mut frame).unwrap();
    assert!(frame.is_empty());
}

#[test]
fn copy_text_formatter_encodes_all_pg_value_variants_and_escapes() {
    assert_eq!(encode_cell(&Value::Null).unwrap(), "\\N");
    assert_eq!(encode_cell(&Value::Bool(true)).unwrap(), "t");
    assert_eq!(encode_cell(&Value::Bool(false)).unwrap(), "f");
    assert_eq!(encode_cell(&Value::Int2(-7)).unwrap(), "-7");
    assert_eq!(encode_cell(&Value::Int4(42)).unwrap(), "42");
    assert_eq!(encode_cell(&Value::Int8(99)).unwrap(), "99");
    assert_eq!(encode_cell(&Value::Float4(1.5)).unwrap(), "1.5");
    assert_eq!(encode_cell(&Value::Float8(f64::NAN)).unwrap(), "NaN");
    assert_eq!(
        encode_cell(&Value::Float8(f64::INFINITY)).unwrap(),
        "Infinity"
    );
    assert_eq!(
        encode_cell(&Value::Float8(f64::NEG_INFINITY)).unwrap(),
        "-Infinity"
    );
    assert_eq!(
        encode_cell(&Value::Text("a\\b\tc\nd\re\x08f\x0cg\x0bh".into())).unwrap(),
        "a\\\\b\\tc\\nd\\re\\bf\\fg\\vh"
    );
    assert_eq!(
        encode_cell(&Value::Bytea(vec![0xde, 0xad, 0x0f])).unwrap(),
        "\\\\xdead0f"
    );
    assert_eq!(
        encode_cell(&Value::Uuid(Uuid::nil())).unwrap(),
        "00000000-0000-0000-0000-000000000000"
    );
    assert_eq!(encode_cell(&Value::DateDays(0)).unwrap(), "2000-01-01");
    assert_eq!(
        encode_cell(&Value::TimeMicros(3_661_000_005)).unwrap(),
        "01:01:01.000005"
    );
    assert_eq!(
        encode_cell(&Value::TimestampMicros(0)).unwrap(),
        "2000-01-01T00:00:00"
    );
    assert_eq!(
        encode_cell(&Value::TimestamptzMicros(0)).unwrap(),
        "2000-01-01T00:00:00Z"
    );
    assert_eq!(
        encode_cell(&Value::Interval {
            micros: 500,
            days: 2,
            months: 1
        })
        .unwrap(),
        "1 mons 2 days 500 us"
    );
    assert_eq!(
        encode_cell(&Value::Interval {
            micros: i64::MAX,
            days: i32::MAX,
            months: i32::MAX,
        })
        .unwrap(),
        "infinity"
    );
    assert_eq!(
        encode_cell(&Value::Interval {
            micros: i64::MIN,
            days: i32::MIN,
            months: i32::MIN,
        })
        .unwrap(),
        "-infinity"
    );
    assert_eq!(
        encode_cell(&Value::Numeric(PgNumeric::Finite {
            negative: true,
            weight: 0,
            dscale: 2,
            digits: vec![12, 3400],
        }))
        .unwrap(),
        "-12.34"
    );
    assert_eq!(
        encode_cell(&Value::Inet {
            family: 2,
            bits: 32,
            addr: vec![10, 0, 0, 1],
        })
        .unwrap(),
        "10.0.0.1"
    );
    assert_eq!(
        encode_cell(&Value::Cidr {
            family: 2,
            bits: 24,
            addr: vec![10, 0, 1, 0],
        })
        .unwrap(),
        "10.0.1.0/24"
    );
    assert_eq!(encode_cell(&Value::Oid8(7)).unwrap(), "7");
    assert_eq!(encode_cell(&Value::Xid8(9)).unwrap(), "9");
    assert_eq!(
        encode_cell(&Value::PgLsn(0x0000_0001_0000_0010)).unwrap(),
        "1/10"
    );
    assert_eq!(encode_cell(&Value::Tid(3, 5)).unwrap(), "(3,5)");
    assert_eq!(
        encode_cell(&Value::Range(
            RangeSubType::Int4,
            PgRange {
                empty: true,
                lower: None,
                upper: None,
                lower_inc: false,
                upper_inc: false,
            }
        ))
        .unwrap(),
        "empty"
    );
    assert_eq!(
        encode_cell(&Value::Range(
            RangeSubType::Int4,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Int4(1))),
                upper: Some(Box::new(Value::Int4(10))),
                lower_inc: true,
                upper_inc: false,
            }
        ))
        .unwrap(),
        "[\"1\",\"10\")"
    );
    assert_eq!(
        encode_cell(&Value::Range(
            RangeSubType::Int8,
            PgRange {
                empty: false,
                lower: None,
                upper: Some(Box::new(Value::Int8(5))),
                lower_inc: false,
                upper_inc: true,
            }
        ))
        .unwrap(),
        "(,\"5\"]"
    );
    assert_eq!(
        encode_cell(&Value::Array(
            PgType::Bool,
            vec![Value::Bool(true), Value::Bool(false)]
        ))
        .unwrap(),
        "{\"t\",\"f\"}"
    );
    assert_eq!(
        encode_cell(&Value::Array(PgType::Int2, vec![Value::Int2(3)])).unwrap(),
        "{\"3\"}"
    );
    assert_eq!(
        encode_cell(&Value::Array(PgType::Oid8, vec![Value::Oid8(11)])).unwrap(),
        "{\"11\"}"
    );
    assert_eq!(
        encode_cell(&Value::Array(
            PgType::Text,
            vec![Value::Text("a\"b\\c".into())]
        ))
        .unwrap(),
        "{\"a\\\\\"b\\\\\\\\c\"}"
    );
    assert_eq!(
        encode_cell(&Value::Array(
            PgType::Custom("point".into()),
            vec![
                Value::Text("(1,2)".into()),
                Value::Null,
                Value::Text("(3,4)".into())
            ]
        ))
        .unwrap(),
        "{\"(1,2)\",NULL,\"(3,4)\"}"
    );
    // PostgreSQL `box[]` uses semicolon array delimiter (including schema-qualified and quoted forms).
    for box_type_name in ["box", "\"box\"", "pg_catalog.box", "pg_catalog.\"BOX\""] {
        assert_eq!(
            encode_cell(&Value::Array(
                PgType::Custom(box_type_name.into()),
                vec![
                    Value::Text("((1,1),(0,0))".into()),
                    Value::Text("((2,2),(1,1))".into()),
                ]
            ))
            .unwrap(),
            "{\"((1,1),(0,0))\";\"((2,2),(1,1))\"}"
        );
    }
    assert_eq!(
        encode_cell(&Value::Array(
            PgType::Array(Box::new(PgType::Int4)),
            vec![
                Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]),
                Value::Array(PgType::Int4, vec![Value::Int4(3), Value::Null]),
            ]
        ))
        .unwrap(),
        "{{\"1\",\"2\"},{\"3\",NULL}}"
    );
    assert!(matches!(
        encode_cell(&Value::Inet {
            family: 99,
            bits: 0,
            addr: vec![],
        }),
        Err(WireError::Codec(_))
    ));
    assert!(matches!(
        encode_cell(&Value::Record(vec![Value::Int4(1)])),
        Err(WireError::Codec(_))
    ));
}
