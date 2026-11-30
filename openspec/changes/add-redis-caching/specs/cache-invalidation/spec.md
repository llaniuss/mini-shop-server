# Spec Delta

## Purpose

Keeps cached API responses accurate when data changes, through consistent key grouping, invalidation at the data-access layer, and an administrator-triggered manual clear.

## ADDED Requirements

### Requirement: Consistent key naming enables group invalidation
Cache keys SHALL follow a hierarchical convention with a resource segment, a variant segment, and an identifying segment, so that a resource group can be invalidated by a single pattern.

#### Scenario: List group invalidation
- **WHEN** invalidation is requested for the product list group
- **THEN** all entries matching `products:list:*` are removed and product detail entries remain

#### Scenario: Detail group invalidation
- **WHEN** invalidation is requested for a product detail group
- **THEN** all entries matching `products:detail:*` are removed and product list entries remain

### Requirement: Data changes invalidate affected entries
Creating, updating, or deleting a record through the data-access layer SHALL invalidate the cache entries whose responses that record affects.

#### Scenario: Product updated
- **WHEN** a product is updated
- **THEN** its detail entry and the product list entries are invalidated before the next read

#### Scenario: Product deleted
- **WHEN** a product is deleted
- **THEN** its detail entry and the product list entries are invalidated

#### Scenario: Banner changed
- **WHEN** a banner or its items change
- **THEN** the banner entries are invalidated

#### Scenario: User changed
- **WHEN** a user's own data is updated or deleted
- **THEN** that user's user entry is invalidated

### Requirement: Invalidation happens before the next read sees stale data
Invalidation SHALL complete before a write operation is reported successful to the client.

#### Scenario: Read immediately after write
- **WHEN** a write completes and the same resource is requested immediately
- **THEN** the response reflects the write and not the previous cached value

#### Scenario: Stale entry after failed invalidation
- **WHEN** invalidation cannot reach Redis during a write
- **THEN** the write still succeeds, the failure is logged, and subsequent cached reads are bounded by the entry's TTL

### Requirement: Cache entries for changes made outside the DAO are still invalidated
Writes performed through the administrative ORM interface SHALL invalidate the same cache groups as the equivalent DAO operation.

#### Scenario: Admin edits a product
- **WHEN** a product is changed through the administrative interface
- **THEN** the product detail and product list cache groups are invalidated

### Requirement: Administrators can clear cache groups manually
A CMS endpoint SHALL let an authorized administrator clear a specific cache group or all cached data, and SHALL report which group was cleared. Clearing SHALL NOT remove cache metrics.

#### Scenario: Clear a single group
- **WHEN** an administrator clears the banner group
- **THEN** banner entries are removed and other cache groups are unaffected

#### Scenario: Clear all cached data
- **WHEN** an administrator clears all cached data
- **THEN** all response cache entries are removed and the metrics counters remain

#### Scenario: Unauthorized clear attempt
- **WHEN** a caller without administrator permission invokes the clear endpoint
- **THEN** the request is rejected and no cache entry is removed

#### Scenario: Clear while Redis is unavailable
- **WHEN** an administrator attempts to clear cache while Redis is unreachable
- **THEN** the request reports that the cache is unavailable instead of failing the application
