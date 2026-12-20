//! Extended Query message encoding, format resolution, and LRU prepared-statement allocation.

use std::sync::Arc;

use bytes::BytesMut;
use pgdorm_compiler::CompiledQuery;
use postgres_protocol::message::frontend;

use crate::codec::{encode_value, is_binary_supported_oid};
use crate::config::PoolMode;
use crate::conn::{PgConn, PreparedEntry, STMT_CACHE_CAPACITY};
use crate::error::WireError;
use crate::row::ColumnMeta;

pub(crate) struct PreparedBind {
    pub(crate) sql: String,
    pub(crate) op_tag: Option<String>,
    pub(crate) shape_hash: u64,
    pub(crate) cache_key: (u64, Vec<u32>),
    pub(crate) stmt_name: String,
    pub(crate) need_parse: bool,
    pub(crate) cacheable: bool,
    pub(crate) cached_columns: Option<Arc<Vec<ColumnMeta>>>,
    pub(crate) result_formats: Vec<i16>,
}

pub(crate) struct BatchBufs {
    pub(crate) parsed: Vec<((u64, Vec<u32>), String)>,
    pub(crate) used_names: Vec<String>,
    pub(crate) evicted: Vec<((u64, Vec<u32>), PreparedEntry)>,
    pub(crate) pre_close: BytesMut,
    pub(crate) stmts: BytesMut,
    pub(crate) post_close: BytesMut,
}

impl BatchBufs {
    pub(crate) fn with_capacity(cap: usize) -> Self {
        Self {
            parsed: Vec::new(),
            used_names: Vec::new(),
            evicted: Vec::new(),
            pre_close: BytesMut::new(),
            stmts: BytesMut::with_capacity(cap),
            post_close: BytesMut::new(),
        }
    }
}

fn ensure_column_formats(
    cols: Arc<Vec<ColumnMeta>>,
    result_formats: &[i16],
) -> Arc<Vec<ColumnMeta>> {
    let matches = cols.iter().enumerate().all(|(i, c)| {
        let want = if result_formats.len() == 1 {
            result_formats[0]
        } else {
            *result_formats.get(i).unwrap_or(&1)
        };
        c.format == want
    });
    if matches {
        return cols;
    }
    let mut updated: Vec<ColumnMeta> = cols.as_ref().clone();
    overlay_result_formats(&mut updated, result_formats);
    Arc::new(updated)
}

struct StmtFrameSpec<'a> {
    query: &'a CompiledQuery,
    stmt_name: &'a str,
    param_oids: &'a [u32],
    need_parse: bool,
    need_describe_p: bool,
    result_formats: &'a [i16],
}

fn encode_stmt_frames(spec: &StmtFrameSpec<'_>, frame: &mut BytesMut) -> Result<(), WireError> {
    if spec.need_parse {
        frontend::parse(
            spec.stmt_name,
            &spec.query.sql,
            spec.param_oids.iter().copied(),
            frame,
        )?;
        frontend::describe(b'S', spec.stmt_name, frame)?;
    }
    let param_formats = spec
        .query
        .param_types
        .iter()
        .map(|ty| i16::from(!ty.uses_text_param_format()));
    frontend::bind(
        "",
        spec.stmt_name,
        param_formats,
        spec.query.params.iter(),
        |val, buf| {
            encode_value(val, buf)
                .map_err(|e| Box::new(e) as Box<dyn std::error::Error + Sync + Send>)
        },
        spec.result_formats.iter().copied(),
        frame,
    )
    .map_err(|e| match e {
        frontend::BindError::Conversion(err) => WireError::Codec(err.to_string()),
        frontend::BindError::Serialization(io) => WireError::Io(io),
    })?;
    // Transaction pooling (PgBouncer) can switch backends after ALTER COLUMN TYPE without 0A000.
    if spec.need_describe_p {
        frontend::describe(b'P', "", frame)?;
    }
    frontend::execute("", 0, frame)?;
    frontend::close(b'P', "", frame)?;
    Ok(())
}

/// Overlay `Bind`'s requested result formats onto `ColumnMeta` (`Describe` always reports `0`).
pub(crate) fn overlay_result_formats(cols: &mut [ColumnMeta], result_formats: &[i16]) {
    for (i, col) in cols.iter_mut().enumerate() {
        col.format = if result_formats.len() == 1 {
            result_formats[0]
        } else {
            *result_formats.get(i).unwrap_or(&1)
        };
    }
}

fn resolve_result_formats(
    query_formats: &[i16],
    cached_columns: Option<&[ColumnMeta]>,
) -> Vec<i16> {
    if let Some(cols) = cached_columns.filter(|c| !c.is_empty()) {
        cols.iter()
            .enumerate()
            .map(|(i, c)| {
                let compile_fmt = if query_formats.len() == 1 {
                    query_formats[0]
                } else {
                    *query_formats.get(i).unwrap_or(&1)
                };
                i16::from(compile_fmt != 0 && is_binary_supported_oid(c.pg_oid))
            })
            .collect()
    } else if !query_formats.is_empty() {
        query_formats.to_vec()
    } else {
        vec![1i16]
    }
}

impl PgConn {
    fn should_cache_shape(
        &mut self,
        query: &CompiledQuery,
        cache_key: &(u64, Vec<u32>),
        force_unnamed: bool,
    ) -> bool {
        let base_cacheable = !force_unnamed
            && self.prepared_statements
            && query.is_safe_to_cache_prepared
            && query.shape_hash != 0
            && !self.unnamed_pinned.contains(cache_key);
        if !base_cacheable {
            return false;
        }
        if self.prepare_threshold <= 1 || self.stmt_cache.contains(cache_key) {
            return true;
        }
        if self.shape_counts.len() >= 4096 && !self.shape_counts.contains_key(cache_key) {
            self.shape_counts.clear();
        }
        let count = self.shape_counts.entry(cache_key.clone()).or_insert(0);
        *count = count.saturating_add(1);
        *count >= self.prepare_threshold
    }

    pub(crate) fn rollback_batch_evictions(&mut self, bufs: BatchBufs) {
        for (key, entry) in bufs.evicted.into_iter().rev() {
            self.stmt_cache.put(key, entry);
        }
    }

    pub(crate) fn assemble_pipeline_write_buf(
        &mut self,
        bufs: &BatchBufs,
    ) -> Result<(), WireError> {
        self.write_buf.clear();
        for name in self.pending_close_stmts.drain(..) {
            frontend::close(b'S', &name, &mut self.write_buf)?;
        }
        self.write_buf.extend_from_slice(&bufs.pre_close);
        self.write_buf.extend_from_slice(&bufs.stmts);
        self.write_buf.extend_from_slice(&bufs.post_close);
        frontend::sync(&mut self.write_buf);
        Ok(())
    }

    fn commit_prepared_alloc(
        &mut self,
        cache_key: &(u64, Vec<u32>),
        stmt_name: &str,
        bufs: &mut BatchBufs,
    ) -> Result<(), WireError> {
        if self.stmt_cache.len() + bufs.parsed.len() >= STMT_CACHE_CAPACITY {
            if let Some((old_key, old)) = self.stmt_cache.pop_lru() {
                let close_dst = if bufs.used_names.iter().any(|n| n == &old.name) {
                    &mut bufs.post_close
                } else {
                    &mut bufs.pre_close
                };
                frontend::close(b'S', &old.name, close_dst)?;
                bufs.evicted.push((old_key, old));
            }
        }
        self.next_stmt_id += 1;
        bufs.parsed.push((cache_key.clone(), stmt_name.to_owned()));
        Ok(())
    }

    /// Encode `Parse` (if cold) + `Bind` + optional `Describe(P)` + `Execute("", 0)` + `Close(P)`
    /// into `bufs.stmts`, queuing LRU eviction `Close(S)` onto `bufs.pre_close` (or `bufs.post_close`
    /// if the evicted statement was already referenced earlier in this batch) only after `encode_value`
    /// succeeds.
    pub(crate) fn prepare_and_bind(
        &mut self,
        query: &CompiledQuery,
        force_unnamed: bool,
        bufs: &mut BatchBufs,
    ) -> Result<PreparedBind, WireError> {
        let param_oids: Vec<u32> = query.param_types.iter().map(|t| t.pg_oid()).collect();
        let cache_key = (query.shape_hash, param_oids);
        let cacheable = self.should_cache_shape(query, &cache_key, force_unnamed);
        let cached = cacheable
            .then(|| self.stmt_cache.get(&cache_key).cloned())
            .flatten();
        let in_batch = (cached.is_none() && cacheable)
            .then(|| {
                bufs.parsed
                    .iter()
                    .find(|(k, _)| k == &cache_key)
                    .map(|(_, n)| n.clone())
            })
            .flatten();
        let (stmt_name, need_parse, allocated_new, cached_columns) = if let Some(entry) = cached {
            (entry.name, false, false, Some(entry.columns))
        } else if let Some(name) = in_batch {
            (name, false, false, None)
        } else if cacheable {
            (format!("s{}", self.next_stmt_id + 1), true, true, None)
        } else {
            (String::new(), true, false, None)
        };

        let result_formats = resolve_result_formats(
            &query.result_formats,
            cached_columns.as_deref().map(Vec::as_slice),
        );
        let saved_len = bufs.stmts.len();
        let need_describe_p = !need_parse && self.pool_mode == PoolMode::Transaction;
        let frame_spec = StmtFrameSpec {
            query,
            stmt_name: &stmt_name,
            param_oids: &cache_key.1,
            need_parse,
            need_describe_p,
            result_formats: &result_formats,
        };
        if let Err(err) = encode_stmt_frames(&frame_spec, &mut bufs.stmts) {
            bufs.stmts.truncate(saved_len);
            return Err(err);
        }
        let cached_columns =
            cached_columns.map(|cols| ensure_column_formats(cols, &result_formats));

        if allocated_new {
            self.commit_prepared_alloc(&cache_key, &stmt_name, bufs)?;
        }
        if !stmt_name.is_empty() {
            bufs.used_names.push(stmt_name.clone());
        }
        Ok(PreparedBind {
            sql: query.sql.clone(),
            op_tag: query.op_tag.clone(),
            shape_hash: query.shape_hash,
            cache_key,
            stmt_name,
            need_parse,
            cacheable,
            cached_columns,
            result_formats,
        })
    }
}
