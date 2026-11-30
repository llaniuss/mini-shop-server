# Spec Delta

## Purpose

Provides the Redis cache runtime for the application: connection configuration, core cache operations, an automatic caching decorator, and safe behavior when Redis is unavailable or contended.

## ADDED Requirements

### Requirement: Redis connection is configured from the environment
The application SHALL read its Redis connection settings from environment-backed configuration, consistent with how database and secret settings are already supplied.

#### Scenario: Redis URL provided
- **WHEN** the environment defines a Redis URL
- **THEN** the application connects to that Redis instance with the configured settings

#### Scenario: Redis URL absent
- **WHEN** no Redis URL is configured
- **THEN** the application starts normally and treats caching as disabled

### Requirement: Cache module exposes core operations
The cache module SHALL provide `get`, `set`, `delete`, `expire`, and `flush` operations, plus pattern-based group deletion, and SHALL return serialized values in a form the API can respond with.

#### Scenario: Retrieve a previously stored value
- **WHEN** a value is stored under a key and then retrieved
- **THEN** the same value is returned

#### Scenario: Group deletion by pattern
- **WHEN** a deletion is requested for a key pattern such as `products:list:*`
- **THEN** every key matching the pattern is removed and no unrelated key is removed

#### Scenario: Flush clears cached data only
- **WHEN** a flush operation is invoked
- **THEN** every cached response entry is removed by prefix-scoped deletion

#### Scenario: Flush preserves reserved namespaces
- **GIVEN** counters exist under the metrics namespace
- **WHEN** a flush operation is invoked
- **THEN** the counters remain readable and no server-wide database wipe is issued

### Requirement: Cache entries expire by TTL
Every cache entry SHALL be written with a TTL, and the TTL SHALL be refreshable without rewriting the value.

#### Scenario: TTL applied on write
- **WHEN** a value is stored with a TTL
- **THEN** the entry is gone after that TTL elapses

#### Scenario: Expiry updated
- **WHEN** expiry is updated for an existing key
- **THEN** the key is removed no later than the new expiry time

### Requirement: `@cached` decorator caches function results
The application SHALL provide a `@cached` decorator that stores a function's result under a derived key and serves subsequent calls from the cache until the entry expires.

#### Scenario: First call is a miss
- **GIVEN** no entry exists for the computed key
- **WHEN** the decorated function is called
- **THEN** the function executes once and its result is stored with the configured TTL

#### Scenario: Subsequent call is a hit
- **GIVEN** an entry exists for the computed key and has not expired
- **WHEN** the decorated function is called again
- **THEN** the cached result is returned and the function does not execute

### Requirement: Redis is optional at runtime
All cache operations SHALL fail open: if Redis is unreachable, slow, or errors, the application SHALL continue serving requests from the database, and the failure SHALL be logged rather than propagated to the client.

#### Scenario: Redis unavailable during startup
- **WHEN** the application starts while Redis is unreachable
- **THEN** startup succeeds and cached endpoints still return correct data from the database

#### Scenario: Redis fails mid-request
- **WHEN** a cache read or write raises a connection error while handling a request
- **THEN** the request completes successfully using the database result

#### Scenario: Connection recovers
- **WHEN** Redis becomes reachable again
- **THEN** caching resumes without restarting the application

### Requirement: Cache stampede is mitigated
When a cached value expires, the system SHALL limit duplicate recomputation so that concurrent requests for the same key do not all hit the database.

#### Scenario: Concurrent requests on expired key
- **GIVEN** an entry has just expired
- **WHEN** several requests for the same key arrive concurrently
- **THEN** at most one request recomputes the value and the others reuse it or receive the previously cached value

#### Scenario: Lock holder fails
- **WHEN** the request holding the recomputation lock errors out
- **THEN** the lock is released and later requests can recompute the value

### Requirement: Cache warming runs at startup
The application SHALL preload frequently requested data into the cache at startup when Redis is available.

#### Scenario: Warming with Redis available
- **WHEN** the application starts and Redis is reachable
- **THEN** the designated hot entries are populated before the first client request

#### Scenario: Warming with Redis unavailable
- **WHEN** the application starts and Redis is unreachable
- **THEN** warming is skipped, the failure is logged, and startup still succeeds
