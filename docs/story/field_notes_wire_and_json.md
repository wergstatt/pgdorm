# Straight From the Wire (Slot Hydration, JSON Modes & Concierge Search)

<!-- dorm:hero -->
**Queries, Joins & Hydration** · 🕛 Post-Launch · 17:00 · ⏱ 6 min read · 🥜🥜🥜🥜◌

`Direct Slot Hydration` · `pool.json(mode="server"|"client")` · `ts_match() & ts_rank()` · `INSERT ... SELECT`

▶ Run it yourself: [`examples/wire_slots_and_json_modes.py`](../../examples/wire_slots_and_json_modes.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 17:00. The lobby dashboard needs two different shapes from the same PostgreSQL database: typed Python objects for business rules and raw JSON bytes for the HTTP edge — plus full-text concierge search.*
>
> **👩‍💻 Maya (neutral):** We keep serializing rows into Python objects only to dump them right back to JSON. And the concierge desk wants full-text note search plus 1-RTT archival.
>
> **🦛 Otis (smug):** Pick the output path that matches the consumer. **Direct Slot Hydration** writes PG v3 binary frames straight into CPython `__slots__`, **Server JSON Aggregation** (`JsonMode.SERVER`, default) emits schema-compliant UTF-8 JSON straight from PostgreSQL with zero Python row objects, and **Client JSON Serialization** (`JsonMode.CLIENT`, opt-in) encodes decoded wire cells on the client when you want to offload JSON formatting CPU from PostgreSQL or run custom `TypeDecorator` transforms.

## 1. Direct Slot Hydration & Narrow DTOs

When your Python code needs domain objects, `pool.all(Guest)` uses **Direct Slot Hydration**: `pgdorm` decodes PostgreSQL v3 binary `DataRow` frames straight into pre-bound `__slots__` descriptors with zero `__dict__` allocation (~389 B/row, 1 RTT). When a caller only needs a few fields, `.into(GuestBadgeRow)` projects and hydrates just those columns directly into a compact `@dataclass(frozen=True, slots=True)`:

<!-- dorm:code wire_slots_and_json_modes#slot_hydration_and_compact_models -->
```python title="examples/wire_slots_and_json_modes.py · slot_hydration_and_compact_models" hl_lines="10 12"
async def slot_hydration_and_compact_models(pool: pgd.Pool) -> None:
    # Direct Slot Hydration + narrow __slots__ DTO projection pipelined together in 1 RTT.
    async with pool.trace() as tr_slots, pool.pipeline() as pipe:
        h_guests = pipe.add(pgd.select(Guest).order_by(Guest.guest_id.asc()))
        h_badges = pipe.add(pgd.select(Guest).order_by(Guest.guest_id.asc()).into(GuestBadgeRow))
    guests = h_guests.all()
    badges = h_badges.all()
    has_dict = any(hasattr(g, "__dict__") for g in guests)
    print(f"slots ({tr_slots.rtts} RTT, __dict__={has_dict}): {len(guests)} guests")
    # => slots (1 RTT, __dict__=False): 5 guests
    print(f"dto ({tr_slots.rtts} RTT): {len(badges)} rows x 3 cols")
    # => dto (1 RTT): 5 rows x 3 cols
```
<!-- /dorm:code -->

---

## 2. Wire JSON Transcoding (`mode="client"`) vs. Server JSON Aggregation (`mode="server"`)

When an API endpoint only needs UTF-8 JSON bytes, hydrating Python objects just to call `json.dumps()` wastes both CPU and memory. `pgdorm` offers two 1-RTT JSON output paths:

| Mode | Where JSON is built | Wire format | `Decimal`, `Range`, `timedelta`, `datetime` | Best for |
| :--- | :--- | :--- | :--- | :--- |
| `JsonMode.SERVER` (default) | **Server JSON Aggregation** in PostgreSQL (decorrelated CTE `coalesce(json_agg(json_build_object(...)), '[]'::json)`) | Single UTF-8 JSON bytes payload | Canonical Pydantic JSON schema (`"95.00"`, `{"lower":…,"upper":…,"lower_inc":…,"upper_inc":…,"empty":…}`, ISO-8601 `"P1DT1M30S"`, UTC `Z`) | Default for flat and nested `.include()` / `.into()` HTTP API payloads with minimal client CPU and peak heap |
| `JsonMode.CLIENT` (opt-in) | **Client JSON Serialization** from decoded binary wire cells | Compact PG binary `DataRow` | Identical canonical Pydantic JSON schema (round-trips via `TypeAdapter(T).validate_json(...)`) | Offloading serialization CPU from PostgreSQL or custom Python `TypeDecorator` transforms |

<!-- dorm:code wire_slots_and_json_modes#client_vs_server_json_modes -->
```python title="examples/wire_slots_and_json_modes.py · client_vs_server_json_modes" hl_lines="22"
async def client_vs_server_json_modes(pool: pgd.Pool) -> None:
    q = (
        pgd.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .order_by(GuestReview.guest_review_id.asc())
    )

    # Client JSON Serialization (JsonMode.CLIENT, opt-in): binary wire cells -> canonical JSON.
    async with pool.trace() as tr_client:
        client_bytes = await pool.json(q, mode=pgd.enums.JsonMode.CLIENT)

    # Server JSON Aggregation (JsonMode.SERVER, default): PG emits canonical schema-aligned JSON.
    async with pool.trace() as tr_server:
        server_bytes = await pool.json(q, mode=pgd.enums.JsonMode.SERVER)

    client_first = json.loads(client_bytes)[0]
    server_first = json.loads(server_bytes)[0]
    print(
        f"client ({tr_client.rtts} RTT, score={client_first['score']!r}) vs "
        f"server ({tr_server.rtts} RTT, score={server_first['score']!r})"
    )
    # => client (1 RTT, score='95.00') vs server (1 RTT, score='95.00')
```
<!-- /dorm:code -->

> [!TIP]
> **Choosing between `mode="client"` and `mode="server"` — and nested graphs**
>
> `pool.json()` defaults to **`JsonMode.SERVER`**, compiling both flat queries and declarative `Select.include(...).into(Dto)` graphs (1:N, N:1, M:N `through=`, and multi-level nesting) into a decorrelated CTE pipeline (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(json_build_object(...)), '[]'::json) FROM _p LEFT JOIN _c0 ...`) that streams ready-to-send UTF-8 JSON bytes in **1 RTT** with zero Python object allocation (redacting `secret=True` columns on embedded tables to `"<redacted>"`). Both `JsonMode.SERVER` and `JsonMode.CLIENT` emit the exact same canonical Pydantic-compatible JSON schema — string-quoted `Decimal`, structured `Range` objects, ISO-8601 `timedelta`, and session-independent UTC `Z` timestamps — while keeping the zero-cast `row_to_json(...)` fast path for tables with only integers, text, booleans, dates, and UUIDs. Pass `mode=pgd.enums.JsonMode.CLIENT` explicitly whenever you want to offload JSON formatting from PostgreSQL or run custom Python `TypeDecorator` transforms.

---

## 3. PostgreSQL Concierge Search & 1-RTT Archival

The concierge desk needs full-text search across guest reviews (`GuestReview`), relational `featured` filtering, and 1-RTT archival of high-scoring reviews into `GuestReviewArchive` — all without a single line of raw SQL:

- **Full-text search**: `pgd.fn.to_tsvector(...)`, `.ts_match(pgd.fn.websearch_to_tsquery(...))`, and `pgd.fn.ts_rank(...)`.
- **Relational filtering**: `GuestReview.featured.is_true()`.
- **1-RTT archival**: `pgd.insert(GuestReviewArchive).from_select(src).returning(...)`.

<!-- dorm:code wire_slots_and_json_modes#concierge_search_and_archival -->
```python title="examples/wire_slots_and_json_modes.py · concierge_search_and_archival" hl_lines="13 35"
async def concierge_search_and_archival(pool: pgd.Pool) -> None:
    # 1. Full-text search + relational featured filter in 1 RTT.
    query_ts = pgd.fn.websearch_to_tsquery("mud spa OR peanuts", config="english")
    body_vec = pgd.fn.to_tsvector(GuestReview.body, config="english")
    async with pool.trace() as tr_search:
        matches = await pool.all(
            pgd.select(GuestReview)
            .columns(GuestReview.title, pgd.fn.ts_rank(body_vec, query_ts).alias("rank"))
            .where(body_vec.ts_match(query_ts) & GuestReview.featured.is_true())
            .order_by(pgd.fn.ts_rank(body_vec, query_ts).desc())
        )
    print(f"search ({tr_search.rtts} RTT): {[title for title, _rank in matches]}")
    # => search (1 RTT): ['VIP Mud Spa Request']

    # 2. 1-RTT archival via INSERT ... SELECT.
    src = (
        pgd.select(GuestReview)
        .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
        .where(GuestReview.score >= Decimal("80.00"))
    )
    async with pool.trace() as tr_arch:
        archived = await pool.all(
            pgd.insert(GuestReviewArchive)
            .from_select(
                src,
                columns=(
                    GuestReviewArchive.guest_id,
                    GuestReviewArchive.title,
                    GuestReviewArchive.score,
                ),
            )
            .returning(GuestReviewArchive.title)
        )
    print(f"archived ({tr_arch.rtts} RTT): {archived}")
    # => archived (1 RTT): [('VIP Mud Spa Request',)]
```
<!-- /dorm:code -->
