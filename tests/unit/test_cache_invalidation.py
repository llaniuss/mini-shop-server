# -*- coding: utf-8 -*-
"""
Stage 4 —— 缓存失效与手动清除的单元测试。

使用内存假 Redis，不依赖真实 Redis/PostgreSQL。
"""

import importlib.util
import os
import sys

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load('_cache_stage4', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.commands = []
        self.fail = False

    def _fail(self):
        if self.fail:
            raise ConnectionError('redis down')

    def get(self, key):
        self.commands.append(('get', key))
        self._fail()
        return self.store.get(key)

    def set(self, key, value, nx=False, ex=None):
        self.commands.append(('set', key, nx, ex))
        self._fail()
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def setex(self, key, ttl, value):
        self.commands.append(('setex', key))
        self._fail()
        self.store[key] = value
        return True

    def incr(self, key):
        self.commands.append(('incr', key))
        self._fail()
        self.store[key] = str(int(self.store.get(key, 0)) + 1)
        return int(self.store[key])

    def mget(self, *keys):
        self.commands.append(('mget',) + tuple(keys))
        self._fail()
        return [self.store.get(key) for key in keys]

    def eval(self, script, numkeys, key, token):
        self.commands.append(('eval', key, token))
        self._fail()
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    def delete(self, *keys):
        self.commands.append(('delete',) + tuple(keys))
        self._fail()
        return sum(1 for k in keys if self.store.pop(k, None) is not None)

    def expire(self, key, ttl):
        self.commands.append(('expire', key))
        self._fail()
        return key in self.store

    def scan_iter(self, match=None, count=None):
        self.commands.append(('scan_iter', match))
        self._fail()
        import fnmatch
        for k in list(self.store):
            if not match or fnmatch.fnmatchcase(k, match):
                yield k


class FakeApp:
    def __init__(self, **cfg):
        defaults = {'CACHE_ENABLED': True, 'REDIS_URL': 'redis://x/0', 'CACHE_KEY_PREFIX': 'mini-shop:'}
        defaults.update(cfg)
        self.config = defaults
        self.extensions = {}


@pytest.fixture
def client():
    return FakeRedis()


@pytest.fixture
def app(client, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)
    return FakeApp()


def seed(app, mapping):
    """直接写入假 Redis 的 store（值需是可 JSON 读回的文本）。"""
    for k, v in mapping.items():
        cm.cache_set(k, v, app=app)


# ── 分组失效：精确性 ─────────────────────────────────────────────────

def test_invalidate_products_removes_only_products(app, client):
    seed(app, {
        'mini-shop:products:detail:1:host=h': {'id': 1},
        'mini-shop:products:list:3:page=1&size=10:host=h': {'id': 1},
        'mini-shop:categories:all:host=h': [],
        'mini-shop:banners:detail:1:host=h': {},
        'mini-shop:user:1:self:host=h': {},
    })

    cm.invalidate_products(app=app)

    remaining = sorted(client.store)
    assert remaining == [
        'mini-shop:banners:detail:1:host=h',
        'mini-shop:categories:all:host=h',
        'mini-shop:user:1:self:host=h',
    ]


def test_invalidate_categories_also_clears_products(app, client):
    seed(app, {
        'mini-shop:categories:all:host=h': [],
        'mini-shop:categories:detail:2:host=h': {},
        'mini-shop:products:list:2:page=1&size=10:host=h': {},
        'mini-shop:banners:detail:1:host=h': {},
    })

    cm.invalidate_categories(app=app)

    assert sorted(client.store) == ['mini-shop:banners:detail:1:host=h']


def test_invalidate_banners_only_banners(app, client):
    seed(app, {
        'mini-shop:banners:detail:1:host=h': {},
        'mini-shop:products:detail:1:host=h': {},
    })

    cm.invalidate_banners(app=app)

    assert sorted(client.store) == ['mini-shop:products:detail:1:host=h']


def test_invalidate_user_is_scoped_to_one_user(app, client):
    seed(app, {
        'mini-shop:user:1:self:host=h': {'id': 1},
        'mini-shop:user:2:self:host=h': {'id': 2},
        'mini-shop:user:11:self:host=h': {'id': 11},
    })

    cm.invalidate_user(1, app=app)

    # 注意：不能误删 uid=11（前缀必须带冒号）
    assert sorted(client.store) == [
        'mini-shop:user:11:self:host=h',
        'mini-shop:user:2:self:host=h',
    ]


def test_invalidate_user_none_is_noop(app, client):
    seed(app, {'mini-shop:user:1:self:host=h': {}})
    assert cm.invalidate_user(None, app=app) == 0
    assert 'mini-shop:user:1:self:host=h' in client.store


# ── 指标命名空间保护 ─────────────────────────────────────────────────

def test_flush_data_cache_preserves_metrics(app, client):
    seed(app, {
        'mini-shop:products:detail:1:host=h': {},
        'mini-shop:categories:all:host=h': {},
        'mini-shop:banners:detail:1:host=h': {},
        'mini-shop:user:1:self:host=h': {},
        'cache:metrics:hits': 10,
        'cache:metrics:misses': 3,
    })

    cm.flush_data_cache(app=app)

    assert sorted(client.store) == ['cache:metrics:hits', 'cache:metrics:misses']


def test_flush_data_cache_returns_total_removed(app, client):
    seed(app, {
        'mini-shop:products:detail:1:host=h': {},
        'mini-shop:user:1:self:host=h': {},
    })
    assert cm.flush_data_cache(app=app) == 2


def test_no_flushdb_or_flushall_ever_issued(app, client):
    seed(app, {'mini-shop:products:detail:1:host=h': {}})
    cm.flush_data_cache(app=app)
    cm.invalidate_products(app=app)
    cm.invalidate_user(1, app=app)
    issued = [c[0] for c in client.commands]
    assert 'flushdb' not in issued
    assert 'flushall' not in issued
    # 连原始命令名都不应出现
    assert not hasattr(client, 'flushdb')
    assert not hasattr(client, 'flushall')


# ── 幂等与 fail-open ─────────────────────────────────────────────────

def test_invalidation_is_idempotent(app, client):
    cm.invalidate_products(app=app)  # 空缓存
    seed(app, {'mini-shop:products:detail:1:host=h': {}})
    assert cm.invalidate_products(app=app) == 1
    assert cm.invalidate_products(app=app) == 0


def test_invalidation_fails_open_when_redis_down(app, client):
    client.fail = True
    assert cm.invalidate_products(app=app) == 0
    assert cm.invalidate_categories(app=app) == 0
    assert cm.invalidate_banners(app=app) == 0
    assert cm.invalidate_user(1, app=app) == 0
    assert cm.flush_data_cache(app=app) == 0


def test_unknown_group_raises(app):
    with pytest.raises(ValueError):
        cm.invalidate_group('nope', app=app)


# ── invalidate_models 映射 ───────────────────────────────────────────

def test_invalidate_models_maps_product(app, client):
    seed(app, {'mini-shop:products:detail:1:host=h': {}})
    assert cm.invalidate_models('product', app=app) == 1


def test_invalidate_models_maps_category_to_two_groups(app, client):
    seed(app, {
        'mini-shop:categories:all:host=h': {},
        'mini-shop:products:list:1:page=1&size=10:host=h': {},
    })
    assert cm.invalidate_models('category', app=app) == 2
    assert client.store == {}


def test_invalidate_models_ignores_unknown(app, client):
    seed(app, {'mini-shop:products:detail:1:host=h': {}})
    assert cm.invalidate_models('nonexistent', app=app) == 0
    assert 'mini-shop:products:detail:1:host=h' in client.store


def test_invalidate_models_deduplicates_groups(app, client):
    seed(app, {'mini-shop:products:detail:1:host=h': {}})
    # category 与 product 都会清 products，但只应执行一次删除
    removed = cm.invalidate_models('product', 'category', app=app)
    assert removed == 1