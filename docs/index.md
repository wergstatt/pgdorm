# Welcome to The Elephant Dormitory

![The Elephant Dormitory](assets/cover_dormitory.svg)

Learning an ORM from synthetic `Foo` and `Bar` tables is forgettable. Learning **`pgdorm`** by helping a young night-shift developer keep a chaotic hostel for elephants from collapsing under double bookings, 9-ton penthouses, and millions of trunk-keycard scans? That sticks.

## How This Book Works

Every code snippet in this tutorial is **absorbed verbatim** from a standalone, runnable Python 3.14 script in `examples/` — zero copy-pasted docs, zero drift.

- **Complexity-indexed filenames:** Each example is prefixed with its exact zero-padded line count (`083_hello_dorm.py`, `156_arrow_polars_analytics.py`), so `ls examples/` reads naturally from trivial CRUD to partitioned Arrow/Polars analytics.
- **One canonical schema:** All examples share `examples/schema.py`, revealed progressively as the story unfolds alongside pure-Rust `pg.to_svg_erd(...)` diagrams.
- **Pythonic `sqllogictest` verification:** Inline `# =>` comments show exact output right beneath every `print(...)` and are executed live against PostgreSQL 18 by `tests/test_examples.py` on every commit.

## Run Any Example Locally

```bash
docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/083_hello_dorm.py
```

Ready for your first shift? Start at the **[Prologue — Night Shift Begins](story/00_prologue.md)**.
