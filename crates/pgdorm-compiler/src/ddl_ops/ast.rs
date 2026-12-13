//! Pure algebraic PostgreSQL 18+ DDL statement AST types.

use crate::ddl_ops::alter::CommentTarget;
use crate::ddl_ops::objects::CreateTriggerSpec;
use crate::ddl_ops::objects::{FunctionArg, FunctionBody, FunctionParallel, FunctionVolatility};
use crate::ddl_ops::plpgsql::PlpgsqlStmt;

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
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GrantScope {
    SchemaUsage,
    AllTables,
    AllSequences,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct IdentitySeqOptions {
    pub start_with: Option<i64>,
    pub increment_by: Option<i64>,
    pub min_value: Option<i64>,
    pub max_value: Option<i64>,
    pub cache: Option<i64>,
    pub cycle: Option<bool>,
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
pub struct BackfillEnumFkSpec {
    pub schema: String,
    pub table: String,
    pub fk_col: String,
    pub old_col: String,
    pub type_schema: String,
    pub type_table: String,
    pub type_pk: String,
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
        pk_columns: Vec<String>,
        uniques: Vec<(String, Vec<String>, bool)>,
        temporals: Vec<(String, Vec<String>, String, bool)>,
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
    AddColumnIdentity {
        schema: String,
        table: String,
        column: String,
        options: Option<IdentitySeqOptions>,
    },
    DropColumnIdentity {
        schema: String,
        table: String,
        column: String,
    },
    AddTemporalConstraint {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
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
    RestartIdentity {
        schema: String,
        table: String,
        column: String,
        start_with: i64,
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
    RepackTable {
        schema: String,
        table: String,
        using_index: Option<String>,
        concurrently: bool,
        analyze: bool,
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
    GrantSchema {
        schema: String,
        role: String,
        scope: GrantScope,
    },
    RevokeSchema {
        schema: String,
        role: String,
        scope: GrantScope,
    },
    CreateSequence {
        schema: String,
        name: String,
        data_type: super::SequenceDataType,
        if_not_exists: bool,
    },
    AlterSequenceOwnedBy {
        schema: String,
        name: String,
        table_schema: String,
        table: String,
        column: String,
    },
    DropSequence {
        schema: String,
        name: String,
        if_exists: bool,
    },
    SetTablePersistence {
        schema: String,
        table: String,
        unlogged: bool,
    },
    SetComment {
        target: CommentTarget,
        comment: Option<String>,
    },
    CreateView {
        schema: String,
        name: String,
        query_sql: String,
        or_replace: bool,
    },
    DropView {
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    },
    CreateMaterializedView {
        schema: String,
        name: String,
        query_sql: String,
        with_data: bool,
        if_not_exists: bool,
    },
    RefreshMaterializedView {
        schema: String,
        name: String,
        concurrently: bool,
        with_data: bool,
    },
    DropMaterializedView {
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    },
    CreateFunction {
        schema: String,
        name: String,
        args: Vec<FunctionArg>,
        returns: String,
        volatility: FunctionVolatility,
        parallel: FunctionParallel,
        strict: bool,
        body: FunctionBody,
        or_replace: bool,
    },
    DropFunction {
        schema: String,
        name: String,
        arg_types: Vec<String>,
        if_exists: bool,
        cascade: bool,
    },
    CreateTriggerFunction {
        schema: String,
        name: String,
        stmts: Vec<PlpgsqlStmt>,
        or_replace: bool,
        security_definer: bool,
    },
    DropTriggerFunction {
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    },
    CreateTrigger {
        spec: CreateTriggerSpec,
    },
    DropTrigger {
        schema: String,
        table: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    },
    BackfillEnumFk {
        spec: BackfillEnumFkSpec,
    },
    DeallocateAll,
}
