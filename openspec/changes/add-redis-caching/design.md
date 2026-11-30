# Design

## Context

See `proposal.md` for motivation. Constraints that shape the approach:

- `PG` stays; Redis is additive. `app/config/secure.py` already reads secrets from env via `load_dotenv` in `app/__init__.py::load_config`.
- `create_app()` takes no arguments, and `connect_db()` (`app/__init__.py:88`) already calls `db.create_all()` inside an app context. Config is read at import of the config objects, so cache settings must follow the same `from_object` path.
- Response bodies are built by `Success` (`app/core/error.py`) using `app.core.utils.jsonify`, which calls `current_app.json_encoder` → `app/core/json_encoder.py`, which converts model objects through `keys()`/`hide()`/`append()` and mutates their field lists (`lock_fileds()`).
- Image URLs are computed per request from `request.host_url` in `app/libs/url.py` and `EntityModel.get_url` (`app/core/db.py:288`).
- `app/libs/limiter.py` already contains an unwired `cached(timeout, key)` decorator with `SimpleCache`; it has no in-repo importers but is kept as a delegating shim rather than deleted (Decision 4).
- Layering is uneven: some endpoints use DAOs, others query models directly (`app/api/v1/category.py:22,32`, `app/api/v1/banner.py:20`, `app/api/v1/theme.py:29,52`).

## Goals / Non-Goals

**Goals:**

- One small cache module that everything else uses; no second caching abstraction.
- Cached read path produces byte-equivalent JSON to the uncached path.
- Invalidation lives where writes already live (DAO + admin ORM hooks).
- Redis failure is invisible to API clients.

**Non-Goals:**

- No `flask-caching` integration, no cache decorators on routes via `before_request`.
- No caching of write endpoints, auth tokens, or CMS lists not named in the assignment.
- No cache cluster mode, no serialization format migration tooling.

## Decisions

**Decision 1: use `redis-py` directly in `app/core/cache.py`.**
Rationale: assignment mandates a module with `get/set/delete/expire/flush` and a `@cached` decorator, which is a thin layer over `redis.Redis`. Pulling in `flask-caching` would duplicate that surface and add a dependency that must be configured in `create_app()`, which takes no config argument. Alternative rejected: `cachinglib`/`SimpleCache` (in-process only, invisible to gunicorn workers).

**Decision 2: single module-level client created lazily, never at import.**
`app/core/cache.py` keeps a `_client` created on first use from `current_app.config`, with `socket_connect_timeout`/`socket_timeout` of ~0.1–0.2s and `retry_on_timeout=False`. Every operation is wrapped in a helper that catches `RedisError` and returns a miss/no-op, logging once per state change (not per call) to avoid log flooding. This satisfies graceful degradation without an availability probe on the hot path. A `cache_status()` helper exposes the last known state for the stats endpoint.

**Decision 3: cache JSON strings produced by the existing encoder, not ORM objects.**
The cached value is the response payload dict produced by the existing serialization path and dumped with `json.dumps`. ORM instances are never stored: they are detached from the session, carry mutable `fields` lists (`JSONSerializerMixin`), and lazily load relationships (`Product.images`, `Banner.items`, `Theme.products`).
Because image URLs embed `request.host_url`, cache keys include the request host (and scheme when behind a proxy) as part of the scope segment. Alternative considered: store host-independent payloads and rewrite URLs at read time — rejected as more code and a new serialization branch.

**Decision 4: `@cached` lives in `app/core/cache.py`; `app/libs/limiter.py` becomes a shim.**
The new decorator wraps a function, derives a key from an explicit prefix plus the function's arguments (and user id where the caller passes one), returns cached JSON when present, otherwise calls the function and stores the result. Key derivation is explicit rather than inferred from `request.args` — the current limiter infers from `request.path`, which cannot express per-user or per-id keys.

`app/libs/limiter.py` is kept as a backward-compatible shim: it imports `cached` from `app.core.cache` and re-exports it, preserving the legacy `cached(timeout=5*60, key='cached_{}_{}')` signature so the path-based key format still works for any external caller. No second implementation exists — the shim delegates. Grep confirms zero in-repo importers today, so the shim is purely defensive. Alternative rejected: deleting the module, which risks breaking out-of-repo imports for no benefit.

**Decision 5: stampede protection via a short-lived Redis lock.**
`SET key:lock <token> NX EX <n>`; the winner recomputes and writes; losers either return a stale value (if the previous value is kept under a short stale key) or briefly retry, then fall back to recomputing without the lock after the lock wait budget. The lock is always released in `finally` (compare token to avoid deleting another request's lock). Alternative rejected: in-process `threading.Lock` — useless across the 1–4 gunicorn workers and useless for the assignment's concurrency requirement.

**Decision 6: invalidation is called explicitly from the DAO after a successful commit.**
`ProductDao.delete_product`, `ProductDao.reorder_image`, `ThemeDao.append_product`/`delete_product`, `UserDao.*`, `BannerDao.*`, and category writes call `cache.delete_pattern('products:list:*')` etc. after `db.auto_commit()` exits successfully, so a rollback never invalidates. Admin edits bypass DAOs, so `app/extensions/orm_admin/base.py::ModelView` gains `after_model_change`/`after_model_delete` hooks mapping model → cache groups. Alternative rejected: SQLAlchemy event listeners — less greppable, easy to double-fire inside `auto_commit` before commit.

**Decision 7: metrics live in a reserved namespace; flush never wipes the server.**
Counters are stored at `cache:metrics:hits` / `cache:metrics:misses`, a prefix disjoint from every data prefix (`products:`, `categories:`, `banners:`, `user:`). Group invalidation deletes by data prefix only, so metrics are untouched. A full data flush enumerates those known data prefixes with `SCAN` and deletes the matches — it never issues `FLUSHDB` or `FLUSHALL`, which would erase metrics and could destroy keys belonging to other users of the same Redis database.

When Redis is unreachable the stats endpoint responds successfully with `available: false` and `hits`/`misses`/`hit_ratio` set to `null` — no fabricated zeros, since a zero ratio is indistinguishable from a genuinely idle cache. Logging uses `app/core/logger.py`'s existing `print`-based style (the project has no stdlib `logging` configuration) plus the existing `apply_request_log` timing output. Alternative rejected: mirroring counters in Postgres, which adds DB load purely for observability.

**Decision 8: warming is a best-effort startup hook.**
`apply_cache(app)` registered in `register_plugin` after `connect_db`, running warming inside `with app.app_context():` and swallowing all errors. Warming covers the first N product pages, all categories, and the active banner. Alternative rejected: warming on first request — doesn't satisfy "at startup" and adds latency spikes.

**Decision 9: new CMS redprint `cms-cache`, guarded by `admin_required`.**
`app/api/cms/cache.py` with `GET /cms/cache/stats` and `DELETE /cms/cache` (optional `?group=`), registered via `ALL_RP_API_LIST` in `app/config/setting.py` and documented in `app/extensions/api_docs/cms/cache.py`.

Both routes use `@auth.admin_required` with `@api.route_meta(..., mount=False)`. Verified: `admin_required` (`app/core/token_auth.py:40-53`) requires a token, calls `verify_admin` (`:84-90`), loads the user, and raises `AuthFailed` unless `is_admin`. It does not consult `EP_META`, so no permission row is needed — which is exactly why the existing endpoints using it (`app/api/cms/admin.py`, `cms/auth.py`, `cms/group.py`, `cms/route.py`) declare `route_meta(..., mount=False)`. Clearing cache is an infrastructure action, so it belongs to the super-admin tier rather than a delegable group permission.

**Decision 10: the hot set is computed from order line quantities.**
`Order2Product` (`app/models/m2m.py:30-39`) records `product_id`, `order_id`, and `count`. Popularity is `SUM(count) GROUP BY product_id` over orders whose `order_status` is `PAID = 2` or `DELIVERED = 3`, per `app/libs/enums.py::OrderStatusEnum` (also used in `app/service/order.py:194-197`). Both the order and the line item must be non-deleted (`delete_time IS NULL`). The resulting id list is cached under its own key with an extended TTL, and product payloads join the normal detail cache.

A fallback is required, not optional: the seeded `zerd_pg.sql` has 11 orders, all `order_status = 1` (unpaid), so the paid-only query returns an empty set in a fresh local database. When the computed set is empty, the hot set falls back to `ProductDao.get_most_recent` so the extended-TTL tier is never empty and remains exercised by tests. No popularity column is added to the schema — the metric is derived, consistent with keeping PostgreSQL unchanged.

## Risks / Trade-offs

- **Cross-host cache poisoning of image URLs** → host is part of the key scope; verified by a test serving the same endpoint from two hosts.
- **Stale data between TTL and invalidation** (writes that bypass DAO *and* ORM admin, e.g. direct SQL) → documented TTL bound; DAO + admin hooks cover the project's two write paths.
- **Invalidation cost on every write** (`SCAN` over pattern) → group sizes are bounded and patterns are prefix-scoped; `SCAN` with `count` rather than `KEYS`. Acceptable for this project's traffic.
- **Redis latency in the hot path** → short timeouts (0.1–0.2s) and fail-open mean worst case is a DB read plus a timeout.
- **Tests currently require a live PostgreSQL** (`create_app()` → `db.create_all()`) → unit tests for the cache module use a fake in-memory `Redis`-like stub so they need neither Postgres nor Redis; integration tests use a dedicated Redis logical DB (e.g. DB 15) flushed per test, and skip with a clear reason when Redis is absent.
- **`redis` dependency vs pinned Flask 2.0.3 / SQLAlchemy 1.4.46** → `redis` has no Flask coupling; add it alone and regenerate `uv.lock` with `uv add`.
- **Warming slows startup** → bounded item count and swallowed errors; warming is skipped entirely when Redis is unreachable.
- **Seed data cannot exercise the paid-order popularity path** → hot set derives from `order_status IN (2,3)`, which `zerd_pg.sql` never contains; the most-recent fallback keeps the extended-TTL tier non-empty and testable, and the paid path is covered by a test that creates its own paid order.
- **Metrics reset on Redis data loss** (restart without persistence, or manual flush of the whole database by an operator) → accepted; metrics are operational telemetry, not business data. The application's own flush and invalidation never remove them.
- **`admin_required` is a hard super-admin gate** (no delegation) → intended for cache administration; if a group-delegated tier is ever needed, the endpoint must switch to `group_required` plus a `route_meta` permission, which is a deliberate future change rather than an oversight.

## Migration Plan

1. Ship with `REDIS_URL` unset: caching is disabled, behavior is identical to today.
2. Deploy Redis, set `REDIS_URL`; verify stats endpoint reports hits.
3. Rollback is unsetting `REDIS_URL` (cache becomes inert); no schema or data migration exists in either direction.

## Open Questions

- None outstanding. The two previously open items — the hot-data definition and the fate of `app/libs/limiter.py` — are resolved in Decisions 4 and 10.
- Deferred, non-blocking tuning: the hot-set size and its extended TTL are configuration values; their exact defaults can be adjusted after measuring, without changing any requirement.
