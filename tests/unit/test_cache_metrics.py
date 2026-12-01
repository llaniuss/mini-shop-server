# -*- coding: utf-8 -*-
"""
Stage 5C —— 缓存命中/未命中指标与 CMS 统计接口的单元测试。

不依赖真实 Redis / PostgreSQL：cache 模块按路径加载，CMS 模块用替身注入。
"""

import importlib.util
import os
import sys
import types

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load('_cache_stage5c', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.commands = []
        self.fail = False
        self.fail_incr = False
        self.fail_mget = False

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
        return True

    def setex(self, key, ttl, value):
        self.commands.append(('setex', key, ttl))
        self._maybe_fail()
        self.store[key] = value
        return True

    def delete(self, *keys):
        self.commands.append(('delete',) + tuple(keys))
        self._maybe_fail()
        return sum(1 for k in keys if self.store.pop(k, None) is not None)

    def eval(self, script, numkeys, key, token):
        self.commands.append(('eval', key, token))
        self._maybe_fail()
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    def scan_iter(self, match=None, count=None):
        self.commands.append(('scan_iter', match))
        self._maybe_fail()
        import fnmatch
        for key in list(self.store):
            if match is None or fnmatch.fnmatchcase(key, match):
                yield key

    def incr(self, key):
        self.commands.append(('incr', key))
        if self.fail_incr:
            raise ConnectionError('incr failed')
        self._maybe_fail()
        self.store[key] = str(int(self.store.get(key, 0)) + 1)
        return int(self.store[key])

    def mget(self, *keys):
        self.commands.append(('mget',) + tuple(keys))
        if self.fail_mget:
            raise ConnectionError('mget failed')
        self._maybe_fail()
        return [self.store.get(k) for k in keys]


class FakeLogger:
    def __init__(self):
        self.records = []

    def _add(self, level, message):
        self.records.append((level, message))

    def debug(self, message, *a, **kw):
        self._add('debug', message)

    def info(self, message, *a, **kw):
        self._add('info', message)

    def warning(self, message, *a, **kw):
        self._add('warning', message)


class FakeApp:
    def __init__(self, **cfg):
        defaults = {
            'CACHE_ENABLED': True,
            'REDIS_URL': 'redis://x/0',
            'CACHE_KEY_PREFIX': 'mini-shop:',
            'CACHE_LOCK_TTL': 5,
            'CACHE_LOCK_WAIT': 0.05,
            'CACHE_LOCK_POLL': 0.01,
        }
        defaults.update(cfg)
        self.config = defaults
        self.extensions = {}
        self.logger = FakeLogger()


@pytest.fixture
def client():
    return FakeRedis()


@pytest.fixture
def app(client, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)
    return FakeApp()


def hits(app):
    return int(cm.cache_get(cm.metrics_key(cm.METRIC_HITS, app), app=app) or 0)


def misses(app):
    return int(cm.cache_get(cm.metrics_key(cm.METRIC_MISSES, app), app=app) or 0)


# ── 命名空间与隔离 ───────────────────────────────────────────────────

def test_metrics_keys_live_in_reserved_namespace(app):
    assert cm.metrics_key('hits', app) == 'mini-shop:cache:metrics:hits'
    assert cm.metrics_key('misses', app) == 'mini-shop:cache:metrics:misses'


def test_metrics_namespace_is_outside_data_prefixes():
    for prefix in cm.DATA_PREFIXES.values():
        assert not ('cache:metrics:' + 'hits').startswith(prefix)


def test_metrics_are_isolated_per_app_prefix(client, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)
    a = FakeApp(CACHE_KEY_PREFIX='a:')
    b = FakeApp(CACHE_KEY_PREFIX='b:')

    cm.record_lookup(True, a)
    cm.record_lookup(False, b)

    assert cm.metrics_key('hits', a) == 'a:cache:metrics:hits'
    assert cm.metrics_key('hits', b) == 'b:cache:metrics:hits'
    assert cm.read_metrics(a)['hits'] == 1
    assert cm.read_metrics(a)['misses'] == 0
    assert cm.read_metrics(b)['hits'] == 0
    assert cm.read_metrics(b)['misses'] == 1


# ── 计数语义 ─────────────────────────────────────────────────────────

def test_first_lookup_is_miss_then_hit(app):
    key = cm.make_key('products', 'detail', 1)
    calls = []

    cm.load_with_stampede_guard(key, 60, lambda: calls.append(1) or {'v': 1}, app=app)
    assert misses(app) == 1
    assert hits(app) == 0

    cm.load_with_stampede_guard(key, 60, lambda: calls.append(1) or {'v': 2}, app=app)
    assert misses(app) == 1
    assert hits(app) == 1
    assert calls == [1]


def test_one_logical_lookup_increments_exactly_once(app):
    key = cm.make_key('products', 'detail', 2)

    cm.load_with_stampede_guard(key, 60, lambda: {'v': 1}, app=app)

    # 一次未命中只 +1（锁内重查、抢锁等不算第二次查询）
    assert misses(app) == 1
    assert hits(app) == 0


def test_cached_json_counts_once_per_call(app):
    key = cm.make_key('categories', 'all')

    cm.cached_json(key, 60, lambda: {'a': 1}, app=app)
    cm.cached_json(key, 60, lambda: {'a': 2}, app=app)
    cm.cached_json(key, 60, lambda: {'a': 3}, app=app)

    assert misses(app) == 1
    assert hits(app) == 2


def test_cached_decorator_counts_once_per_call(client, monkeypatch):
    import flask

    calls = []
    real = flask.Flask(__name__)
    real.config.update({
        'CACHE_ENABLED': True,
        'REDIS_URL': 'redis://x/0',
        'CACHE_KEY_PREFIX': 'mini-shop:',
        'CACHE_LOCK_TTL': 5,
        'CACHE_LOCK_WAIT': 0.05,
        'CACHE_LOCK_POLL': 0.01,
    })
    real.extensions[cm.EXTENSION_KEY] = {}
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)

    @cm.cached(ttl=60, key='products:list')
    def compute(page):
        calls.append(page)
        return {'page': page}

    # @cached 通过上下文解析 app；这里用真实 Flask 上下文承载指标命名空间
    with real.app_context():
        compute(1)
        compute(1)
        compute(1)
        metrics = cm.read_metrics()

    assert calls == [1]
    assert metrics['misses'] == 1
    assert metrics['hits'] == 2


def test_stampede_waiting_does_not_inflate_metrics(app, client):
    """被击穿保护挡下的请求只在入口计一次 miss，锁轮询不计数。"""
    key = cm.make_key('products', 'detail', 3)
    # 模拟别的请求正持有锁，且迟迟不写缓存
    client.store[cm.lock_key(key)] = 'other-owner'
    app.config['CACHE_LOCK_WAIT'] = 0.02
    app.config['CACHE_LOCK_POLL'] = 0.01

    cm.load_with_stampede_guard(key, 60, lambda: {'v': 'mine'}, app=app)

    # 多次轮询后等待超时，但只应记为 1 次 miss
    polls = [c for c in client.commands if c[0] == 'get']
    assert len(polls) >= 2
    assert misses(app) == 1


def test_lock_acquired_recheck_hit_still_counts_one_miss(app, client):
    """抢到锁后重查命中他人结果时，也不额外记一次 hit。"""
    key = cm.make_key('products', 'detail', 4)
    import json

    def write_on_lock(lock_key):
        if lock_key == cm.lock_key(key):
            client.store[key] = json.dumps({'v': 'other'})

    client.set = (lambda orig: (lambda k, v, nx=False, ex=None: (
        orig(k, v, nx, ex), write_on_lock(k) if nx else None, True)[2]))(client.set)

    result = cm.load_with_stampede_guard(key, 60, lambda: {'v': 'mine'}, app=app)

    assert result == {'v': 'other'}
    assert misses(app) == 1
    assert hits(app) == 0


def test_raw_primitives_do_not_count(app):
    """cache_get / cache_has 属于底层原语，不计入应用级指标。"""
    key = cm.make_key('t')
    cm.cache_set(key, 'v', app=app)

    cm.cache_get(key, app=app)
    cm.cache_has(key, app=app)
    cm.cache_lookup(key, app=app)

    assert hits(app) == 0
    assert misses(app) == 0


# ── 禁用 / 不可用 ────────────────────────────────────────────────────

def test_disabled_cache_does_not_count_as_miss(monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: None)
    disabled = FakeApp(CACHE_ENABLED=False)
    key = cm.make_key('t')

    assert cm.load_with_stampede_guard(key, 60, lambda: 'v', app=disabled) == 'v'

    assert cm.read_metrics(disabled) is None


def test_redis_down_does_not_count_as_miss(app, client):
    client.fail = True
    key = cm.make_key('t')
    calls = []

    for _ in range(3):
        assert cm.load_with_stampede_guard(key, 60, lambda: calls.append(1) or 'v', app=app) == 'v'

    # 降级读取不算普通未命中
    assert misses(app) == 0
    assert hits(app) == 0
    assert calls == [1, 1, 1]


def test_metrics_failure_does_not_break_reads(app, client):
    client.fail_incr = True
    key = cm.make_key('t')
    calls = []

    assert cm.load_with_stampede_guard(key, 60, lambda: calls.append(1) or {'v': 1}, app=app) == {'v': 1}
    assert cm.load_with_stampede_guard(key, 60, lambda: calls.append(1) or {'v': 2}, app=app) == {'v': 1}
    assert calls == [1]  # 缓存仍然正常工作


def test_metrics_failure_logs_once_not_per_request(app, client):
    client.fail_incr = True
    key = cm.make_key('t')

    for _ in range(5):
        cm.load_with_stampede_guard(key, 60, lambda: {'v': 1}, app=app)

    warnings = [m for lvl, m in app.logger.records if 'metrics' in m]
    assert len(warnings) == 1


def test_read_metrics_returns_none_when_redis_down(app, client):
    client.fail = True
    assert cm.read_metrics(app) is None


def test_read_metrics_returns_none_when_mget_fails(app, client):
    client.fail_mget = True
    assert cm.read_metrics(app) is None


def test_read_metrics_missing_counters_are_zero(app):
    metrics = cm.read_metrics(app)
    assert metrics == {'hits': 0, 'misses': 0, 'total': 0, 'hit_rate': 0.0}


# ── 命中率 ───────────────────────────────────────────────────────────

@pytest.mark.parametrize('h, m, rate', [
    (0, 0, 0.0),
    (1, 1, 0.5),
    (3, 1, 0.75),
    (0, 5, 0.0),
    (5, 0, 1.0),
])
def test_hit_rate_calculation(app, h, m, rate):
    if h:
        cm.record_lookup(True, app)
    for _ in range(max(h - 1, 0)):
        cm.record_lookup(True, app)
    for _ in range(m):
        cm.record_lookup(False, app)

    metrics = cm.read_metrics(app)
    assert metrics['hits'] == h
    assert metrics['misses'] == m
    assert metrics['total'] == h + m
    assert metrics['hit_rate'] == pytest.approx(rate)


# ── 清零不受清缓存影响 ───────────────────────────────────────────────

def test_flush_data_cache_preserves_metrics(app, client):
    cm.record_lookup(True, app)
    cm.record_lookup(False, app)
    cm.cache_set('mini-shop:products:detail:1:host=h', {}, app=app)

    cm.flush_data_cache(app=app)

    assert cm.read_metrics(app)['hits'] == 1
    assert cm.read_metrics(app)['misses'] == 1
    assert 'mini-shop:products:detail:1:host=h' not in client.store


def test_group_invalidation_preserves_metrics(app, client):
    cm.record_lookup(True, app)
    cm.cache_set('mini-shop:products:detail:1:host=h', {}, app=app)

    cm.invalidate_group('products', app=app)

    assert cm.read_metrics(app)['hits'] == 1


def test_reset_metrics_only_clears_counters(app, client):
    cm.record_lookup(True, app)
    cm.record_lookup(False, app)
    cm.cache_set('mini-shop:products:detail:1:host=h', {}, app=app)

    removed = cm.reset_metrics(app)

    assert removed == 2
    assert cm.read_metrics(app) == {'hits': 0, 'misses': 0, 'total': 0, 'hit_rate': 0.0}
    # 数据缓存不受影响
    assert 'mini-shop:products:detail:1:host=h' in client.store


def test_no_flushdb_or_flushall_issued(app, client):
    cm.record_lookup(True, app)
    cm.cache_set('mini-shop:x', 1, app=app)
    cm.flush_data_cache(app=app)
    cm.reset_metrics(app)

    issued = [c[0] for c in client.commands]
    assert 'flushdb' not in issued
    assert 'flushall' not in issued


# ── CMS 统计接口 ─────────────────────────────────────────────────────

def _load_cms_module(cache_module, token_stub=None):
    """加载 CMS 路由模块，依赖全部用替身注入。"""
    redprint_mod = types.ModuleType('app.extensions.api_docs.redprint')

    class Redprint:
        def __init__(self, **kw):
            self.kw = kw

        def route(self, *a, **kw):
            return lambda f: f

        def route_meta(self, *a, **kw):
            return lambda f: f

        def doc(self, *a, **kw):
            return lambda f: f

    redprint_mod.Redprint = Redprint

    _admin_guard = token_stub or (lambda f: f)

    class _Auth:
        admin_required = staticmethod(_admin_guard)

    token_mod = types.ModuleType('app.core.token_auth')
    token_mod.auth = _Auth()

    err_mod = types.ModuleType('app.core.error')

    class ParameterException(Exception):
        pass

    err_mod.ParameterException = ParameterException

    def Success(data=None, **kw):
        return {'error_code': 1, 'msg': 'success', 'data': data}

    error_code_mod = types.ModuleType('app.libs.error_code')
    error_code_mod.Success = Success

    docs_mod = types.ModuleType('app.extensions.api_docs.cms.cache')
    # 路由装饰器会读取这些描述文案
    docs_mod.cache_stats_note = 'stats note'
    docs_mod.clear_cache_note = 'clear note'
    docs_mod.clear_cache_metrics_note = 'metrics note'

    class _Req:
        args = {}

    flask_mod = types.ModuleType('flask')
    flask_mod.request = _Req()

    stubs = {
        'app.extensions.api_docs.redprint': redprint_mod,
        'app.extensions.api_docs.cms.cache': docs_mod,
        'app.core.token_auth': token_mod,
        'app.core.error': err_mod,
        'app.libs.error_code': error_code_mod,
        'flask': flask_mod,
    }
    # 保存原始模块，测试结束后精确还原，避免污染同进程的其他测试
    originals = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)

    real_cache = sys.modules.get('app.core.cache')
    sys.modules['app.core.cache'] = cache_module
    try:
        mod = _load('_cms_cache_stage5c',
                    os.path.join(_REPO_ROOT, 'app', 'api', 'cms', 'cache.py'))
    finally:
        for name, original in originals.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original
        if real_cache is not None:
            sys.modules['app.core.cache'] = real_cache
        else:
            sys.modules.pop('app.core.cache', None)
    return mod


def test_cms_stats_returns_expected_statistics(app, client):
    cm.record_lookup(True, app)
    cm.record_lookup(True, app)
    cm.record_lookup(False, app)

    bound = types.SimpleNamespace()
    bound.is_available = lambda: cm.is_available(app)
    bound.read_metrics = lambda: cm.read_metrics(app)
    bound.reset_metrics = lambda: cm.reset_metrics(app)
    bound.DATA_PREFIXES = cm.DATA_PREFIXES
    bound.flush_data_cache = lambda: cm.flush_data_cache(app=app)
    bound.invalidate_group = lambda g: cm.invalidate_group(g, app=app)

    mod = _load_cms_module(bound)
    resp = mod.cache_stats()

    data = resp['data']
    assert data['available'] is True
    assert data['hits'] == 2
    assert data['misses'] == 1
    assert data['total'] == 3
    assert data['hit_rate'] == pytest.approx(2 / 3)


def test_cms_stats_handles_redis_unavailable(app, client):
    client.fail = True
    bound = types.SimpleNamespace()
    bound.is_available = lambda: False
    bound.read_metrics = lambda: None
    bound.reset_metrics = lambda: 0
    bound.DATA_PREFIXES = cm.DATA_PREFIXES
    bound.flush_data_cache = lambda: 0
    bound.invalidate_group = lambda g: 0

    mod = _load_cms_module(bound)
    resp = mod.cache_stats()

    data = resp['data']
    assert data['available'] is False
    # 不伪造 0：未初始化 / 不可用时为 null
    assert data['hits'] is None
    assert data['misses'] is None
    assert data['total'] is None
    assert data['hit_rate'] is None


def test_cms_stats_requires_admin(app):
    bound = types.SimpleNamespace()
    bound.is_available = lambda: True
    bound.read_metrics = lambda: None
    bound.reset_metrics = lambda: 0
    bound.DATA_PREFIXES = cm.DATA_PREFIXES
    bound.flush_data_cache = lambda: 0
    bound.invalidate_group = lambda g: 0

    calls = []

    def rejecting(f):
        def wrapper(*a, **kw):
            raise PermissionError('admin only')
        wrapper.__name__ = f.__name__
        calls.append(f.__name__)
        return wrapper

    mod = _load_cms_module(bound, token_stub=rejecting)
    # 被 admin 守卫拒绝
    with pytest.raises(PermissionError):
        mod.cache_stats()
    assert calls


def test_cms_stats_source_uses_admin_required():
    """静态确认统计路由挂了 admin_required 守卫。"""
    src = open(os.path.join(_REPO_ROOT, 'app', 'api', 'cms', 'cache.py'),
               encoding='utf-8').read()
    idx = src.index('def cache_stats')
    head = src[:idx]
    assert '@auth.admin_required' in head
