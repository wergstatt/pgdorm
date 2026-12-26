//! Per-stage deduplication of repeated subquery atoms in SQL coverage probes.
//!
//! Extracts repeated subquery atoms (`EXISTS`, `IN (SELECT ...)`, `= ANY (ARRAY (SELECT ...))`,
//! typed scalar subqueries, and `ProbeBool::{ExistsAst, LtInt8Count, CountGt}`) into per-row
//! `LEFT JOIN LATERAL (...) AS _cov_sq<k> ON TRUE` projections while preserving exact
//! short-circuit guard order, then substitutes `_cov_sq<k>._v` across `probes`,
//! `laterals.guards`, and `gates`.

use crate::ast::{BinOp, Expr, FuncExpr, SelectItem, SelectStmt};
use crate::coverage::extract::ProbeBool;
use crate::visit::{map_expr, AstMapper};

use super::CorrelatedLateral;

const CAND_PREFIX: &str = "__cov_cand_";

#[derive(Debug, Clone, PartialEq)]
pub(super) enum SubqueryAtom {
    BoolExpr(Expr),
    ScalarExpr(Expr),
    Probe(ProbeBool),
}

pub(super) struct DedupSubquery {
    pub(super) guards: Vec<ProbeBool>,
    pub(super) atom: SubqueryAtom,
}

pub(super) struct DedupedStage {
    pub(super) probes: Vec<(usize, ProbeBool)>,
    pub(super) lateral_guards: Vec<Vec<ProbeBool>>,
    pub(super) gates: Vec<ProbeBool>,
    pub(super) sq_laterals: Vec<DedupSubquery>,
}

struct Candidate {
    guards: Vec<ProbeBool>,
    atom: SubqueryAtom,
    count: usize,
}

enum Resolution {
    Keep(usize),
    Inline(SubqueryAtom),
}

fn cand_col(id: usize) -> Expr {
    Expr::Column {
        table: Some(format!("{CAND_PREFIX}{id}")),
        name: "_v".to_owned(),
    }
}

fn sq_col(idx: usize) -> Expr {
    Expr::Column {
        table: Some(format!("_cov_sq{idx}")),
        name: "_v".to_owned(),
    }
}

fn parse_cand_id(table: Option<&str>) -> Option<usize> {
    table?.strip_prefix(CAND_PREFIX)?.parse().ok()
}

fn scalar_subquery_has_known_type(sub: &SelectStmt) -> bool {
    let proj = sub
        .items
        .iter()
        .find(|it| !matches!(it, SelectItem::Distinct(_)));
    !matches!(
        proj,
        None | Some(SelectItem::Expr {
            expr: Expr::Null,
            ..
        })
    )
}

fn is_coalesce_func(func: &FuncExpr) -> bool {
    let lower = func.name.as_str().to_ascii_lowercase();
    lower.strip_prefix("pg_catalog.").unwrap_or(&lower) == "coalesce" && !func.args.is_empty()
}

fn map_pb_leaf_exprs(pb: &ProbeBool, f: &mut impl FnMut(&Expr) -> Expr) -> Option<ProbeBool> {
    Some(match pb {
        ProbeBool::IsTrue(e) => ProbeBool::IsTrue(f(e)),
        ProbeBool::IsFalse(e) => ProbeBool::IsFalse(f(e)),
        ProbeBool::IsNotTrue(e) => ProbeBool::IsNotTrue(f(e)),
        ProbeBool::IsNotFalse(e) => ProbeBool::IsNotFalse(f(e)),
        ProbeBool::IsNull(e) => ProbeBool::IsNull(f(e)),
        ProbeBool::IsNotNull(e) => ProbeBool::IsNotNull(f(e)),
        ProbeBool::EqIsTrue(a, b) => ProbeBool::EqIsTrue(f(a), f(b)),
        ProbeBool::EqIsNotTrue(a, b) => ProbeBool::EqIsNotTrue(f(a), f(b)),
        _ => return None,
    })
}

struct Collector {
    candidates: Vec<Candidate>,
}

impl Collector {
    fn register(&mut self, atom: SubqueryAtom, guards: &[ProbeBool]) -> usize {
        if let Some(pos) = self
            .candidates
            .iter()
            .position(|c| c.atom == atom && c.guards == guards)
        {
            self.candidates[pos].count += 1;
            return pos;
        }
        let id = self.candidates.len();
        self.candidates.push(Candidate {
            guards: guards.to_vec(),
            atom,
            count: 1,
        });
        id
    }

    fn rewrite_guard_chain(&mut self, guards: &[ProbeBool], base: &[ProbeBool]) -> Vec<ProbeBool> {
        let mut cur = base.to_vec();
        let mut out = Vec::with_capacity(guards.len());
        for g in guards {
            let ng = self.rewrite_probe_bool(g, &cur);
            cur.push(ng.clone());
            out.push(ng);
        }
        out
    }

    fn rewrite_probe_bool(&mut self, pb: &ProbeBool, guards: &[ProbeBool]) -> ProbeBool {
        if let Some(mapped) = map_pb_leaf_exprs(pb, &mut |e| self.rewrite_expr(e, guards)) {
            return mapped;
        }
        match pb {
            ProbeBool::ExistsAst(_) | ProbeBool::LtInt8Count { .. } | ProbeBool::CountGt { .. } => {
                ProbeBool::SqRef(self.register(SubqueryAtom::Probe(pb.clone()), guards))
            }
            ProbeBool::Guarded { guards: gs, check } => {
                let new_gs = self.rewrite_guard_chain(gs, guards);
                let mut check_guards = guards.to_vec();
                check_guards.extend(new_gs.iter().cloned());
                ProbeBool::Guarded {
                    guards: new_gs,
                    check: Box::new(self.rewrite_probe_bool(check, &check_guards)),
                }
            }
            ProbeBool::And(ps) => ProbeBool::And(
                ps.iter()
                    .map(|p| self.rewrite_probe_bool(p, guards))
                    .collect(),
            ),
            ProbeBool::Or(ps) => ProbeBool::Or(
                ps.iter()
                    .map(|p| self.rewrite_probe_bool(p, guards))
                    .collect(),
            ),
            ProbeBool::Not(inner) => {
                ProbeBool::Not(Box::new(self.rewrite_probe_bool(inner, guards)))
            }
            other => other.clone(),
        }
    }

    fn rewrite_expr(&mut self, expr: &Expr, guards: &[ProbeBool]) -> Expr {
        map_expr(
            expr,
            &mut ExprCollector {
                collector: self,
                guards,
            },
        )
    }

    fn rewrite_case(
        &mut self,
        whens: &[(Expr, Expr)],
        else_expr: Option<&Expr>,
        guards: &[ProbeBool],
    ) -> Expr {
        let mut fallthrough = guards.to_vec();
        let mut new_whens = Vec::with_capacity(whens.len());
        for (cond, res) in whens {
            let new_cond = self.rewrite_expr(cond, &fallthrough);
            let mut res_guards = fallthrough.clone();
            res_guards.push(ProbeBool::IsTrue(new_cond.clone()));
            let new_res = self.rewrite_expr(res, &res_guards);
            fallthrough.push(ProbeBool::IsNotTrue(new_cond.clone()));
            new_whens.push((new_cond, new_res));
        }
        Expr::Case {
            whens: new_whens,
            else_expr: else_expr.map(|el| Box::new(self.rewrite_expr(el, &fallthrough))),
        }
    }

    fn rewrite_coalesce(&mut self, func: &FuncExpr, guards: &[ProbeBool]) -> Expr {
        let mut prior_nulls = guards.to_vec();
        let mut new_args = Vec::with_capacity(func.args.len());
        for arg in &func.args {
            let new_arg = self.rewrite_expr(arg, &prior_nulls);
            prior_nulls.push(ProbeBool::IsNull(new_arg.clone()));
            new_args.push(new_arg);
        }
        let mut updated = func.clone();
        updated.args = new_args;
        Expr::Func(Box::new(updated))
    }
}

struct ExprCollector<'a> {
    collector: &'a mut Collector,
    guards: &'a [ProbeBool],
}

impl AstMapper for ExprCollector<'_> {
    fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
        match expr {
            Expr::Binary {
                left,
                op: op @ (BinOp::And | BinOp::Or),
                right,
            } => {
                let new_left = self.collector.rewrite_expr(left, self.guards);
                let mut right_guards = self.guards.to_vec();
                right_guards.push(if matches!(op, BinOp::And) {
                    ProbeBool::IsNotFalse(new_left.clone())
                } else {
                    ProbeBool::IsNotTrue(new_left.clone())
                });
                let new_right = self.collector.rewrite_expr(right, &right_guards);
                Some(Expr::Binary {
                    left: Box::new(new_left),
                    op: op.clone(),
                    right: Box::new(new_right),
                })
            }
            Expr::Case { whens, else_expr } => Some(self.collector.rewrite_case(
                whens,
                else_expr.as_deref(),
                self.guards,
            )),
            Expr::Func(f) if is_coalesce_func(f) => {
                Some(self.collector.rewrite_coalesce(f, self.guards))
            }
            Expr::Exists { .. } => Some(cand_col(
                self.collector
                    .register(SubqueryAtom::BoolExpr(expr.clone()), self.guards),
            )),
            Expr::InSubquery {
                expr: lhs,
                subquery,
                negated,
            } => {
                let atom = Expr::InSubquery {
                    expr: Box::new(self.collector.rewrite_expr(lhs, self.guards)),
                    subquery: subquery.clone(),
                    negated: *negated,
                };
                Some(cand_col(
                    self.collector
                        .register(SubqueryAtom::BoolExpr(atom), self.guards),
                ))
            }
            Expr::EqAnyArraySubquery {
                expr: lhs,
                subquery,
            } => {
                let atom = Expr::EqAnyArraySubquery {
                    expr: Box::new(self.collector.rewrite_expr(lhs, self.guards)),
                    subquery: subquery.clone(),
                };
                Some(cand_col(
                    self.collector
                        .register(SubqueryAtom::BoolExpr(atom), self.guards),
                ))
            }
            Expr::ScalarSubquery(sub) => Some(if scalar_subquery_has_known_type(sub) {
                cand_col(
                    self.collector
                        .register(SubqueryAtom::ScalarExpr(expr.clone()), self.guards),
                )
            } else {
                expr.clone()
            }),
            _ => None,
        }
    }

    fn map_subquery(&mut self, sub: &SelectStmt) -> SelectStmt {
        sub.clone()
    }
}

struct ExprResolver<'a>(&'a [Resolution]);

impl AstMapper for ExprResolver<'_> {
    fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
        let Expr::Column { table, .. } = expr else {
            return None;
        };
        match self.0.get(parse_cand_id(table.as_deref())?)? {
            Resolution::Keep(sq_idx) => Some(sq_col(*sq_idx)),
            Resolution::Inline(SubqueryAtom::BoolExpr(e) | SubqueryAtom::ScalarExpr(e)) => {
                Some(e.clone())
            }
            Resolution::Inline(SubqueryAtom::Probe(_)) => None,
        }
    }

    fn map_subquery(&mut self, sub: &SelectStmt) -> SelectStmt {
        sub.clone()
    }
}

fn resolve_expr(expr: &Expr, res: &[Resolution]) -> Expr {
    map_expr(expr, &mut ExprResolver(res))
}

fn resolve_probe_bool(pb: &ProbeBool, res: &[Resolution]) -> ProbeBool {
    if let Some(mapped) = map_pb_leaf_exprs(pb, &mut |e| resolve_expr(e, res)) {
        return mapped;
    }
    match pb {
        ProbeBool::SqRef(id) => match res.get(*id) {
            Some(Resolution::Keep(sq_idx)) => ProbeBool::SqRef(*sq_idx),
            Some(Resolution::Inline(SubqueryAtom::Probe(orig))) => orig.clone(),
            _ => pb.clone(),
        },
        ProbeBool::Guarded { guards, check } => ProbeBool::Guarded {
            guards: guards.iter().map(|g| resolve_probe_bool(g, res)).collect(),
            check: Box::new(resolve_probe_bool(check, res)),
        },
        ProbeBool::And(ps) => {
            ProbeBool::And(ps.iter().map(|p| resolve_probe_bool(p, res)).collect())
        }
        ProbeBool::Or(ps) => ProbeBool::Or(ps.iter().map(|p| resolve_probe_bool(p, res)).collect()),
        ProbeBool::Not(inner) => ProbeBool::Not(Box::new(resolve_probe_bool(inner, res))),
        other => other.clone(),
    }
}

fn resolve_atom(atom: &SubqueryAtom, res: &[Resolution]) -> SubqueryAtom {
    match atom {
        SubqueryAtom::BoolExpr(e) => SubqueryAtom::BoolExpr(resolve_expr(e, res)),
        SubqueryAtom::ScalarExpr(e) => SubqueryAtom::ScalarExpr(resolve_expr(e, res)),
        SubqueryAtom::Probe(pb) => SubqueryAtom::Probe(resolve_probe_bool(pb, res)),
    }
}

/// Extract repeated subquery atoms across a stage's `probes`, `laterals.guards`, and `gates`.
///
/// Returns `None` when no subquery atom repeats (`count < 2`), leaving zero-subquery and
/// single-use stages untouched.
pub(super) fn dedup_stage_subqueries(
    probes: &[(usize, ProbeBool)],
    laterals: &[CorrelatedLateral],
    gates: &[ProbeBool],
) -> Option<DedupedStage> {
    let mut collector = Collector {
        candidates: Vec::new(),
    };
    let tmp_probes: Vec<(usize, ProbeBool)> = probes
        .iter()
        .map(|(idx, pb)| (*idx, collector.rewrite_probe_bool(pb, &[])))
        .collect();
    let tmp_lat_guards: Vec<Vec<ProbeBool>> = laterals
        .iter()
        .map(|lat| collector.rewrite_guard_chain(&lat.guards, &[]))
        .collect();
    let tmp_gates: Vec<ProbeBool> = gates
        .iter()
        .map(|g| collector.rewrite_probe_bool(g, &[]))
        .collect();

    if !collector.candidates.iter().any(|c| c.count >= 2) {
        return None;
    }

    let mut res = Vec::with_capacity(collector.candidates.len());
    let mut sq_laterals = Vec::new();
    for cand in &collector.candidates {
        let guards: Vec<ProbeBool> = cand
            .guards
            .iter()
            .map(|g| resolve_probe_bool(g, &res))
            .collect();
        let atom = resolve_atom(&cand.atom, &res);
        if cand.count >= 2 {
            let sq_idx = sq_laterals.len();
            sq_laterals.push(DedupSubquery { guards, atom });
            res.push(Resolution::Keep(sq_idx));
        } else {
            res.push(Resolution::Inline(atom));
        }
    }

    Some(DedupedStage {
        probes: tmp_probes
            .iter()
            .map(|(idx, pb)| (*idx, resolve_probe_bool(pb, &res)))
            .collect(),
        lateral_guards: tmp_lat_guards
            .iter()
            .map(|gs| gs.iter().map(|g| resolve_probe_bool(g, &res)).collect())
            .collect(),
        gates: tmp_gates
            .iter()
            .map(|g| resolve_probe_bool(g, &res))
            .collect(),
        sq_laterals,
    })
}
