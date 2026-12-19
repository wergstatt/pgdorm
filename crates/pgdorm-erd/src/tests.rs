use super::connectors::place_chips;
use super::layout::build_layout;
use super::routing::{polyline_hits_any_card, route_all_fks};
use super::style::ROW_H;
use super::{to_svg_erd, to_svg_erd_focus};
use pgdorm_ir::{ColumnDef, ForeignKeyDef, PgType, ReferentialAction, TableDef};

fn col(name: &str, pg_type: PgType, pk: bool, nullable: bool) -> ColumnDef {
    ColumnDef {
        name: name.into(),
        pg_type,
        nullable,
        primary_key: pk,
        unique: false,
        nulls_not_distinct: false,
        identity: pk,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: None,
    }
}

fn fk(
    cols: &[&str],
    ref_table: &str,
    ref_cols: &[&str],
    on_delete: Option<ReferentialAction>,
) -> ForeignKeyDef {
    ForeignKeyDef {
        name: None,
        columns: cols.iter().map(|&s| s.into()).collect(),
        ref_schema: None,
        ref_table: ref_table.into(),
        ref_columns: ref_cols.iter().map(|&s| s.into()).collect(),
        on_delete,
        auto_index: true,
        deferrable: false,
        initially_deferred: false,
        enforced: true,
        period: false,
    }
}

fn tbl(name: &str, columns: Vec<ColumnDef>, foreign_keys: Vec<ForeignKeyDef>) -> TableDef {
    TableDef {
        schema: None,
        name: name.into(),
        columns,
        pk_order: vec![],
        foreign_keys,
        unique_constraints: vec![],
        indexes: vec![],
        temporal_constraints: vec![],
        excludes: vec![],
        checks: vec![],
        partition_by: None,
        external_partition: false,
        temp_mode: None,
        unlogged: false,
        comment: None,
    }
}

fn fk_cascade(c: &str, target: &str, target_pk: &str) -> ForeignKeyDef {
    fk(&[c], target, &[target_pk], Some(ReferentialAction::Cascade))
}

fn sample_tables() -> Vec<TableDef> {
    let species_type = tbl(
        "species_type",
        vec![
            col("species_type_id", PgType::Int4, true, false),
            col("code", PgType::Text, false, false),
        ],
        vec![],
    );
    let balance_ty = PgType::Numeric {
        precision: Some(12),
        scale: Some(2),
    };
    let users = tbl(
        "users",
        vec![
            col("id", PgType::Int8, true, false),
            col("species_type_id", PgType::Int4, false, false),
            col("balance", balance_ty, false, false),
        ],
        vec![fk(
            &["species_type_id"],
            "species_type",
            &["species_type_id"],
            Some(ReferentialAction::Restrict),
        )],
    );
    let posts = tbl(
        "posts",
        vec![
            col("id", PgType::Int8, true, false),
            col("author_id", PgType::Int8, false, true),
        ],
        vec![fk(
            &["author_id"],
            "users",
            &["id"],
            Some(ReferentialAction::Cascade),
        )],
    );
    vec![species_type, users, posts]
}

fn child_tbl(name: &str, pk: &str, fk_cols: &[&str], fks: Vec<ForeignKeyDef>) -> TableDef {
    let mut cols = vec![col(pk, PgType::Int8, true, false)];
    cols.extend(fk_cols.iter().map(|c| col(c, PgType::Int8, false, false)));
    tbl(name, cols, fks)
}

fn complex_dormitory_tables() -> Vec<TableDef> {
    vec![
        tbl(
            "region",
            vec![
                col("region_id", PgType::Int8, true, false),
                col("parent_region_id", PgType::Int8, false, true),
            ],
            vec![fk(
                &["parent_region_id"],
                "region",
                &["region_id"],
                Some(ReferentialAction::SetNull(vec![])),
            )],
        ),
        tbl(
            "guest",
            vec![
                col("guest_id", PgType::Int8, true, false),
                col("email", PgType::Text, false, false),
            ],
            vec![],
        ),
        tbl(
            "dormitory",
            vec![
                col("dormitory_id", PgType::Int8, true, false),
                col("region_id", PgType::Int8, false, true),
            ],
            vec![fk(&["region_id"], "region", &["region_id"], None)],
        ),
        child_tbl(
            "room",
            "room_id",
            &["dormitory_id"],
            vec![fk_cascade("dormitory_id", "dormitory", "dormitory_id")],
        ),
        child_tbl(
            "booking",
            "booking_id",
            &["dormitory_id", "primary_guest_id"],
            vec![
                fk_cascade("dormitory_id", "dormitory", "dormitory_id"),
                fk(&["primary_guest_id"], "guest", &["guest_id"], None),
            ],
        ),
        child_tbl(
            "rate",
            "rate_id",
            &["dormitory_id"],
            vec![fk_cascade("dormitory_id", "dormitory", "dormitory_id")],
        ),
        child_tbl(
            "door_event",
            "door_event_id",
            &["dormitory_id"],
            vec![fk_cascade("dormitory_id", "dormitory", "dormitory_id")],
        ),
        child_tbl(
            "booking_guest",
            "booking_guest_id",
            &["booking_id", "guest_id"],
            vec![
                fk_cascade("booking_id", "booking", "booking_id"),
                fk(&["guest_id"], "guest", &["guest_id"], None),
            ],
        ),
        child_tbl(
            "room_assignment",
            "room_id",
            &["booking_id"],
            vec![
                fk_cascade("room_id", "room", "room_id"),
                fk_cascade("booking_id", "booking", "booking_id"),
            ],
        ),
        tbl(
            "task",
            vec![
                col("task_id", PgType::Int8, true, false),
                col("task_kind_id", PgType::Int4, false, false),
                col("room_id", PgType::Int8, false, false),
            ],
            vec![fk_cascade("room_id", "room", "room_id")],
        ),
        tbl(
            "cleaning_task",
            vec![
                col("task_id", PgType::Int8, true, false),
                col("task_kind_id", PgType::Int4, false, false),
            ],
            vec![fk(
                &["task_id", "task_kind_id"],
                "task",
                &["task_id", "task_kind_id"],
                Some(ReferentialAction::Cascade),
            )],
        ),
    ]
}

#[test]
fn generates_layered_theme_aware_svg_with_lookup_badges_and_orthogonal_routing() {
    let svg = to_svg_erd(&sample_tables());
    assert!(svg.starts_with("<svg class=\"pgdorm-erd\" "));
    assert!(svg.ends_with("</svg>\n"));
    assert!(svg.contains("<title>PostgreSQL Schema ERD</title>"));
    assert!(svg
        .contains("<desc>2 entity table(s), 1 lookup type table(s), and 2 foreign key(s).</desc>"));
    assert!(svg.contains("prefers-color-scheme: dark"));
    assert!(svg.contains("→ species_type"));
    assert!(svg.contains("Lookup Type Tables (*_type)"));
    assert!(svg.contains("NUMERIC(12, 2)"));
    assert!(svg.contains(&pgdorm_ir::auto_ix_ident(
        "posts",
        &["author_id"],
        &[],
        false,
        Some("author_id IS NOT NULL"),
        None,
        None,
    )));
    assert!(svg.contains(">CASCADE<"));
    assert!(!svg.contains("1:N · cascade"));
    assert!(svg.contains("posts.author_id → users.id (1:N, nullable, ON DELETE CASCADE)"));
    assert!(svg.contains("fk-line--nullable"));
    assert!(svg.contains("class=\"fk-halo\""));
    assert!(svg.contains("class=\"fk-opt\""));
    assert!(!svg.contains(":root"));
    for part in svg.split("var(--erd-").skip(1) {
        let inside = part.split(')').next().unwrap_or("");
        assert!(
            inside.contains(", #"),
            "missing hex fallback in var(--erd-{inside})"
        );
    }
    assert_eq!(svg, to_svg_erd(&sample_tables()));
}

#[test]
fn zero_card_crossings_fanned_ports_and_collision_free_chips_on_multi_rank_schema() {
    let tables = complex_dormitory_tables();
    let layout = build_layout(&tables);
    let routed = route_all_fks(&layout);
    assert_eq!(routed.len(), 13);

    for edge in &routed {
        for seg in edge.points.windows(2) {
            assert!(
                seg[0].0 == seg[1].0 || seg[0].1 == seg[1].1,
                "non-orthogonal segment {:?} in {}",
                seg,
                edge.tooltip
            );
        }
        assert!(
            !polyline_hits_any_card(&edge.points, &layout.layouts),
            "FK connector crossed a table card: {}",
            edge.tooltip
        );
    }

    let Some(dorm) = layout.layouts.iter().find(|c| c.table.name == "dormitory") else {
        panic!("missing dormitory card");
    };
    let dorm_pk_y = dorm.col_y["dormitory_id"];
    let mut dorm_pys: Vec<i32> = routed
        .iter()
        .filter(|e| e.tooltip.contains("→ dormitory.dormitory_id"))
        .map(|e| e.py)
        .collect();
    dorm_pys.sort_unstable();
    dorm_pys.dedup();
    assert_eq!(dorm_pys.len(), 4);
    for py in dorm_pys {
        assert!((py - dorm_pk_y).abs() < ROW_H / 2);
    }

    let Some(cti) = routed
        .iter()
        .find(|e| e.tooltip.starts_with("cleaning_task."))
    else {
        panic!("missing cleaning_task FK");
    };
    assert_eq!(cti.parent_extra_ys.len(), 1);
    assert_eq!(cti.child_extra_ys.len(), 1);

    let chips = place_chips(&routed, &layout.layouts);
    for (i, a) in chips.iter().enumerate() {
        for c in &layout.layouts {
            let overlaps_card = a.x - a.w / 2 < c.x + c.w
                && a.x + a.w / 2 > c.x
                && a.y - a.h / 2 < c.y + c.h
                && a.y + a.h / 2 > c.y;
            assert!(
                !overlaps_card,
                "chip {} overlapped card {}",
                a.text, c.table.name
            );
        }
        for b in chips.iter().skip(i + 1) {
            let overlaps_chip =
                (a.x - b.x).abs() * 2 < (a.w + b.w) && (a.y - b.y).abs() * 2 < (a.h + b.h);
            assert!(!overlaps_chip, "chips {:?} and {:?} overlapped", a, b);
        }
    }
}

#[test]
fn focus_excerpt_highlights_new_tables_and_ghosts_neighbours() {
    let svg = to_svg_erd_focus(&sample_tables(), &["posts".to_string()]);
    assert!(svg.contains("<title>PostgreSQL Schema ERD excerpt: posts</title>"));
    assert!(svg.contains("class=\"card-focus\""));
    assert!(svg.contains("class=\"ghost\""));
    assert!(svg.contains(">NEW<"));
    assert!(!svg.contains(">balance<"));
    assert_eq!(
        svg,
        to_svg_erd_focus(&sample_tables(), &["posts".to_string()])
    );
}

#[test]
fn focus_excerpt_omits_unrelated_tables_and_falls_back_when_empty() {
    let svg = to_svg_erd_focus(&sample_tables(), &["species_type".to_string()]);
    assert!(svg.contains(">users<"));
    assert!(!svg.contains(">posts<"));
    assert_eq!(
        to_svg_erd_focus(&sample_tables(), &[]),
        to_svg_erd(&sample_tables())
    );
    assert!(to_svg_erd_focus(&sample_tables(), &["nope".to_string()]).contains("Empty"));
}

#[test]
fn empty_erd_has_accessible_role_and_title() {
    let svg = to_svg_erd(&[]);
    assert!(svg.contains("role=\"img\""));
    assert!(svg.contains("<title>Empty PostgreSQL Schema ERD</title>"));
}

#[test]
fn legend_wraps_on_narrow_diagrams_and_stays_single_line_on_wide_diagrams() {
    let narrow = vec![tbl(
        "audit_log",
        vec![col("audit_log_id", PgType::Int8, true, false)],
        vec![],
    )];
    let narrow_layout = build_layout(&narrow);
    assert_eq!(narrow_layout.content_w, 620);
    assert!(
        narrow_layout.legend_lines.len() >= 2,
        "expected wrapped legend on 620px diagram, got {:?}",
        narrow_layout.legend_lines
    );
    assert!(narrow_layout.legend_h > super::style::LEGEND_H);
    let narrow_svg = to_svg_erd(&narrow);
    assert!(narrow_svg.contains("<tspan x=\"42\" dy=\"0\">"));
    assert!(narrow_svg.contains("<tspan x=\"42\" dy=\"18\">"));
    assert!(narrow_svg.contains(&format!("height=\"{}\" rx=\"8\"/>", narrow_layout.legend_h)));

    let wide = complex_dormitory_tables();
    let wide_layout = build_layout(&wide);
    assert!(wide_layout.content_w >= 1232);
    assert_eq!(wide_layout.legend_lines.len(), 1);
    assert_eq!(wide_layout.legend_h, super::style::LEGEND_H);
    let wide_svg = to_svg_erd(&wide);
    assert!(!wide_svg.contains("<tspan"));
    assert!(wide_svg.contains("Legend: PK primary key"));
    assert!(wide_svg.contains("|| = 1:1</text>"));
}

#[test]
fn renders_period_fks_exclude_constraints_and_skips_external_partition_footer() {
    use pgdorm_ir::{
        ExcludeConstraintDef, IndexMethod, PartitionSpec, PartitionStrategy, RangeSubType,
    };

    let parent = tbl(
        "room_slot",
        vec![
            col("room_id", PgType::Int8, true, false),
            col("during", PgType::Range(RangeSubType::Date), false, false),
        ],
        vec![],
    );
    let mut period_fk = fk(
        &["room_id", "during"],
        "room_slot",
        &["room_id", "during"],
        Some(ReferentialAction::Restrict),
    );
    period_fk.period = true;
    let mut child = tbl(
        "booking",
        vec![
            col("booking_id", PgType::Int8, true, false),
            col("room_id", PgType::Int8, false, false),
            col("during", PgType::Range(RangeSubType::Date), false, false),
        ],
        vec![period_fk],
    );
    child.excludes.push(ExcludeConstraintDef {
        name: "ex_booking_room".into(),
        using: IndexMethod::Gist,
        elements: vec![
            ("room_id".into(), "=".into()),
            ("during".into(), "&&".into()),
        ],
        where_sql: Some("room_id > 0".into()),
    });
    child.excludes.push(ExcludeConstraintDef {
        name: String::new(),
        using: IndexMethod::Gist,
        elements: vec![("during".into(), "&&".into())],
        where_sql: None,
    });
    child.partition_by = Some(PartitionSpec {
        strategy: PartitionStrategy::Range,
        columns: vec!["booking_id".into()],
    });
    child.external_partition = true;

    let svg = to_svg_erd(&[parent, child]);
    assert!(svg.contains("PERIOD during"));
    assert!(svg.contains("TMP"));
    assert!(svg.contains("EXCLUDE ex_booking_room USING gist (room_id WITH =, during WITH &amp;&amp;) WHERE (room_id &gt; 0)"));
    assert!(svg.contains("EXCLUDE USING gist (during WITH &amp;&amp;)"));
    assert!(!svg.contains("PARTITION BY RANGE"));
}

#[test]
fn erd_emits_table_and_column_comment_titles_only_when_present() {
    let mut base = tbl(
        "room",
        vec![
            col("room_id", PgType::Int8, true, false),
            col("code", PgType::Text, false, false),
        ],
        vec![],
    );
    let plain_svg = to_svg_erd(&[base.clone()]);
    assert!(plain_svg.contains("<title>room</title>"));
    assert!(!plain_svg.contains("room — "));
    assert!(!plain_svg.contains("<title>Short"));

    base.comment = Some("Main & <special> sleeping quarters".into());
    base.columns[1].comment = Some("Short & unique \"code\"".into());
    let commented_svg = to_svg_erd(&[base]);
    assert!(commented_svg
        .contains("<title>room — Main &amp; &lt;special&gt; sleeping quarters</title>"));
    assert!(commented_svg.contains("<title>Short &amp; unique &quot;code&quot;</title>code</text>"));
}

#[test]
fn focus_excerpt_is_schema_aware_and_retains_referenced_non_pk_ghost_columns() {
    let mut room_a = tbl(
        "room",
        vec![
            col("room_id", PgType::Int8, true, false),
            col("code", PgType::Text, false, false),
            col("notes", PgType::Text, false, true),
        ],
        vec![],
    );
    room_a.schema = Some("alpha".into());
    room_a.columns[1].unique = true;

    let mut room_b = tbl(
        "room",
        vec![
            col("room_id", PgType::Int8, true, false),
            col("other_secret", PgType::Text, false, false),
        ],
        vec![],
    );
    room_b.schema = Some("beta".into());

    let mut fk_to_alpha_code = fk(&["room_code"], "room", &["code"], None);
    fk_to_alpha_code.ref_schema = Some("alpha".into());
    let mut booking = tbl(
        "booking",
        vec![
            col("booking_id", PgType::Int8, true, false),
            col("room_code", PgType::Text, false, false),
        ],
        vec![fk_to_alpha_code],
    );
    booking.schema = Some("alpha".into());

    let subset = super::graph::excerpt(&[room_a, room_b, booking], &["booking".into()].into());
    assert_eq!(subset.len(), 2);
    let Some(ghost) = subset.iter().find(|t| t.name == "room") else {
        panic!("missing alpha.room ghost");
    };
    assert_eq!(ghost.schema.as_deref(), Some("alpha"));
    assert!(ghost.columns.iter().any(|c| c.name == "code"));
    assert!(!ghost.columns.iter().any(|c| c.name == "notes"));
    assert!(!ghost.columns.iter().any(|c| c.name == "other_secret"));

    // Verify the connector attaches to the retained `code` row, not the header border.
    let layout = build_layout(&subset);
    let routed = route_all_fks(&layout);
    assert_eq!(routed.len(), 1);
    let Some(ghost_card) = layout.layouts.iter().find(|c| c.table.name == "room") else {
        panic!("missing room card");
    };
    assert_eq!(routed[0].py, ghost_card.col_y["code"]);
}
