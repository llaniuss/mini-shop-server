# -*- coding: utf-8 -*-
"""
Stage 3 —— 缓存读取集成的单元测试。

使用内存假 Redis，不依赖真实 Redis 服务，也不依赖 PostgreSQL：
被测 DAO 中的数据库访问通过 monkeypatch 替换为假的查询函数。
"""

import importlib.util
import os
import sys
import types

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ── 加载 cache 模块(不导入 app 包，避免 create_app → create_all 依赖数据库) ──
def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load('_cache_stage3', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}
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
        self.commands.append(('set', key))
        self._fail()
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def setex(self, key, ttl, value):
        self.commands.append(('setex', key, ttl))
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
        self.commands.append(('eval', key, token))
        self._fail()
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    def delete(self, *keys):
        self.commands.append(('delete',) + keys)
        self._fail()
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed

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


# ── 序列化 ───────────────────────────────────────────────────────────

class FakeModel:
    """模拟 ORM 模型经 Flask json_encoder 转 dict 的行为。"""
    def __init__(self, data):
        self._data = data
        self._locked = False

    def keys(self):
        return list(self._data)

    def __getitem__(self, k):
        return self._data[k]

    def lock_fileds(self):
        self._locked = True


def test_serialize_payload_converts_model_like_objects(app):
    """与响应体一致：走 app.json_encoder（app/core/json_encoder.py）转 dict。"""
    import flask
    # 直接装载项目自己的 JSONEncoder，复现 create_app 里的 apply_json_encoder
    encoder_mod = _load('_json_encoder_stage3', os.path.join(_REPO_ROOT, 'app', 'core', 'json_encoder.py'))
    fake_app = flask.Flask(__name__)
    fake_app.json_encoder = encoder_mod.JSONEncoder
    model = FakeModel({'id': 1, 'name': 'x'})
    with fake_app.app_context():
        result = cm.serialize_payload(model)
    assert result == {'id': 1, 'name': 'x'}
    assert model._locked is True  # 编码器会锁定字段，与正常响应路径一致


def test_serialize_payload_handles_plain_structures(app):
    payload = {'total': 2, 'items': [{'id': 1}, {'id': 2}]}
    assert cm.serialize_payload(payload) == payload


def test_serialize_payload_passes_through_none(app):
    assert cm.serialize_payload(None) is None


def test_cached_json_returns_serialized_and_caches(app, client):
    key = cm.make_key('t')
    calls = []

    def producer():
        calls.append(1)
        return {'a': 1}

    assert cm.cached_json(key, 60, producer, app=app) == {'a': 1}
    assert cm.cached_json(key, 60, producer, app=app) == {'a': 1}
    assert calls == [1]


# ── Key 与 host ──────────────────────────────────────────────────────

def test_make_key_includes_host_dimension():
    k1 = cm.make_key('products', 'detail', 1, host='http://a.example')
    k2 = cm.make_key('products', 'detail', 1, host='http://b.example')
    assert k1 != k2


def test_make_key_includes_pagination():
    a = cm.make_key('products', 'list', 3, page=1, size=10)
    b = cm.make_key('products', 'list', 3, page=2, size=10)
    c = cm.make_key('products', 'list', 3, page=1, size=20)
    assert a != b and a != c and b != c


def test_request_host_outside_request_context_is_empty_string():
    assert cm.request_host() == ''


def test_user_keys_are_isolated_per_user():
    a = cm.make_key('user', 1, 'self', host='http://h')
    b = cm.make_key('user', 2, 'self', host='http://h')
    assert a != b


# ── 退化：Redis 不可用 ───────────────────────────────────────────────

def test_cached_json_falls_back_when_redis_errors(app, client):
    client.fail = True
    key = cm.make_key('t')
    calls = []

    def producer():
        calls.append(1)
        return {'a': 1}

    # 每次都应执行 producer 并返回正确数据，不抛异常
    assert cm.cached_json(key, 60, producer, app=app) == {'a': 1}
    assert cm.cached_json(key, 60, producer, app=app) == {'a': 1}
    assert calls == [1, 1]


def test_cached_json_does_not_cache_404(app, client):
    """producer 抛 404 时不应写入缓存。"""
    key = cm.make_key('products', 'detail', 999)

    class NotFoundLike(Exception):
        pass

    def producer():
        raise NotFoundLike()

    with pytest.raises(NotFoundLike):
        cm.cached_json(key, 600, producer, app=app)
    # 404 不写入数据条目（命中/未命中指标不属于数据缓存）
    assert key not in client.store


def test_cached_json_recovers_after_redis_returns(app, client):
    client.fail = True
    key = cm.make_key('t')
    cm.cached_json(key, 60, lambda: {'a': 1}, app=app)

    client.fail = False
    assert cm.cached_json(key, 60, lambda: {'a': 2}, app=app) == {'a': 2}
    # 第二次应命中缓存
    assert cm.cached_json(key, 60, lambda: {'a': 3}, app=app) == {'a': 2}
