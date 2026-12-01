# -*- coding: utf-8 -*-
"""
Stage 3 —— DAO 层缓存集成测试。

不连数据库、不连 Redis：用假 Redis 接管缓存，用假查询函数接管 SQLAlchemy。
重点验证 key 维度、命中/未命中、404 不缓存、热门商品回退。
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


cm = _load('_cache_stage3_dao', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.fail = False

    def _fail(self):
        if self.fail:
            raise ConnectionError('redis down')

    def get(self, key):
        self._fail()
        return self.store.get(key)

    def set(self, key, value, nx=False, ex=None):
        self._fail()
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def setex(self, key, ttl, value):
        self._fail()
        self.store[key] = value
        self.ttls[key] = ttl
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
        self._fail()
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    def delete(self, *keys):
        self._fail()
        return sum(1 for k in keys if self.store.pop(k, None) is not None)

    def expire(self, key, ttl):
        self._fail()
        return key in self.store

    def scan_iter(self, match=None, count=None):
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


# ── 用一个精简的假模型代替 ORM 实例 ──────────────────────────────────

class FakeModel:
    def __init__(self, data):
        self._data = dict(data)
        self._locked = False
        self.hidden = []

    def keys(self):
        return list(self._data)

    def __getitem__(self, k):
        return self._data[k]

    def hide(self, *keys):
        self.hidden.extend(keys)
        for k in keys:
            self._data.pop(k, None)
        return self

    def lock_fileds(self):
        self._locked = True


# ── 通用：cached_json 的键维度 ───────────────────────────────────────

def test_detail_key_differs_by_host(app, client):
    k1 = cm.make_key('products', 'detail', 1, host='http://h1')
    k2 = cm.make_key('products', 'detail', 1, host='http://h2')
    cm.cached_json(k1, 600, lambda: {'v': 'h1'}, app=app)
    assert cm.cached_json(k2, 600, lambda: {'v': 'h2'}, app=app) == {'v': 'h2'}


def test_list_key_differs_by_page_and_size(app):
    base = ('products', 'list', 3)
    k1 = cm.make_key(*base, page=1, size=10)
    k2 = cm.make_key(*base, page=2, size=10)
    k3 = cm.make_key(*base, page=1, size=20)
    assert len({k1, k2, k3}) == 3


def test_user_key_differs_by_uid(app):
    k1 = cm.make_key('user', 1, 'self', host='http://h')
    k2 = cm.make_key('user', 2, 'self', host='http://h')
    cm.cached_json(k1, 3600, lambda: {'id': 1}, app=app)
    cm.cached_json(k2, 3600, lambda: {'id': 2}, app=app)
    assert cm.cache_get(k1, app=app) == {'id': 1}
    assert cm.cache_get(k2, app=app) == {'id': 2}


# ── 命中/未命中 ──────────────────────────────────────────────────────

def test_second_call_hits_cache(app):
    key = cm.make_key('products', 'detail', 7, host='http://h')
    calls = []

    def producer():
        calls.append(1)
        return {'id': 7}

    cm.cached_json(key, 600, producer, app=app)
    cm.cached_json(key, 600, producer, app=app)
    assert calls == [1]


def test_ttl_is_stored(app, client):
    key = cm.make_key('categories', 'all', host='http://h')
    cm.cached_json(key, 1800, lambda: [], app=app)
    assert client.ttls[key] == 1800


# ── 404 不缓存 ───────────────────────────────────────────────────────

class NotFound(Exception):
    pass


def test_not_found_is_not_cached(app, client):
    key = cm.make_key('products', 'detail', 999, host='http://h')

    def producer():
        raise NotFound('未查询到数据')

    with pytest.raises(NotFound):
        cm.cached_json(key, 600, producer, app=app)
    assert key not in client.store


def test_not_found_repeats_query(app):
    key = cm.make_key('banners', 'detail', 404, host='http://h')
    calls = []

    def producer():
        calls.append(1)
        raise NotFound()

    for _ in range(2):
        with pytest.raises(NotFound):
            cm.cached_json(key, 900, producer, app=app)
    assert calls == [1, 1]


# ── Redis 退化 ───────────────────────────────────────────────────────

def test_reads_still_work_when_redis_down(app, client):
    client.fail = True
    key = cm.make_key('categories', 'all', host='http://h')
    assert cm.cached_json(key, 1800, lambda: [{'id': 1}], app=app) == [{'id': 1}]
    assert cm.cached_json(key, 1800, lambda: [{'id': 1}], app=app) == [{'id': 1}]


def test_user_payload_isolated_when_redis_down(app, client):
    client.fail = True
    k1 = cm.make_key('user', 1, 'self', host='http://h')
    k2 = cm.make_key('user', 2, 'self', host='http://h')
    assert cm.cached_json(k1, 3600, lambda: {'id': 1}, app=app) == {'id': 1}
    assert cm.cached_json(k2, 3600, lambda: {'id': 2}, app=app) == {'id': 2}


# ── 热门商品：查询构造与回退 ─────────────────────────────────────────

def test_hot_product_query_uses_paid_and_delivered_and_order_delete_time():
    """静态检查查询构造：只统计 PAID/DELIVERED，且只过滤 Order.delete_time。"""
    src = _read(os.path.join(_REPO_ROOT, 'app', 'dao', 'product.py'))
    start = src.index('def get_hot_product_ids')
    end = src.index('def get_hot_products')
    body = src[start:end]

    assert 'OrderStatusEnum.PAID.value' in body
    assert 'OrderStatusEnum.DELIVERED.value' in body
    # 只允许 Order.delete_time，不能出现 order_product 的 delete_time
    assert 'Order.delete_time' in body
    assert 'Order2Product.delete_time' not in body
    assert 'order_product.delete_time' not in body
    # 按销量求和倒序
    assert 'func.sum(Order2Product.count)' in body
    assert 'desc()' in body


def test_hot_products_falls_back_to_recent_when_no_orders(app, client, monkeypatch):
    """没有任何符合条件的订单时回退到最新商品。"""
    dao = _load_product_dao_with_fakes(app, monkeypatch, hot_ids=[])
    recent = {'items': [{'id': 99}]}
    monkeypatch.setattr(dao.ProductDao, 'get_most_recent', staticmethod(lambda count: recent))

    result = dao.ProductDao._query_hot_products(5)
    assert result == recent


def test_hot_products_uses_order_ranking_when_available(app, client, monkeypatch):
    dao = _load_product_dao_with_fakes(app, monkeypatch, hot_ids=[2, 1])
    monkeypatch.setattr(dao.ProductDao, 'get_most_recent',
                        staticmethod(lambda count: pytest.fail('不应回退到最新商品')))
    # 替换取商品详情的查询，避免触发 ORM mapper 初始化
    monkeypatch.setattr(dao.ProductDao, '_fetch_products_by_ids',
                        staticmethod(lambda ids: [FakeModel({'id': i}) for i in ids]))

    result = dao.ProductDao._query_hot_products(5)
    assert [item['id'] for item in result['items']] == [2, 1]


def test_hot_products_cached_under_hot_key(app, client, monkeypatch):
    dao = _load_product_dao_with_fakes(app, monkeypatch, hot_ids=[1])
    monkeypatch.setattr(dao.ProductDao, '_query_hot_products', staticmethod(lambda count: {'items': []}))
    dao.ProductDao.get_hot_products(count=3)
    assert any('products:hot' in k for k in client.store)


def _load_product_dao_with_fakes(app, monkeypatch, hot_ids):
    """加载真实 DAO 模块，替换数据库访问与 host，缓存使用测试 app 的假 Redis。"""
    dao = _load('_product_dao_under_test', os.path.join(_REPO_ROOT, 'app', 'dao', 'product.py'))
    monkeypatch.setattr(dao, 'cached_json',
                        lambda key, ttl, producer, app=None: cm.cached_json(key, ttl, producer, app=app))
    monkeypatch.setattr(dao, 'make_key', cm.make_key)
    monkeypatch.setattr(dao, 'request_host', lambda: 'http://testhost')
    monkeypatch.setattr(dao.ProductDao, 'get_hot_product_ids', staticmethod(lambda limit=15: list(hot_ids)))
    return dao


def _read(path):
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()
