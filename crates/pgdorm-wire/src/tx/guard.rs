//! RAII cancellation guard and control-query builder for `PgTx`.

use pgdorm_compiler::CompiledQuery;

use crate::tx::PgTx;

pub fn control_query(sql: String) -> CompiledQuery {
    CompiledQuery {
        sql,
        shape_hash: 0,
        param_types: Vec::new(),
        params: Vec::new(),
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: false,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
        is_retry_safe: false,
    }
}

/// RAII drop guard that immediately sends `CancelRequest`, discards the dirty socket, and
/// poisons `PgTx` if an awaited in-transaction wire future is cancelled mid-flight.
pub(crate) struct TxInFlightGuard<'a> {
    pub(crate) tx: &'a mut PgTx,
    armed: bool,
}

impl<'a> TxInFlightGuard<'a> {
    pub(crate) fn new(tx: &'a mut PgTx) -> Self {
        Self { tx, armed: true }
    }

    pub(crate) fn disarm(mut self) {
        self.armed = false;
    }
}

impl Drop for TxInFlightGuard<'_> {
    fn drop(&mut self) {
        if self.armed && self.tx.conn_is_in_flight() {
            self.tx.poison_aborted();
        }
    }
}
