use super::SqlWriter;
use pgdorm_ir::{PgNumeric, PgRange, PgType, RangeSubType, Value};

#[test]
fn probe_mode_deduplicates_identical_value_and_type_pairs() {
    let mut w = SqlWriter::new_probe();
    w.push_param(Value::Int4(42), PgType::Int4);
    w.push_str(", ");
    w.push_param(Value::Int4(42), PgType::Int4);
    w.push_str(", ");
    w.push_param(Value::Int4(7), PgType::Int4);
    w.push_str(", ");
    w.push_param(Value::Int4(42), PgType::Int4);
    let q = w.finish();
    assert_eq!(q.sql, "$1, $1, $2, $1");
    assert_eq!(q.params, vec![Value::Int4(42), Value::Int4(7)]);
    assert_eq!(q.param_types, vec![PgType::Int4, PgType::Int4]);
    assert!(!q.is_safe_to_cache_prepared);
}

#[test]
fn production_mode_does_not_deduplicate_binds() {
    let mut w = SqlWriter::new(None);
    w.push_param(Value::Int4(42), PgType::Int4);
    w.push_str(", ");
    w.push_param(Value::Int4(42), PgType::Int4);
    let q = w.finish();
    assert_eq!(q.sql, "$1, $2");
    assert_eq!(q.params.len(), 2);
    assert!(q.is_safe_to_cache_prepared);
}

#[test]
fn probe_mode_isolates_distinct_types_and_zero_oid_and_slots() {
    let mut w = SqlWriter::new_probe();
    w.push_param(Value::Int4(1), PgType::Int4);
    w.push_str(", ");
    w.push_param(Value::Int8(1), PgType::Int8);
    w.push_str(", ");
    w.push_param(Value::Text("english".into()), PgType::Text);
    w.push_str(", ");
    w.push_param(Value::Text("english".into()), PgType::Regconfig);
    w.push_str(", ");
    w.push_param(Value::Text("x".into()), PgType::Unknown);
    w.push_str(", ");
    w.push_param(Value::Text("x".into()), PgType::Unknown);
    w.push_str(", ");
    w.push_param(
        Value::Text("active".into()),
        PgType::Custom("dorm.status".into()),
    );
    w.push_str(", ");
    w.push_param(
        Value::Text("active".into()),
        PgType::Custom("dorm.status".into()),
    );
    w.push_str(", ");
    w.push_param_slot("p".into(), PgType::Int4);
    w.push_str(", ");
    w.push_param_slot("p".into(), PgType::Int4);
    let q = w.finish();
    assert_eq!(q.sql, "$1, $2, $3, $4, $5, $6, $7, $8, $9, $10");
    assert_eq!(q.params.len(), 10);
}

#[test]
fn probe_mode_float_bits_and_compound_values() {
    let mut w = SqlWriter::new_probe();
    w.push_param(Value::Float8(0.0), PgType::Float8);
    w.push_str(", ");
    w.push_param(Value::Float8(-0.0), PgType::Float8);
    w.push_str(", ");
    w.push_param(Value::Float8(0.0), PgType::Float8);
    w.push_str(", ");
    w.push_param(Value::Float4(f32::NAN), PgType::Float4);
    w.push_str(", ");
    w.push_param(Value::Float4(f32::NAN), PgType::Float4);
    let rng = Value::Range(
        RangeSubType::Int4,
        PgRange {
            empty: false,
            lower: Some(Box::new(Value::Int4(1))),
            upper: Some(Box::new(Value::Int4(10))),
            lower_inc: true,
            upper_inc: false,
        },
    );
    w.push_str(", ");
    w.push_param(rng.clone(), PgType::Range(RangeSubType::Int4));
    w.push_str(", ");
    w.push_param(rng, PgType::Range(RangeSubType::Int4));
    let num = Value::Numeric(PgNumeric::Finite {
        negative: false,
        weight: 0,
        dscale: 2,
        digits: vec![1, 5000],
    });
    let num_ty = PgType::Numeric {
        precision: Some(10),
        scale: Some(2),
    };
    w.push_str(", ");
    w.push_param(num.clone(), num_ty.clone());
    w.push_str(", ");
    w.push_param(num, num_ty);
    let arr = Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]);
    w.push_str(", ");
    w.push_param(arr.clone(), PgType::Array(Box::new(PgType::Int4)));
    w.push_str(", ");
    w.push_param(arr, PgType::Array(Box::new(PgType::Int4)));
    w.push_str(", ");
    let u = Default::default();
    w.push_param(Value::Uuid(u), PgType::Uuid);
    w.push_str(", ");
    w.push_param(Value::Uuid(u), PgType::Uuid);
    let q = w.finish();
    assert_eq!(q.sql, "$1, $2, $1, $3, $3, $4, $4, $5, $5, $6, $6, $7, $7");
    assert_eq!(q.params.len(), 7);
}

#[test]
fn probe_mode_dedupes_all_remaining_value_variants() {
    let pairs: Vec<(Value, PgType)> = vec![
        (Value::Null, PgType::Text),
        (Value::Bool(true), PgType::Bool),
        (Value::Int2(3), PgType::Int2),
        (Value::Int8(9), PgType::Int8),
        (Value::Bytea(vec![1, 2]), PgType::Bytea),
        (Value::DateDays(10), PgType::Date),
        (Value::TimeMicros(20), PgType::Time),
        (Value::TimestampMicros(30), PgType::Timestamp),
        (Value::TimestamptzMicros(40), PgType::Timestamptz),
        (
            Value::Interval {
                micros: 1,
                days: 2,
                months: 3,
            },
            PgType::Interval,
        ),
        (Value::Json("{}".into()), PgType::Json),
        (Value::Jsonb("{}".into()), PgType::Jsonb),
        (
            Value::Inet {
                family: 2,
                bits: 32,
                addr: vec![127, 0, 0, 1],
            },
            PgType::Inet,
        ),
        (
            Value::Cidr {
                family: 2,
                bits: 24,
                addr: vec![10, 0, 0, 0],
            },
            PgType::Cidr,
        ),
        (Value::Oid8(11), PgType::Oid8),
        (Value::Xid8(12), PgType::Xid8),
        (Value::PgLsn(13), PgType::PgLsn),
        (Value::Tid(1, 2), PgType::Tid),
        (
            Value::Record(vec![Value::Int4(1), Value::Text("a".into())]),
            PgType::Record,
        ),
    ];
    let mut w = SqlWriter::new_probe();
    for (v, ty) in &pairs {
        w.push_param(v.clone(), ty.clone());
        w.push_str(", ");
        w.push_param(v.clone(), ty.clone());
        w.push_str("; ");
    }
    let q = w.finish();
    assert_eq!(q.params.len(), pairs.len());
}

#[test]
fn custom_array_binds_emit_explicit_casts_and_zero_array_oid() {
    use crate::ast::{InsertManyStmt, InsertStmt, InsertValue};
    use crate::emit::{compile_insert, compile_insert_many};

    let pt = PgType::Custom("point".into());
    let pt_arr = PgType::Array(Box::new(pt.clone()));
    let pt_2d = PgType::Array(Box::new(pt_arr.clone()));
    assert_eq!(pt.array_oid(), 0);
    assert_eq!(pt_arr.pg_oid(), 0);
    assert_eq!(pt_2d.pg_oid(), 0);

    let ins = compile_insert(&InsertStmt {
        schema: None,
        table: "geo_arr".into(),
        columns: vec!["pts".into(), "grid".into(), "opt_pts".into()],
        values: vec![
            InsertValue::Param(
                Value::Array(pt.clone(), vec![Value::Text("(1,2)".into())]),
                pt_arr.clone(),
            ),
            InsertValue::Param(
                Value::Array(
                    pt_arr.clone(),
                    vec![Value::Array(pt.clone(), vec![Value::Text("(3,4)".into())])],
                ),
                pt_2d,
            ),
            InsertValue::Param(Value::Null, pt_arr.clone()),
        ],
        on_conflict: None,
        returning: vec![],
        tag: None,
    });
    assert_eq!(
        ins.sql,
        "INSERT INTO geo_arr (pts, grid, opt_pts)\nVALUES (cast($1 AS point[]), cast($2 AS point[][]), cast($3 AS point[]))"
    );
    assert_eq!(
        ins.param_types,
        vec![
            PgType::Array(Box::new(PgType::Text)),
            PgType::Array(Box::new(PgType::Array(Box::new(PgType::Text)))),
            PgType::Array(Box::new(PgType::Text)),
        ]
    );

    let ins_many = compile_insert_many(&InsertManyStmt {
        schema: None,
        table: "geo_arr".into(),
        columns: vec!["pts".into()],
        column_types: vec![pt_arr],
        column_arrays: vec![vec![Value::Array(
            pt,
            vec![Value::Text("(1,2)".into()), Value::Text("(3,4)".into())],
        )]],
        column_defaults: vec![],
        on_conflict: None,
        returning: vec![],
        tag: None,
    });
    assert_eq!(
        ins_many.sql,
        "INSERT INTO geo_arr (pts)\nVALUES (cast($1 AS point[]))"
    );
    assert_eq!(
        ins_many.param_types,
        vec![PgType::Array(Box::new(PgType::Text))]
    );
}
