# Tasks

## 1. Redis dependency and configuration

- [x] 1.1 Add the `redis` client dependency with `uv add redis` and verify `uv sync` succeeds and `uv run python -c "import redis"` prints a version
- [x] 1.2 Add `REDIS_URL`, `CACHE_ENABLED`, and per-resource TTL constants to `app/config/secure.py` / `app/config/setting.py` alongside the existing env-driven settings, and verify `create_app()` exposes them in `app.config` (assert in a unit test)
- [x] 1.3 Document the new variables in `.env.example` and verify the file lists every cache setting read by the config modules
- [x] 1.4 Add a `redis` service and `REDIS_URL` environment entry to `docker-compose.yml`, and verify `docker compose config` parses and the app service receives the variable

## 2. Cache runtime in `app/core/cache.py`

- [x] 2.1 Implement the lazy client plus `get`, `set`, `delete`, `expire`, `flush` and pattern-based group deletion, and verify unit tests cover store/retrieve, TTL expiry, expiry refresh, pattern delete, and flush
- [x] 2.2 Implement fail-open behavior (catch Redis errors, return miss/no-op, log state changes once) and verify unit tests using a stub client that raises on every call still return results and never raise
- [x] 2.3 Implement `@cached` with explicit key prefix and argument-derived key, and verify unit tests prove a miss executes once and a hit does not execute
- [x] 2.4 Implement stampede protection with a short Redis lock, token-checked release in `finally`, and stale/retry fallback, and verify tests cover concurrent access producing one recomputation and lock release after an exception
- [x] 2.5 Add `apply_cache(app)` registration in `app/__init__.py::register_plugin` (no Redis ping required for startup) and add cache warming for first product pages, categories, and active banner, and verify that with Redis unreachable `create_app()` still succeeds
- [x] 2.6 Convert `app/libs/limiter.py` into a shim that imports and re-exports `cached` from `app/core/cache.py` while preserving the legacy `cached(timeout=5*60, key='cached_{}_{}')` signature, and verify `from app.libs.limiter import cached` still imports and delegates to the core implementation with no duplicated cache logic

## 3. Cached read paths

- [x] 3.1 Cache paginated product lists (`app/api/v1/product.py`, `ProductDao.get_list_by_category`) with a 5-minute TTL and verify a second identical request performs no product query while a different page/size uses a separate entry
- [x] 3.2 Cache product detail by id with a 10-minute TTL and verify repeated requests hit cache and unknown ids keep the not-found response without creating an entry
- [x] 3.3 Cache category listing/detail and hierarchy with a 30-minute TTL, including the direct-query endpoints in `app/api/v1/category.py`, and verify cached responses match uncached ones including image links
- [x] 3.4 Cache the active banner response (with items and images) with a 15-minute TTL and verify the cached payload matches the uncached payload
- [x] 3.5 Cache authenticated user data for 1 hour keyed by user id in `app/core/token_auth.py`, and verify two users receive only their own entries and expiry reloads from the database
- [x] 3.6 Include the request host in keys for responses containing image URLs and verify the same endpoint served under two hosts returns host-correct URLs
- [x] 3.7 Derive the hot-product set from `SUM(order_product.count)` grouped by `product_id` over orders with `order_status` in `PAID (2)`/`DELIVERED (3)` (`app/libs/enums.py::OrderStatusEnum`) excluding soft-deleted rows, cache it under its own key with an extended TTL, fall back to `ProductDao.get_most_recent` when the set is empty, and verify a test creating a paid order picks that product into the hot set while seeded unpaid-only data yields the fallback list
- [x] 3.8 Update Swagger docs for each cached endpoint to state that responses may be served from cache and give the lifetime, and verify `/apidocs` renders the note

## 4. Invalidation

- [x] 4.1 Implement the key convention helper and the invalidation helpers for `products:list:*`, `products:detail:*`, `categories:*`, `banners:*`, and `user:{uid}:*`, and verify unit tests assert exact patterns and per-user scoping
- [x] 4.2 Call invalidation from `ProductDao` (update, delete, reorder_image) and `ThemeDao` (append/delete product) after a successful commit, and verify integration tests show the read after write reflects the change
- [x] 4.3 Call invalidation from `UserDao` write paths (including password change and delete) and from `BannerDao`/category writes, and verify a user's cached entry is removed while other users' entries remain
- [x] 4.4 Hook `app/extensions/orm_admin/base.py::ModelView` to invalidate the mapped groups on `after_model_change`/`after_model_delete`, and verify an admin edit invalidates the group
- [x] 4.5 Add `app/api/cms/cache.py` with an administrator-only group/whole flush route guarded by `@auth.admin_required` and `@api.route_meta(..., mount=False)` like `app/api/cms/admin.py`, register it in `ALL_RP_API_LIST`, and verify a non-admin is rejected, group clearing leaves other groups intact, and flush removes every data prefix without a server-wide wipe

## 5. Observability

- [x] 5.1 Count hits and misses in the reserved `cache:metrics:*` namespace and compute the hit ratio, and verify unit tests assert counter increments and a zero ratio when no lookups occurred
- [x] 5.2 Log cache operations through the existing logger and throttle repeated degraded-mode messages, and verify log output shows one line per operation and no per-request flood while Redis is down
- [x] 5.3 Add `GET /cms/cache/stats` returning hits, misses, ratio, and Redis availability, and verify it reports `available: false` with null counters when Redis is down and rejects non-admin callers
- [x] 5.4 Verify counters survive a `products:list:*` group invalidation and a full data flush, and verify no `FLUSHDB`/`FLUSHALL` call exists in the implementation
- [x] 5.5 Document the cached endpoints' behavior and the stats/clear endpoints in `app/extensions/api_docs/`, and verify Swagger renders them

## 6. Verification

- [x] 6.1 Run `uv run pytest` with PostgreSQL and Redis available and verify all tests pass, reporting any failures honestly
- [x] 6.2 Run the suite with Redis stopped and verify cached endpoints still return correct data and the degradation tests pass
- [x] 6.3 Measure response time for a cached endpoint (warm vs cold) and verify at least a 50% reduction, recording the numbers
- [x] 6.4 Verify invalidation end-to-end: change a product via the API and via the admin interface, then confirm both reads return fresh data

## Workflow follow-up

- Archive the change after review and after the acceptance criteria in `docs/redis-caching-assignment.md` are demonstrated.
