//! Pure algebraic PostgreSQL 18+ DDL statement AST types.

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdlColumn {
    pub name: String,
    pub pg_type: String,
    pub nullable: bool,
    pub identity: bool,
    pub default_sql: Option<String>,
    pub generated_expr: Option<String>,
    pub generated_stored: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdlFk {
    pub name: String,
    pub columns: Vec<String>,
    pub ref_schema: Option<String>,
    pub ref_table: String,
    pub ref_columns: Vec<String>,
    pub on_delete: Option<pgdorm_ir::ReferentialAction>,
    pub deferrable: bool,
    pub initially_deferred: bool,
    pub enforced: bool,
    pub period: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CreatePolicySpec {
    pub schema: String,
    pub table: String,
    pub name: String,
    pub using_sql: Option<String>,
    pub with_check_sql: Option<String>,
    pub cmd: String,
    pub permissive: bool,
    pub roles: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DdlStmt {
    CreateDatabase {
        name: String,
        template: Option<String>,
    },
    DropDatabase {
        name: String,
        if_exists: bool,
        force: bool,
    },
    CreateSchema {
        schema: String,
        if_not_exists: bool,
    },
    DropSchema {
        schema: String,
        if_exists: bool,
        cascade: bool,
    },
    CreateTable {
        schema: String,
        name: String,
        columns: Vec<DdlColumn>,
        primary_key_name: Option<String>,
        pk_columns: Vec<String>,
        uniques: Vec<(String, Vec<String>, bool)>,
        temporals: Vec<(String, Vec<String>, String, bool)>,
        excludes: Vec<pgdorm_ir::ExcludeConstraintDef>,
        fks: Vec<DdlFk>,
        checks: Vec<(String, String, bool)>,
        partition_by: Option<pgdorm_ir::PartitionSpec>,
    },
    CreateTempScratch {
        name: String,
        columns: Vec<DdlColumn>,
        checks: Vec<(String, String)>,
    },
    CreatePartition {
        schema: Option<String>,
        parent: String,
        name: String,
        for_values: Option<String>,
        is_default: bool,
        if_not_exists: bool,
    },
    AttachPartition {
        schema: Option<String>,
        parent: String,
        partition_schema: Option<String>,
        partition: String,
        for_values: Option<String>,
        is_default: bool,
    },
    DetachPartition {
        schema: Option<String>,
        parent: String,
        partition_schema: Option<String>,
        partition: String,
        concurrently: bool,
        finalize: bool,
    },
    DropTable {
        schema: Option<String>,
        table: String,
        cascade: bool,
    },
    RenameTable {
        schema: String,
        old_name: String,
        new_name: String,
    },
    AddColumn {
        schema: String,
        table: String,
        column: DdlColumn,
    },
    DropColumn {
        schema: String,
        table: String,
        column: String,
    },
    RenameColumn {
        schema: String,
        table: String,
        old_name: String,
        new_name: String,
    },
    AlterColumnType {
        schema: String,
        table: String,
        column: String,
        new_type: String,
        using_sql: Option<String>,
    },
    AlterColumnExpression {
        schema: String,
        table: String,
        column: String,
        expr_sql: String,
    },
    AddTemporalConstraint {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
    },
    AddExclude {
        schema: String,
        table: String,
        exclude: pgdorm_ir::ExcludeConstraintDef,
    },
    SetColumnDefault {
        schema: String,
        table: String,
        column: String,
        default_sql: String,
    },
    DropColumnDefault {
        schema: String,
        table: String,
        column: String,
    },
    AddNotNullNotValid {
        schema: String,
        table: String,
        column: String,
        constraint_name: String,
    },
    SetNotNull {
        schema: String,
        table: String,
        column: String,
    },
    DropNotNull {
        schema: String,
        table: String,
        column: String,
    },
    AddForeignKey {
        schema: String,
        table: String,
        fk: DdlFk,
        not_valid: bool,
        enforced: bool,
    },
    AddCheck {
        schema: String,
        table: String,
        name: String,
        expr_sql: String,
        not_valid: bool,
        enforced: bool,
    },
    AddUnique {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        nulls_not_distinct: bool,
    },
    AddUniqueUsingIndex {
        schema: String,
        table: String,
        name: String,
        index_name: String,
    },
    AddPrimaryKey {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
    },
    DropConstraint {
        schema: String,
        table: String,
        name: String,
    },
    RenameConstraint {
        schema: String,
        table: String,
        old_name: String,
        new_name: String,
    },
    ValidateConstraint {
        schema: String,
        table: String,
        name: String,
    },
    AlterConstraintEnforced {
        schema: String,
        table: String,
        name: String,
        enforced: bool,
    },
    CreateIndex {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        unique: bool,
        nulls_not_distinct: bool,
        concurrently: bool,
        where_sql: Option<String>,
        method: pgdorm_ir::IndexMethod,
        opclasses: Vec<Option<String>>,
        include: Vec<String>,
    },
    DropIndex {
        schema: String,
        name: String,
        concurrently: bool,
    },
    RenameIndex {
        schema: String,
        old_name: String,
        new_name: String,
    },
    AnalyzeTable {
        schema: String,
        table: String,
    },
    EnableRls {
        schema: String,
        table: String,
        force: bool,
    },
    DisableRls {
        schema: String,
        table: String,
        no_force: bool,
    },
    CreatePolicy {
        spec: CreatePolicySpec,
    },
    DropPolicy {
        schema: String,
        table: String,
        name: String,
        if_exists: bool,
    },
    CreateRole {
        name: String,
    },
    GrantRole {
        role: String,
        grantee: String,
    },
    RevokeRole {
        role: String,
        grantee: String,
    },
    GrantSchema {
        schema: String,
        role: String,
        privileges: Vec<String>,
    },
    RevokeSchema {
        schema: String,
        role: String,
        privileges: Vec<String>,
    },
    GrantTable {
        schema: String,
        table: String,
        role: String,
        privileges: Vec<String>,
    },
    RevokeTable {
        schema: String,
        table: String,
        role: String,
        privileges: Vec<String>,
    },
    GrantSchemaSequences {
        schema: String,
        role: String,
        privileges: Vec<String>,
    },
    RevokeSchemaSequences {
        schema: String,
        role: String,
        privileges: Vec<String>,
    },
    AlterDefaultPrivileges {
        schema: String,
        role: String,
        object_kind: String,
        privileges: Vec<String>,
        revoke: bool,
    },
    CommentOnTable {
        schema: Option<String>,
        table: String,
        comment: Option<String>,
    },
    CommentOnColumn {
        schema: Option<String>,
        table: String,
        column: String,
        comment: Option<String>,
    },
    DeallocateAll,
}
