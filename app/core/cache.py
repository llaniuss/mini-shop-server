# _*_ coding: utf-8 _*_
"""
  Created by AI assistant for redis-caching change.
  Redis cache infrastructure.

  Stage 1 — client lifecycle:
  - Lazily create a redis-py client from app config on first use.
  - Track last-known availability without probing Redis at startup/import.
  - Never require Redis to be installed or reachable for the app to start.

  Stage 2 — primitives and the @cached decorator:
  - get / set / delete / expire / flush / pattern delete over JSON values.
  - Explicit cache-miss vs cached-None distinction.
  - Deterministic, namespace-isolated, escaped key generation.
  - Fail-open: every operation degrades to a safe value if Redis errors.

  Stage 5A — cache stampede protection:
  - A short-lived distributed lock (``SET NX EX``) lets one request rebuild an
    expired entry while others wait briefly for it to appear.
  - The lock carries a unique owner token and is released in ``finally`` only
    when that token still matches (checked by an atomic Lua script).
  - Fail-open applies here too: if the lock cannot be taken because Redis is
    down, the caller proceeds to compute instead of raising.

  Client, config signature and availability are stored per Flask application in
  ``app.extensions['redis_cache']`` so that several app instances with different
  configurations can coexist in one process without sharing state.
"""
from __future__ import annotations

import json
import time
import uuid
from functools import wraps
from urllib.parse import quote

__author__ = 'OpenSpec add-redis-caching'

# 与 app/__init__.py::apply_cache 使用的 app.extensions['cache'](注册缓存模块本身)区分开：
# 该键只存放按应用隔离的运行时状态。
EXTENSION_KEY = 'redis_cache'

# JSON 中用作「已缓存的 None」的标记。Redis 无法区分「存了 None」与「不存在」，
# 因此写入时包一层标记，读取时还原。
_NULL_MARKER = {'__cached_null__': True}

_DEFAULT_PREFIX = 'mini-shop:'


# ── 应用与状态 ────────────────────────────────────────────────────────

def _resolve_app(app=None):
    """返回显式的 app，或当前应用上下文中的 app；都没有时返回 None。"""
    if app is not None:
        return app
    try:
        from flask import current_app
        return current_app._get_current_object()
    except Exception:
        return None


def _log(app, level, message):
    """通过应用自己的 logger 记录；logger 缺失或出错都不影响缓存操作。

    只记录操作与结果，绝不打印缓存值本身（可能含用户数据）。
    """
    app = _resolve_app(app)
    logger = getattr(app, 'logger', None) if app is not None else None
    if logger is None:
        return
    try:
        getattr(logger, level)(message)
    except Exception:
        pass


def _get_state(app, create=False):
    """返回该应用的缓存运行时状态字典。

    :param create: 为 True 时不存在则创建；否则返回 None。
    """
    if app is None:
        return None
    state = app.extensions.get(EXTENSION_KEY)
    if state is None and create:
        state = {
            'client': None,
            'config_signature': None,
            'available': None,  # None = 未知/未检查, True/False = 最近已知状态
        }
        app.extensions[EXTENSION_KEY] = state
    return state


def _config_signature(app):
    return (
        app.config.get('REDIS_URL'),
        app.config.get('CACHE_SOCKET_CONNECT_TIMEOUT', 0.2),
        app.config.get('CACHE_SOCKET_TIMEOUT', 0.2),
        app.config.get('CACHE_KEY_PREFIX', _DEFAULT_PREFIX),
        bool(app.config.get('CACHE_ENABLED', False)),
    )


def get_client(app=None):
    """Return the lazy Redis client, or None when caching is disabled/unavailable.

    Never connects at import time or during create_app(). The redis package is
    imported lazily so environments without it can still boot when caching is
    disabled. State is kept per application in ``app.extensions['redis_cache']``.
    """
    app = _resolve_app(app)
    if app is None:
        return None

    state = _get_state(app, create=True)

    if not app.config.get('CACHE_ENABLED') or not app.config.get('REDIS_URL'):
        state['available'] = False
        state['client'] = None
        state['config_signature'] = _config_signature(app)
        return None

    sig = _config_signature(app)
    if state['client'] is not None and state['config_signature'] == sig:
        return state['client']

    try:
        import redis  # lazy import: redis is optional at startup
    except Exception:
        state['client'] = None
        state['config_signature'] = sig
        state['available'] = False
        return None

    try:
        state['client'] = redis.Redis.from_url(
            app.config['REDIS_URL'],
            socket_connect_timeout=app.config.get('CACHE_SOCKET_CONNECT_TIMEOUT', 0.2),
            socket_timeout=app.config.get('CACHE_SOCKET_TIMEOUT', 0.2),
            retry_on_timeout=False,
            decode_responses=True,
        )
        state['config_signature'] = sig
        state['available'] = None  # unknown until a real operation happens
        return state['client']
    except Exception:
        state['client'] = None
        state['config_signature'] = sig
        state['available'] = False
        return None


def is_available(app=None):
    """该应用的 Redis 是否可用（未知状态按不可用处理）。"""
    state = _get_state(_resolve_app(app))
    return bool(state.get('available')) if state else False


def set_available(value, app=None):
    """记录该应用的可用状态（在真实操作成功/失败后回填）。"""
    state = _get_state(_resolve_app(app), create=True)
    if state is not None:
        state['available'] = bool(value) if value is not None else None


def reset_client(app=None):
    """清除指定应用的缓存运行时状态，不触碰 Redis。

    :param app: 要重置的应用；省略时使用当前应用上下文。
    """
    app = _resolve_app(app)
    if app is None:
        return None
    app.extensions.pop(EXTENSION_KEY, None)
    return None


# ── Key 生成 ──────────────────────────────────────────────────────────

def _escape(value) -> str:
    """转义单个 key 片段，避免片段内的分隔符伪造命名空间。"""
    if not isinstance(value, str):
        if isinstance(value, (int, float, bool)) or value is None:
            value = str(value)
        else:
            # 容器等复杂值转成稳定的 JSON 文本
            value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    # safe='' 使 ':' '&' '=' '*' 全部被转义
    return quote(str(value), safe='')


def cache_prefix(app=None) -> str:
    app = _resolve_app(app)
    if app is None:
        return _DEFAULT_PREFIX
    return app.config.get('CACHE_KEY_PREFIX') or _DEFAULT_PREFIX


def make_key(*parts, app=None, **kwargs) -> str:
    """构造带前缀的缓存 key。

    位置参数按顺序拼接，关键字参数按键名排序后拼接，保证同一组输入得到同一个 key。

    >>> make_key('products', 'list', page=1, size=10)
    'mini-shop:products:list:page=1&size=10'
    """
    prefix = cache_prefix(app)
    segments = []
    for part in parts:
        if part is None or part == '':
            continue
        segments.append(_escape(part))
    if kwargs:
        pairs = ['{0}={1}'.format(_escape(k), _escape(v))
                 for k, v in sorted(kwargs.items(), key=lambda kv: str(kv[0]))]
        segments.append('&'.join(pairs))
    return prefix + ':'.join(segments)


def _args_suffix(args, kwargs) -> str:
    """把函数实参转成 key 后缀；跳过实例方法/类方法的首个参数。"""
    call_args = args
    if args and _looks_like_instance(args[0]):
        call_args = args[1:]

    pieces = ['{0}={1}'.format(i, _escape(v)) for i, v in enumerate(call_args)]
    pieces += ['{0}={1}'.format(_escape(k), _escape(v)) for k, v in sorted(kwargs.items())]
    return '&'.join(pieces)


def _looks_like_instance(obj) -> bool:
    """粗略判断首个位置参数是否为实例（而非普通标量）。"""
    return hasattr(obj, '__dict__') and not isinstance(obj, (str, bytes, int, float, bool, dict, list, tuple, set))


# ── 序列化 ────────────────────────────────────────────────────────────

def _dumps(value) -> str:
    """把 JSON 可序列化的值编码成文本；已缓存的 None 使用标记包装。"""
    if value is None:
        return json.dumps(_NULL_MARKER, ensure_ascii=False, separators=(',', ':'))
    # TypeErrror 直接抛给调用者（不写入脏数据），由上层决定是否忽略
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _loads(text):
    """解码缓存文本，返回 (found, value)。"""
    if text is None:
        return False, None
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return False, None
    if isinstance(parsed, dict) and parsed.get('__cached_null__') is True:
        return True, None
    return True, parsed


# ── 底层操作（fail-open） ─────────────────────────────────────────────

def _mark_ok(app):
    state = _get_state(_resolve_app(app), create=True)
    was_down = bool(state and state.get('available') is False)
    set_available(True, app)
    # 只在「由不可用恢复为可用」时记一条，避免每个请求刷屏
    if was_down:
        _log(app, 'info', 'redis cache connection recovered')


def _mark_failed(app):
    state = _get_state(_resolve_app(app), create=True)
    # 未知状态也视为一次「可用 -> 不可用」的状态变化，首次失败要记一条
    was_ok = bool(state and state.get('available') is not False)
    set_available(False, app)
    if was_ok:
        _log(app, 'warning', 'redis cache unavailable: degrading to database reads')


# ── 缓存指标(命中/未命中) ────────────────────────────────────────────
#
# 指标放在保留命名空间 METRICS_PREFIX 下，同时带上本应用的 CACHE_KEY_PREFIX，
# 因此：
#   mini-shop:cache:metrics:hits / mini-shop:cache:metrics:misses
# 这既保证「数据 key 前缀 / DATA_PREFIXES 都不会匹配到它」（flush_data_cache 与
# 分组失效只删 products:/categories:/banners:/user:），也保证多应用隔离。
# 任何清缓存操作都不会删指标，也绝不使用 FLUSHDB / FLUSHALL。

METRICS_PREFIX = 'cache:metrics:'
METRIC_HITS = 'hits'
METRIC_MISSES = 'misses'


def metrics_key(name, app=None) -> str:
    """返回某个指标计数器的完整 key（含应用前缀，保证多应用隔离）。"""
    return cache_prefix(app) + METRICS_PREFIX + name


def record_lookup(hit, app=None):
    """记录一次「应用级」缓存查询：命中 +1 或未命中 +1；best-effort，绝不抛出。

    只在真正的业务查询点调用（见 record_cache_lookup），不要放进 _get_raw：
    击穿保护会为同一个逻辑查询重复读取缓存，放底层会重复计数。
    """
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        # 缓存关闭 / Redis 不可用：不是普通的未命中，不计数
        return
    if app is None:
        # 没有应用上下文就没有命名空间可言；静默跳过（纯库环境仍可用）
        return
    state = _get_state(app, create=True)
    if state is None:
        return
    key = metrics_key(METRIC_HITS if hit else METRIC_MISSES, app)
    try:
        client.incr(key)
    except Exception:
        # 指标写失败不能影响缓存读写；只在状态变化时记一条
        if not state.get('metrics_degraded'):
            state['metrics_degraded'] = True
            _log(app, 'warning', 'cache metrics unavailable: counting disabled')
        return
    _mark_ok(app)  # incr 成功说明 Redis 可用
    if state.pop('metrics_degraded', None):
        _log(app, 'info', 'cache metrics recovered')


def record_cache_lookup(hit, app=None):
    """记录一次逻辑查询，并在可用时写一条 hit/miss 日志。

    这是应用层的唯一计数入口：cached_json / @cached 每次调用恰好走一次。
    """
    record_lookup(hit, app)
    if hit:
        _log(app, 'debug', 'cache hit')
    else:
        _log(app, 'debug', 'cache miss')


def read_metrics(app=None):
    """读取 hits / misses / total / hit_rate；不可用时返回 None（不伪造 0）。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        return None
    try:
        values = client.mget(metrics_key(METRIC_HITS, app),
                             metrics_key(METRIC_MISSES, app))
    except Exception:
        _mark_failed(app)
        return None
    _mark_ok(app)
    hits, misses = [int(v or 0) for v in (values or [0, 0])][:2]
    total = hits + misses
    return {
        'hits': hits,
        'misses': misses,
        'total': total,
        'hit_rate': (hits / total) if total else 0.0,
    }


def reset_metrics(app=None) -> int:
    """显式重置指标；**不**属于普通的清缓存流程，仅由 CMS 主动调用。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        return 0
    try:
        return int(client.delete(metrics_key(METRIC_HITS, app),
                                 metrics_key(METRIC_MISSES, app)) or 0)
    except Exception:
        _mark_failed(app)
        return 0


def _get_raw(key, app=None):
    """返回 (found, value)；任何 Redis 异常都表现为「未命中」。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        return False, None
    try:
        raw = client.get(key)
    except Exception:
        _mark_failed(app)
        return False, None
    _mark_ok(app)
    return _loads(raw)


def cache_lookup(key, app=None):
    """公开的 (found, value) 查询：可区分「未命中」与「已缓存的 None」。"""
    return _get_raw(key, app)


def cache_get(key, app=None):
    """读取缓存并反序列化；未命中/不可用/出错时返回 None。"""
    _found, value = _get_raw(key, app)
    return value


def cache_has(key, app=None) -> bool:
    """是否存在该 key（包括已缓存的 None）。"""
    found, _value = _get_raw(key, app)
    return found


def cache_set(key, value, ttl=None, app=None) -> bool:
    """写入 JSON 值并可选设置 TTL（秒）；失败返回 False，绝不抛出。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        return False
    try:
        payload = _dumps(value)
    except (TypeError, ValueError):
        # 不可序列化的值：不写入，交由调用方处理
        return False
    try:
        if ttl is not None:
            client.setex(key, int(ttl), payload)
        else:
            client.set(key, payload)
    except Exception:
        _mark_failed(app)
        return False
    _mark_ok(app)
    return True


def cache_delete(*keys, app=None) -> int:
    """删除一个或多个 key，返回实际删除数量；失败返回 0。"""
    app = _resolve_app(app)
    client = get_client(app)
    flat = [k for k in keys if k]
    if client is None or not flat:
        return 0
    try:
        deleted = client.delete(*flat)
    except Exception:
        _mark_failed(app)
        return 0
    _mark_ok(app)
    return int(deleted or 0)


def cache_expire(key, ttl, app=None) -> bool:
    """仅刷新 TTL，不重写值；key 不存在或失败时返回 False。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        return False
    try:
        return bool(client.expire(key, int(ttl)))
    except Exception:
        _mark_failed(app)
        return False


def _full_pattern(pattern, app=None) -> str:
    prefix = cache_prefix(app)
    if pattern.startswith(prefix):
        return pattern
    return prefix + pattern


def cache_delete_pattern(pattern, app=None) -> int:
    """按通配符删除 key（自动补全前缀），返回删除数量。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None:
        return 0
    full = _full_pattern(pattern, app)
    deleted = 0
    try:
        for key in client.scan_iter(match=full, count=500):
            deleted += int(client.delete(key) or 0)
    except Exception:
        _mark_failed(app)
        return 0
    _mark_ok(app)
    return deleted


def cache_flush(app=None) -> int:
    """清除本应用前缀下的所有缓存。

    通过 SCAN + DEL 按前缀删除；**绝不**使用 FLUSHDB / FLUSHALL，
    以免清掉同一 Redis 库中其他应用的 key 或指标命名空间。
    """
    return cache_delete_pattern('*', app=app)


# ── 缓存击穿(stampede)保护 ───────────────────────────────────────────
#
# 缓存过期瞬间可能有多个请求同时未命中，若都去查库就会压垮数据库。
# 这里用一把短命的 Redis 分布式锁：只有抢到锁的请求负责重建，其余请求
# 在有限时间内轮询等待结果出现；等不到就自己算一份，但**不写缓存**，
# 避免覆盖锁持有者即将写入（或刚刚写入）的条目。

# 释放锁必须是「比对 token 后删除」，否则会误删别人的锁。用 Lua 保证原子性：
# GET 与 DEL 之间不会被其他客户端的写入打断。
_RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

# 锁的三个状态；用字符串而非布尔值，才能区分「别人持有」与「Redis 不可用」。
LOCK_ACQUIRED = 'acquired'
LOCK_BUSY = 'busy'
LOCK_UNAVAILABLE = 'unavailable'


def lock_key(key: str) -> str:
    """返回某个缓存条目对应的锁 key。

    后缀 `:lock` 落在同一个数据前缀下，因此分组失效时锁会一起清掉；
    锁是短命的，即使残留也会因 TTL 自动释放。
    """
    return key + ':lock'


def _lock_config(app):
    """读取锁相关配置；app 缺失或配置缺省时给保守的默认值。"""
    config = getattr(app, 'config', None) or {}
    return (
        int(config.get('CACHE_LOCK_TTL', 5)),
        float(config.get('CACHE_LOCK_WAIT', 1.0)),
        float(config.get('CACHE_LOCK_POLL', 0.05)),
    )


def new_lock_token() -> str:
    """生成锁持有者的唯一令牌，保证不同请求/进程不会互相误删锁。"""
    return uuid.uuid4().hex


def try_acquire_lock(key, token=None, ttl=None, app=None):
    """尝试获取锁，返回 (状态, token)。

    状态取值见 LOCK_* 常量：
    - LOCK_ACQUIRED: 本请求拿到锁，调用方必须在 finally 中释放；
    - LOCK_BUSY: 锁被其他请求持有；
    - LOCK_UNAVAILABLE: 客户端不可用或 Redis 报错（fail-open，不抛异常）。

    ``SET key token NX EX ttl`` 是原子操作，且 EX 保证持有者崩溃后锁会自动过期。
    """
    app = _resolve_app(app)
    token = token or new_lock_token()
    client = get_client(app)
    if client is None:
        return LOCK_UNAVAILABLE, token

    _ttl, _wait, _poll = _lock_config(app)
    ttl = int(ttl if ttl is not None else _ttl)
    try:
        acquired = client.set(lock_key(key), token, nx=True, ex=ttl)
    except Exception:
        _mark_failed(app)
        return LOCK_UNAVAILABLE, token
    _mark_ok(app)
    return (LOCK_ACQUIRED if acquired else LOCK_BUSY), token


def release_lock(key, token, app=None) -> bool:
    """仅当 token 仍是锁的持有者时才删除；任何异常都吞掉并返回 False。"""
    app = _resolve_app(app)
    client = get_client(app)
    if client is None or not token:
        return False
    try:
        released = client.eval(_RELEASE_LOCK_SCRIPT, 1, lock_key(key), token)
    except Exception:
        _mark_failed(app)
        return False
    _mark_ok(app)
    return bool(released)


def _wait_for_value(key, wait, poll, app=None):
    """在 wait 秒内轮询缓存，直到出现值；返回 (found, value)。

    等待期间 Redis 出错会直接返回未命中，由调用方回退到本地计算。
    """
    deadline = time.monotonic() + max(float(wait), 0.0)
    poll = max(float(poll), 0.0)
    while True:
        found, value = _get_raw(key, app)
        if found:
            return True, value
        # 等待途中 Redis 变得不可用就没必要继续等：立刻回退到本地计算
        if not is_available(app):
            return False, None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, None
        # 等待时间比轮询间隔短时，只睡剩余的那一小段，避免多等
        time.sleep(min(poll, remaining) if poll else remaining)


def load_with_stampede_guard(key, ttl, compute, app=None):
    """读取缓存；未命中时只让一个请求重建，其余等待或降级自算。

    这是「一次逻辑查询」的计数点：无论下面重查几次缓存、锁轮询多久，
    一次调用最多只记一次 hit 或 miss。Redis 不可用导致的降级不计 miss。

    :param key: 完整缓存 key
    :param ttl: 写入缓存时的过期秒数
    :param compute: 无参可调用对象，返回「可直接写入缓存的 JSON 兼容值」
    :param app: 可选的 Flask app
    """
    app = _resolve_app(app)

    found, value = _get_raw(key, app)
    if found:
        record_cache_lookup(True, app)
        return value

    # 缓存未命中；若此刻 Redis 本身就不可用，则属于降级读取，不计 miss
    if is_available(app):
        record_cache_lookup(False, app)

    status, token = try_acquire_lock(key, app=app)

    if status == LOCK_ACQUIRED:
        try:
            # 抢锁期间可能已有其他请求写完，再查一次避免重复计算
            found, value = _get_raw(key, app)
            if found:
                return value
            result = compute()
            cache_set(key, result, ttl=ttl, app=app)
            return result
        finally:
            # 无论成功、抛异常还是序列化失败都要放锁
            release_lock(key, token, app=app)

    if status == LOCK_BUSY:
        _ttl, wait, poll = _lock_config(app)
        found, value = _wait_for_value(key, wait, poll, app=app)
        if found:
            return value
        # 等待超时：自己算一份返回，但**不写缓存**，
        # 以免覆盖锁持有者正在生成或刚生成的结果。
        return compute()

    # Redis 不可用：退化为直读数据源，行为与未接入缓存时一致
    result = compute()
    cache_set(key, result, ttl=ttl, app=app)
    return result


# ── 缓存失效 ──────────────────────────────────────────────────────────

# 数据类缓存的四种前缀（不含 CACHE_KEY_PREFIX 与尾部通配符）。
# 指标命名空间 cache:metrics:* 故意不在此列，因此手动清缓存不会误删指标。
DATA_PREFIXES = {
    'products': 'products:',
    'categories': 'categories:',
    'banners': 'banners:',
    'users': 'user:',
}

# 各资源失效到的分组（一次数据变更往往牵连多组）
RESOURCE_GROUPS = {
    'product': ('products',),
    'category': ('categories', 'products'),
    'banner': ('banners',),
    'user': ('users',),
}


def invalidate_group(group: str, app=None) -> int:
    """按分组名删除缓存，返回删除数量。

    :param group: DATA_PREFIXES 中的分组名，如 'products'
    """
    prefix = DATA_PREFIXES.get(group)
    if prefix is None:
        raise ValueError('unknown cache group: {0}'.format(group))
    return cache_delete_pattern(prefix + '*', app=app)


def invalidate_products(app=None) -> int:
    """商品变更：详情、列表、按类别全量、热门榜单都受影响。"""
    return invalidate_group('products', app=app)


def invalidate_categories(app=None) -> int:
    """分类变更：分类本身 + 商品列表(按 category_id 分组)。"""
    removed = invalidate_group('categories', app=app)
    removed += invalidate_group('products', app=app)
    return removed


def invalidate_banners(app=None) -> int:
    return invalidate_group('banners', app=app)


def invalidate_user(uid, app=None) -> int:
    """只失效指定用户的缓存负载，绝不影响其他用户。"""
    if uid is None:
        return 0
    return cache_delete_pattern('user:{0}:*'.format(uid), app=app)


def invalidate_models(*model_names, app=None) -> int:
    """按模型名批量失效；供 flask-admin 钩子与 CMS 接口复用。

    未知模型名直接忽略，保证钩子幂等且不会因新模型报错。
    """
    removed = 0
    seen = set()
    for name in model_names:
        for group in RESOURCE_GROUPS.get(name.lower(), ()):
            if group in seen:
                continue
            seen.add(group)
            removed += invalidate_group(group, app=app)
    return removed


def flush_data_cache(app=None) -> int:
    """清除全部数据缓存，但保留指标命名空间。

    显式遍历 DATA_PREFIXES，而不是依赖 CACHE_KEY_PREFIX 的前缀匹配，
    这样即使将来指标命名空间改动，也不会被误清。
    """
    removed = 0
    for group in DATA_PREFIXES:
        removed += invalidate_group(group, app=app)
    return removed


# ── 请求上下文与负载序列化 ────────────────────────────────────────────

def request_host() -> str:
    """当前请求的 host_url（已去掉末尾 '/'），用于包含图片 URL 的缓存键。

    图片 URL 由 request.host_url 拼接（见 app/libs/url.py 与 EntityModel.get_url），
    因此响应内容随 host 变化，key 必须带上它，否则会跨 host 串数据。
    """
    try:
        from flask import request
        host_url = request.host_url
    except Exception:
        return ''
    # 与 EntityModel.get_url / local_asset_url 的处理保持一致
    host_url = host_url.split(',')[-1] if ',' in host_url else host_url
    return host_url[:-1] if host_url.endswith('/') else host_url


def serialize_payload(obj):
    """把对象序列化成 JSON 兼容结构，与响应体使用同一编码器。

    ORM 实例不能直接进缓存（会脱离 session、字段可变），因此在这里用
    Flask 的 json_encoder（app/core/json_encoder.py）转成 dict/list，
    保证缓存内容与正常响应的 JSON 一致。
    """
    if obj is None:
        return None
    from flask.json import dumps
    # dumps 会使用 current_app.json_encoder，与 Success → jsonify 的行为一致
    return json.loads(dumps(obj))


def cached_json(key, ttl, producer, app=None):
    """读取/写入 JSON 负载；未命中或 Redis 不可用时调用 producer。

    未命中时由 load_with_stampede_guard 保证只有一个请求重建同一条目。
    缓存不可写（如 producer 抛 404）时仍然正常返回，且不留下条目。

    :param key: 已构造好的完整 key（调用方负责带上 host / 分页 / 用户等维度）
    :param ttl: 过期秒数
    :param producer: 无参可调用对象，返回待缓存对象（ORM 或普通结构均可）
    """
    return load_with_stampede_guard(
        key, ttl,
        lambda: serialize_payload(producer()),
        app=app,
    )


# ── @cached 装饰器 ────────────────────────────────────────────────────

def cached(ttl=300, key=None, key_builder=None, include_args=True):
    """缓存函数返回值。

    :param ttl: 过期时间（秒）
    :param key: key 前缀；默认使用函数名
    :param key_builder: 自定义后缀生成函数，接收 (*args, **kwargs) 返回 str
    :param include_args: 是否自动把实参纳入 key（默认 True）
    """
    def decorator(func):
        prefix = key or func.__name__

        @wraps(func)
        def wrapper(*args, **kwargs):
            if key_builder is not None:
                suffix = key_builder(*args, **kwargs) or ''
            elif include_args:
                suffix = _args_suffix(args, kwargs)
            else:
                suffix = ''
            full_key = make_key(prefix, suffix) if suffix else make_key(prefix)

            # 与 cached_json 共用同一套击穿保护：同一个 key 同时只重建一次
            return load_with_stampede_guard(full_key, ttl, lambda: func(*args, **kwargs))

        return wrapper

    return decorator
