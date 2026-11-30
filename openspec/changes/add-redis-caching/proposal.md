# Proposal

## Why

Read-heavy storefront endpoints (`/v1/product/*`, `/v1/category/*`, `/v1/banner/*`, `/v1/theme/*`) and the per-request `User` lookup in `app/core/token_auth.py` hit PostgreSQL on every call, and the project has no working cache layer — the only caching code is an unused in-memory `SimpleCache` decorator in `app/libs/limiter.py`. The assignment requires a Redis-backed caching layer that cuts response time for cached endpoints by at least 50% while the database load drops and behavior stays correct when Redis is down.

Source of requirements: `docs/redis-caching-assignment.md`.

**Deliberate divergence:** the assignment names MySQL; this project uses PostgreSQL (`app/config/secure.py`, `.env.example`, `docker-compose.yml` → `postgresql+pg8000://`). We keep PostgreSQL and only add Redis as a cache. No ORM or database changes.

## What Changes

- Add Redis configuration (`REDIS_URL`, per-resource TTLs, enable flag) to `app/config/secure.py` and `app/config/setting.py`, plus `.env.example` and a `redis` service in `docker-compose.yml`.
- Create `app/core/cache.py` with a cache client exposing `get`, `set`, `delete`, `expire`, `flush`, and pattern-based group deletion, plus the `@cached` decorator required by the assignment.
- Make Redis optional: if the server is unreachable, every cache operation degrades to a no-op so requests continue against PostgreSQL. Startup and readiness must not depend on Redis.
- Cache these reads with assignment TTLs: paginated product lists (5 min), product detail by id (10 min), categories/hierarchy (30 min), active banners (15 min), authenticated user data (1 hour).
- Serialize cached values as JSON (never ORM instances), since responses embed request-derived image URLs and model dicts are produced through `keys()`/`hide()`/`append()`.
- Namespace keys by resource and scope, e.g. `products:list:*`, `products:detail:*`, and `user:{uid}:*`, so caches stay per-user and groups can be invalidated together.
- Invalidate from the DAO layer: `ProductDao`, `ThemeDao`, `UserDao`, `BannerDao`, and CMS-side writes that mutate products/categories/banners; add a CMS endpoint for an administrator to flush cache groups manually.
- Add stampede protection (single-flight/lock so one request recomputes while others wait or serve stale), hot-data caching with a longer TTL derived from order line quantities (`order_product.count` for orders with status `PAID (2)`/`DELIVERED (3)`, falling back to the most recent products when none qualify), and cache warming for frequently requested data at app startup.
- Add hit/miss counters, an aggregated hit ratio, cache operation logging through the existing logger (`app/core/logger.py`), and a CMS endpoint returning cache statistics. Metrics live in a reserved namespace that data invalidation and data flush never remove; no server-wide Redis wipe is ever issued.
- Keep `app/libs/limiter.py` as a backward-compatible shim that re-exports `cached` from `app/core/cache.py`, preserving its legacy signature so no duplicate implementation exists.
- Guard the CMS cache-management endpoints with `admin_required` and `route_meta(mount=False)`, matching the existing super-admin endpoints.
- Cover it with tests: unit tests for `app/core/cache.py` and `@cached`, integration tests for invalidation, Redis-unavailable degradation, and concurrent access.
- Document the caching behavior in Swagger API docs.

Out of scope: migrating to MySQL, replacing PostgreSQL/SQLAlchemy, caching write endpoints, caching CMS list endpoints that are not explicitly named above, and changing existing public response shapes.

## Capabilities

### New Capabilities

- `cache-runtime`: Redis connection configuration, the cache client operations (`get`/`set`/`delete`/`expire`/`flush`), the `@cached` decorator, optional-Redis graceful degradation, stampede protection, and startup cache warming.
- `cacheable-reads`: which reads are cached with which TTL and key scope, JSON serialization rules for cached payloads, per-user isolation, and hot-data caching with an extended TTL.
- `cache-invalidation`: key naming/grouping conventions, DAO-layer invalidation on create/update/delete, and the administrator-triggered manual cache clear.
- `cache-observability`: cache hit/miss metrics and hit ratio, cache operation logging, and the CMS statistics endpoint.

### Modified Capabilities

None. No existing specs exist under `openspec/specs/`; API behavior for these endpoints is unchanged apart from being served from cache.

## Impact

- **New files:** `app/core/cache.py`, cache-related tests under `tests/unit/` and `tests/integration/`, possibly `app/api/cms/cache.py` for the statistics/clear endpoints.
- **Changed files:** `app/config/secure.py`, `app/config/setting.py`, `.env.example`, `docker-compose.yml`, `pyproject.toml`/`uv.lock` (add `redis`), `app/__init__.py` (register cache extension/warming), `app/core/token_auth.py` (user cache), `app/api/v1/product.py`, `app/api/v1/category.py`, `app/api/v1/banner.py`, `app/api/v1/theme.py`, DAO modules listed above, `app/config/setting.py` `ALL_RP_API_LIST` (register the new CMS redprint), and Swagger docs under `app/extensions/api_docs/`.
- **Dependencies:** `redis` Python client; a Redis container in Docker Compose. No version changes to existing Flask/SQLAlchemy pins.
- **Operational:** Redis becomes an optional runtime dependency; deployments without it must still start and serve traffic.
