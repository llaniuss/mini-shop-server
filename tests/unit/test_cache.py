# -*- coding: utf-8 -*-
"""
app/core/cache.py 的单元测试。

使用内存假 Redis，不依赖真实 Redis 服务，也不依赖 PostgreSQL
（因此不导入 app 包，避免触发 create_app() 的建表逻辑）。
"""

import importlib.util
import os
import sys

import pytest


# ── 以文件路径加载被测模块，绕开 app/__init__.py 的数据库依赖 ──────────
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CACHE_PATH = os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py')


def _load_cache_module():
    spec = importlib.util.spec_from_file_location('_cache_under_test', _CACHE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules['_cache_under_test'] = module
    spec.loader.exec_module(module)
    return module


cm = _load_cache_module()


# ── 假 Redis ─────────────────────────────────────────────────────────

class FakeRedis:
    """只实现被测代码用到的 redis-py 方法。"""

    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.commands = []
        self.fail = False

    def _maybe_fail(self):
        if self.fail:
            raise ConnectionError('fake redis is down')

    def get(self, key):
        self.commands.append(('get', key))
        self._maybe_fail()
        return self.store.get(key)

    def set(self, key, value, nx=False, ex=None):
        self.commands.append(('set', key, nx, ex))
        self._maybe_fail()
        if nx and key in self.store:
            return None
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    def setex(self, key, ttl, value):
        self.commands.append(('setex', key, ttl))
        self._maybe_fail()
        self.store[key] = value
        self.ttls[key] = ttl
        return True

    def delete(self, *keys):
        self.commands.append(('delete',) + keys)
        self._maybe_fail()
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                self.ttls.pop(key, None)
                removed += 1
        return removed

    def incr(self, key):
        self.commands.append(('incr', key))
        self._maybe_fail()
        self.store[key] = str(int(self.store.get(key, 0)) + 1)
        return int(self.store[key])

    def mget(self, *keys):
        self.commands.append(('mget',) + tuple(keys))
        self._maybe_fail()
        return [self.store.get(key) for key in keys]

    def eval(self, script, numkeys, key, token):
        self.commands.append(('eval', key, token))
        self._maybe_fail()
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    def expire(self, key, ttl):
        self.commands.append(('expire', key, ttl))
        self._maybe_fail()
        if key not in self.store:
            return False
        self.ttls[key] = ttl
        return True

    def scan_iter(self, match=None, count=None):
        self.commands.append(('scan_iter', match))
        self._maybe_fail()
        import fnmatch
        for key in list(self.store):
            if match is None or fnmatch.fnmatchcase(key, match):
                yield key


class FakeApp:
    """满足 cache 模块所需的最小 Flask app 替身。"""

    def __init__(self, **config):
        defaults = {
            'CACHE_ENABLED': True,
            'REDIS_URL': 'redis://localhost:6379/0',
            'CACHE_KEY_PREFIX': 'mini-shop:',
        }
        defaults.update(config)
        self.config = defaults
        self.extensions = {}


@pytest.fixture
def redis_client():
    return FakeRedis()


@pytest.fixture
def app(redis_client, monkeypatch):
    """构造 app 并把假 Redis 注入到它的 per-app 状态里。"""
    application = FakeApp()

    def fake_get_client(app_arg=None):
        # 直接返回假客户端，绕过 from_url
        return redis_client

    monkeypatch.setattr(cm, 'get_client', fake_get_client)
    return application


@pytest.fixture(autouse=True)
def _reset_state():
    yield


# ── make_key ─────────────────────────────────────────────────────────

def test_make_key_includes_default_prefix():
    assert cm.make_key('products') == 'mini-shop:products'


def test_make_key_uses_app_prefix(app):
    app.config['CACHE_KEY_PREFIX'] = 'other:'
    assert cm.make_key('products', app=app) == 'other:products'


def test_make_key_joins_positional_parts():
    assert cm.make_key('products', 'list', 1) == 'mini-shop:products:list:1'


def test_make_key_kwargs_are_sorted_and_deterministic():
    a = cm.make_key('products', page=1, size=10)
    b = cm.make_key('products', size=10, page=1)
    assert a == b
    assert a == 'mini-shop:products:page=1&size=10'


def test_make_key_escapes_delimiters_to_prevent_namespace_forgery():
    forged = cm.make_key('a', 'b:c')
    legit = cm.make_key('a:b', 'c')
    assert forged != legit
    # 片段内的 ':' 必须被转义，避免拼出与另一命名空间相同的 key
    assert '%3A' in forged


def test_make_key_skips_empty_parts():
    assert cm.make_key('products', '', None, 'list') == 'mini-shop:products:list'


def test_make_key_escapes_wildcards():
    key = cm.make_key('products', 'a*b')
    assert '%2A' in key
    assert '*' not in key


# ── 序列化 ───────────────────────────────────────────────────────────

@pytest.mark.parametrize('value', [
    {'a': 1, 'b': [1, 2, 3]},
    [1, 2, 3],
    'hello',
    '中文商品名',
    42,
    3.14,
    True,
    False,
])
def test_round_trip_json_serializable_values(app, value):
    key = cm.make_key('t')
    assert cm.cache_set(key, value, app=app) is True
    assert cm.cache_get(key, app=app) == value


def test_cached_none_uses_sentinel(app):
    key = cm.make_key('t')
    assert cm.cache_set(key, None, app=app) is True
    found, value = cm.cache_lookup(key, app=app)
    assert found is True
    assert value is None


def test_cache_lookup_distinguishes_miss_from_cached_none(app):
    key = cm.make_key('never-set')
    found, value = cm.cache_lookup(key, app=app)
    assert found is False
    assert value is None


def test_non_serializable_value_is_not_stored(app):
    class Opaque(object):
        pass

    key = cm.make_key('t')
    assert cm.cache_set(key, Opaque(), app=app) is False
    assert cm.cache_lookup(key, app=app) == (False, None)


def test_datetime_is_not_auto_serialized(app):
    from datetime import datetime
    key = cm.make_key('t')
    assert cm.cache_set(key, datetime.now(), app=app) is False


# ── get / set ────────────────────────────────────────────────────────

def test_miss_returns_none(app):
    assert cm.cache_get(cm.make_key('absent'), app=app) is None


def test_ttl_is_passed_to_setex(app, redis_client):
    key = cm.make_key('t')
    cm.cache_set(key, 'v', ttl=300, app=app)
    assert redis_client.ttls[key] == 300


def test_set_without_ttl_uses_plain_set(app, redis_client):
    key = cm.make_key('t')
    cm.cache_set(key, 'v', app=app)
    assert any(cmd[0] == 'set' for cmd in redis_client.commands)
    assert key not in redis_client.ttls


# ── delete / expire ──────────────────────────────────────────────────

def test_delete_removes_keys_and_returns_count(app):
    k1, k2 = cm.make_key('a'), cm.make_key('b')
    cm.cache_set(k1, 1, app=app)
    cm.cache_set(k2, 2, app=app)
    assert cm.cache_delete(k1, k2, app=app) == 2
    assert cm.cache_get(k1, app=app) is None


def test_delete_missing_key_returns_zero(app):
    assert cm.cache_delete(cm.make_key('absent'), app=app) == 0


def test_expire_refreshes_ttl(app, redis_client):
    key = cm.make_key('t')
    cm.cache_set(key, 'v', ttl=10, app=app)
    assert cm.cache_expire(key, 99, app=app) is True
    assert redis_client.ttls[key] == 99


def test_expire_missing_key_returns_false(app):
    assert cm.cache_expire(cm.make_key('absent'), 99, app=app) is False


# ── pattern delete / flush ───────────────────────────────────────────

def test_delete_pattern_removes_only_matches(app):
    a = cm.make_key('products', 'list', 1)
    b = cm.make_key('products', 'list', 2)
    c = cm.make_key('products', 'detail', 1)
    for key in (a, b, c):
        cm.cache_set(key, 'v', app=app)

    removed = cm.cache_delete_pattern('products:list:*', app=app)

    assert removed == 2
    assert cm.cache_get(a, app=app) is None
    assert cm.cache_get(b, app=app) is None
    assert cm.cache_get(c, app=app) == 'v'


def test_flush_removes_prefixed_keys_only(app):
    ours = cm.make_key('products')
    foreign = 'another-app:products'
    cm.cache_set(ours, 'v', app=app)
    app.extensions[cm.EXTENSION_KEY] = app.extensions.get(cm.EXTENSION_KEY, {})
    # 直接塞入不属于本应用前缀的 key
    cm.get_client(app).store[foreign] = '"x"'

    assert cm.cache_flush(app=app) == 1
    assert cm.cache_get(ours, app=app) is None
    assert cm.get_client(app).store.get(foreign) == '"x"'


def test_flush_never_issues_flushdb_or_flushall(app, redis_client):
    cm.cache_set(cm.make_key('x'), 1, app=app)
    cm.cache_flush(app=app)
    issued = [cmd[0] for cmd in redis_client.commands]
    assert 'flushdb' not in issued
    assert 'flushall' not in issued


# ── 优雅降级 ─────────────────────────────────────────────────────────

class _RecordingLogger:
    def __init__(self):
        self.records = []

    def debug(self, message, *a, **kw):
        self.records.append(('debug', message))

    def info(self, message, *a, **kw):
        self.records.append(('info', message))

    def warning(self, message, *a, **kw):
        self.records.append(('warning', message))


def test_degraded_state_is_logged_once_not_per_call(app, redis_client):
    """2.2：Redis 不可用时只在状态变化时记一条，不随每次调用刷屏。"""
    app.logger = _RecordingLogger()
    redis_client.fail = True
    key = cm.make_key('t')

    for _ in range(5):
        assert cm.cache_get(key, app=app) is None

    degraded = [m for _lvl, m in app.logger.records if 'unavailable' in m]
    assert len(degraded) == 1

def test_all_operations_fail_open_when_redis_errors(app, redis_client):
    redis_client.fail = True
    key = cm.make_key('t')

    assert cm.cache_get(key, app=app) is None
    assert cm.cache_set(key, 'v', app=app) is False
    assert cm.cache_delete(key, app=app) == 0
    assert cm.cache_expire(key, 10, app=app) is False
    assert cm.cache_delete_pattern('*', app=app) == 0
    assert cm.is_available(app) is False


def test_availability_turns_true_after_success(app, redis_client):
    cm.cache_set(cm.make_key('t'), 'v', app=app)
    assert cm.is_available(app) is True


def test_caching_disabled_returns_safe_values(monkeypatch):
    disabled = FakeApp(CACHE_ENABLED=False)
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: None)
    assert cm.cache_get('k', app=disabled) is None
    assert cm.cache_set('k', 'v', app=disabled) is False
    assert cm.cache_flush(app=disabled) == 0


def test_operations_outside_app_context_do_not_raise(monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: None)
    assert cm.cache_get('k') is None
    assert cm.cache_set('k', 'v') is False
    assert cm.cache_delete('k') == 0
    assert cm.cache_flush() == 0
    assert cm.is_available() is False


# ── @cached ──────────────────────────────────────────────────────────

def test_cached_miss_executes_once_then_hits(app, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: app_clients[0])
    calls = []

    @cm.cached(ttl=60, key='products:list')
    def compute(page, size):
        calls.append((page, size))
        return {'page': page, 'items': ['a']}

    first = compute(1, 10)
    second = compute(1, 10)

    assert first == second == {'page': 1, 'items': ['a']}
    assert calls == [(1, 10)]


def test_cached_different_args_use_different_keys(app, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: app_clients[0])
    calls = []

    @cm.cached(ttl=60, key='products:list')
    def compute(page):
        calls.append(page)
        return {'page': page}

    compute(1)
    compute(2)
    compute(1)

    assert calls == [1, 2]


def test_cached_passes_ttl(app, redis_client, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: redis_client)

    @cm.cached(ttl=123, key='x')
    def compute():
        return 'v'

    compute()
    assert any(cmd[0] == 'setex' and cmd[2] == 123 for cmd in redis_client.commands)


def test_cached_key_builder_overrides_args(app, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: app_clients[0])

    @cm.cached(ttl=60, key='p', key_builder=lambda pid: 'id-{0}'.format(pid))
    def compute(pid, ignored='x'):
        return pid

    compute(42)
    assert 'id-42' in ''.join(app_clients[0].store.keys())


def test_cached_caches_none_result(app, monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)
    calls = []

    @cm.cached(ttl=60, key='missing')
    def compute():
        calls.append(1)
        return None

    assert compute() is None
    assert compute() is None
    assert calls == [1]


def test_cached_degrades_when_redis_down(app, monkeypatch):
    client = FakeRedis()
    client.fail = True
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)
    calls = []

    @cm.cached(ttl=60, key='x')
    def compute():
        calls.append(1)
        return 'v'

    assert compute() == 'v'
    assert compute() == 'v'
    assert calls == [1, 1]


def test_cached_does_not_cache_when_function_raises(app, monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)

    @cm.cached(ttl=60, key='x')
    def compute():
        raise ValueError('boom')

    with pytest.raises(ValueError):
        compute()
    assert client.store == {}


def test_cached_preserves_metadata():
    @cm.cached(ttl=60, key='x')
    def documented():
        """my docstring"""
        return 1

    assert documented.__name__ == 'documented'
    assert documented.__doc__ == 'my docstring'


# 供 monkeypatch 闭包引用的共享客户端
app_clients = []


@pytest.fixture(autouse=True)
def _prepare_shared_client(monkeypatch):
    client = FakeRedis()
    app_clients[:] = [client]
    yield