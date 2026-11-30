# Spec Delta

## Purpose

Defines which storefront reads are served from cache, at what freshness and with what scope, and how cached payloads are serialized and isolated between users.

## ADDED Requirements

### Requirement: Paginated product lists are cached
Product list responses SHALL be cached per page and page size with a 5-minute TTL.

#### Scenario: Repeated page request
- **WHEN** the same product list page is requested again within the TTL
- **THEN** the response is served from cache without querying the database

#### Scenario: Distinct pages are cached separately
- **WHEN** two different page numbers or sizes are requested
- **THEN** each page has its own cache entry and no page returns another page's items

### Requirement: Product detail is cached by id
A product detail response SHALL be cached per product id with a 10-minute TTL.

#### Scenario: Repeated product detail request
- **WHEN** the same product id is requested again within the TTL
- **THEN** the cached detail is returned and no product query runs

#### Scenario: Unknown product id
- **WHEN** an id that does not exist is requested
- **THEN** the not-found behavior is unchanged and no cache entry is created for that id

### Requirement: Categories are cached with a 30-minute TTL
Category listings and category detail, including their hierarchy relationships, SHALL be cached with a 30-minute TTL.

#### Scenario: Repeated category listing
- **WHEN** the category listing is requested again within the TTL
- **THEN** the cached listing is returned without a database query

#### Scenario: Category hierarchy preserved
- **WHEN** a cached category response is served
- **THEN** it contains the same hierarchy and image links as an uncached response for the same request context

### Requirement: Active banners are cached with a 15-minute TTL
The active banner response, including its banner items and their images, SHALL be cached with a 15-minute TTL.

#### Scenario: Repeated banner request
- **WHEN** the banner response is requested again within the TTL
- **THEN** the cached response is returned without a database query

### Requirement: Authenticated user data is cached for one hour
User data resolved during authentication SHALL be cached for one hour and SHALL be scoped to that user's id.

#### Scenario: Authenticated request reuses user data
- **WHEN** the same authenticated user makes repeated requests within the TTL
- **THEN** the user lookup is served from cache after the first request

#### Scenario: Users are isolated
- **WHEN** two different users make authenticated requests
- **THEN** each receives only their own cached user data

#### Scenario: Cache expiry falls back to the database
- **WHEN** the user's cache entry has expired
- **THEN** the user is reloaded from the database and the entry is repopulated

### Requirement: Cached payloads are serialized, not stored as ORM objects
Cache values SHALL be stored in a serialized form that reproduces the same JSON response body, and SHALL NOT store live ORM instances.

#### Scenario: Cached and uncached responses match
- **WHEN** a cached endpoint is served from cache and the same endpoint is served from the database
- **THEN** the JSON bodies are equivalent, including derived image URLs for the same host

#### Scenario: Image URLs follow the request
- **WHEN** a response containing image URLs is served under a different host
- **THEN** the URLs are correct for that host rather than reusing the previous host

### Requirement: Scope-bearing cache keys prevent cross-request leakage
Every cache key SHALL include the parameters and identity that affect the response, including pagination, resource id, and user id where user-specific.

#### Scenario: Query parameters differentiate entries
- **WHEN** the same path is requested with different query parameters
- **THEN** separate cache entries are used

#### Scenario: No user data in shared entries
- **WHEN** a response depends on the requesting user
- **THEN** it is never stored under a key shared with other users

### Requirement: Hot data is derived from order data
The most frequently ordered products SHALL be identified from order records and cached with a TTL longer than the standard product-list TTL.

#### Scenario: Popularity from order volume
- **WHEN** the hot-product set is computed
- **THEN** it is derived from the quantities recorded in `order_product` for orders whose status is `PAID (2)` or `DELIVERED (3)`, as defined in `app/libs/enums.py::OrderStatusEnum`

#### Scenario: Hot product is served from long-lived entry
- **WHEN** a product in the hot set is requested repeatedly
- **THEN** it is served from its extended-TTL entry without a database query

#### Scenario: Insufficient order history
- **WHEN** no qualifying orders exist so the hot set is empty
- **THEN** the extended-TTL set falls back to the most recent products and the result is still a valid cached response
