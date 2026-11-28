# Act II · Chapter 7 — Payments (STI) & Staff Tasks (CTI)

By Saturday morning, The Elephant Dormitory has two genuinely different polymorphism problems:

1. **Payments (`CardPayment`, `BankTransfer`, `VoucherPayment`):** Three tiny variants that share almost every column and are always queried together on the folio ledger → **Single-Table Inheritance (STI)**.
2. **Staff Tasks (`CleaningTask`, `MaintenanceTask`):** Housekeepers track towel counts and peanut-refill kilograms, while maintenance crews track welder flags and spare-parts costs → **Class-Table Inheritance (CTI, `joined=True`)**.

In both cases, `pgdorm` **forbids raw string discriminators**: `pg.discriminator(...)` must point to a `pg.TypeTable` integer PK, and PostgreSQL enforces strict variant disjointness with auto-generated `CHECK` constraints.

## STI & CTI Models

{{schema: Payment, CardPayment, BankTransfer, VoucherPayment, Task, CleaningTask, MaintenanceTask}}

## Polymorphic Payments (STI)

Querying the root `Payment` table automatically hydrates exact Python subclasses (`CardPayment`, `BankTransfer`, `VoucherPayment`), while querying a specific variant auto-injects `WHERE "payment_method_id" = $1`:

{{code: inheritance_payments_tasks#polymorphic_payments_sti}}

## Joined Staff Tasks (CTI)

Inserting a `CleaningTask` or `MaintenanceTask` writes both the parent `task` row and the child subtype table **atomically in 1 RTT** via a PostgreSQL writable CTE — while `pg.select(Task)` reads the unified work queue without unnecessary joins:

{{code: inheritance_payments_tasks#joined_tasks_cti}}

!!! note "Deep Dive"
    See `tests/models/inheritance/README.md` (STI disjoint `CHECK` constraints) and `tests/models/grid/README.md` (CTI & `pg.insert_subtype`).
