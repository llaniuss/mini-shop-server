# Spec Delta

## Purpose

Makes the cache's effectiveness and health visible to operators through metrics, logging through the existing logging system, and an administrative statistics endpoint.

## ADDED Requirements

### Requirement: Cache hits and misses are counted
The system SHALL count cache hits and misses and SHALL make the hit/miss ratio available as a derived value.

#### Scenario: Hit increments the hit counter
- **WHEN** a cache lookup returns a stored value
- **THEN** the hit counter increases

#### Scenario: Miss increments the miss counter
- **WHEN** a cache lookup finds no stored value
- **THEN** the miss counter increases and the value is subsequently recomputed

#### Scenario: Ratio is derived from counters
- **WHEN** statistics are requested
- **THEN** the reported hit ratio equals hits divided by total lookups, and is reported as zero when no lookups occurred

### Requirement: Cache operations are logged through the existing logging system
Cache operations and outcomes SHALL be written through the application's existing logging facilities rather than a separate logging mechanism.

#### Scenario: Cache operation logged
- **WHEN** a cache operation completes
- **THEN** an entry recording the operation and its outcome is available in the existing application logs

#### Scenario: Degraded mode logged
- **WHEN** a cache operation is skipped because Redis is unavailable
- **THEN** the skip is logged at a level that does not flood request logs on every call

### Requirement: Metrics live in a reserved namespace
Cache metrics SHALL be stored under a Redis namespace separate from cached responses, and that namespace SHALL NOT be removed by data-cache invalidation or by a data-cache flush.

#### Scenario: Group invalidation leaves metrics intact
- **WHEN** a resource group such as `products:list:*` is invalidated
- **THEN** the hit and miss counters are unchanged

#### Scenario: Full data flush leaves metrics intact
- **WHEN** an administrator flushes all cached data
- **THEN** the hit and miss counters are preserved

#### Scenario: No server-wide wipe
- **WHEN** any cache flush is performed
- **THEN** the implementation removes only application data keys by prefix and never issues a server-wide database wipe

### Requirement: Administrators can view cache statistics
A CMS endpoint SHALL return cache statistics for authorized administrators, including current hit and miss counts and the derived hit ratio, plus the cache's availability state.

#### Scenario: Statistics returned for an administrator
- **WHEN** an authorized administrator requests cache statistics
- **THEN** the response includes hit count, miss count, hit ratio, and whether Redis is currently reachable

#### Scenario: Statistics when Redis is unavailable
- **WHEN** statistics are requested while Redis is unreachable
- **THEN** the endpoint responds successfully and reports the cache as unavailable with null counters rather than fabricated zeros

#### Scenario: Statistics access control
- **WHEN** a caller without administrator permission requests cache statistics
- **THEN** the request is rejected

### Requirement: Caching behavior is documented in the API documentation
Swagger API documentation for cached endpoints SHALL describe that responses may be served from cache and note the cache lifetime.

#### Scenario: Cached endpoint documented
- **WHEN** a developer views a cached endpoint's documentation
- **THEN** the documentation states that the response is cacheable and gives its cache lifetime
