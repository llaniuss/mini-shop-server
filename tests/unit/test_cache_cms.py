# -*- coding: utf-8 -*-
"""
Stage 4 —— CMS 缓存清除接口与 flask-admin 钩子映射的单元测试。

不连数据库：接口逻辑通过替换 request.args 与 cache 函数验证；
admin 钩子通过一个最简 ModelView 替身验证映射行为。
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


cm = _load('_cache_stage4_cms', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.commands = []
        self.fail = False

    def _fail(self):
        if self.fail:
            raise ConnectionError('down')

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
        self.commands.append(('delete',) + tuple(keys))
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


# ── 分组清单与保护 ───────────────────────────────────────────────────

def test_data_prefixes_do_not_include_metrics():
    for prefix in cm.DATA_PREFIXES.values():
        assert not prefix.startswith('cache:metrics')
    assert 'cache:metrics:' not in cm.DATA_PREFIXES.values()


def test_data_prefixes_cover_four_resources():
    assert set(cm.DATA_PREFIXES) == {'products', 'categories', 'banners', 'users'}


# ── admin 钩子映射 ───────────────────────────────────────────────────

def _load_admin_base():
    """加载 orm_admin/base.py 的映射常量，避免依赖 flask_admin 实例化。"""
    src_path = os.path.join(_REPO_ROOT, 'app', 'extensions', 'orm_admin', 'base.py')
    with open(src_path, 'r', encoding='utf-8') as f:
        src = f.read()

    # 只取出两个映射常量，避免 import flask_admin 造成的重量级依赖
    ns = {}
    start = src.index('MODEL_GROUP_MAP')
    end = src.index('class ModelView')
    exec(compile(src[start:end], 'base_consts', 'exec'), ns)
    return ns


def test_model_group_map_covers_expected_models():
    ns = _load_admin_base()
    mapping = ns['MODEL_GROUP_MAP']
    assert mapping['product'] == ('product',)
    assert mapping['category'] == ('category',)
    assert mapping['banner'] == ('banner',)
    # BannerItem 变更影响的是 banner 响应
    assert mapping['banneritem'] == ('banner',)


def test_user_payload_owner_attr_map():
    ns = _load_admin_base()
    owners = ns['USER_PAYLOAD_OWNER_ATTR']
    # User 用自身 id，Address 用 user_id 指向所属用户
    assert owners['user'] == 'id'
    assert owners['address'] == 'user_id'


def test_model_view_hook_invalidates_mapped_group(monkeypatch):
    """4.4：admin 钩子应把模型映射到正确的缓存分组。"""
    import app.extensions.orm_admin.base as base

    captured = []
    monkeypatch.setattr(base, 'invalidate_models', lambda *names: captured.append(names))

    Product = type('Product', (), {})
    BannerItem = type('BannerItem', (), {})

    class DummyView:
        def __init__(self, model):
            self.model = model

        _model_group_names = base.ModelView._model_group_names

    base.ModelView._invalidate_model(DummyView(Product), object())
    base.ModelView._invalidate_model(DummyView(BannerItem), object())

    assert ('product',) in captured
    assert ('banner',) in captured


# ── CMS 清除逻辑（直接调用 cache 层，验证分组行为） ───────────────────

def test_clear_single_group_removes_only_that_group(app, client):
    cm.cache_set('mini-shop:banners:detail:1:host=h', {}, app=app)
    cm.cache_set('mini-shop:products:detail:1:host=h', {}, app=app)

    cm.invalidate_group('banners', app=app)

    assert sorted(client.store) == ['mini-shop:products:detail:1:host=h']


def test_clear_all_preserves_metrics(app, client):
    cm.cache_set('mini-shop:products:detail:1:host=h', {}, app=app)
    cm.cache_set('cache:metrics:hits', 5, app=app)

    cm.flush_data_cache(app=app)

    assert sorted(client.store) == ['cache:metrics:hits']


def test_clear_unknown_group_rejected():
    with pytest.raises(ValueError):
        cm.invalidate_group('unknown-group')


def test_clear_when_redis_down_reports_zero(app, client):
    client.fail = True
    assert cm.flush_data_cache(app=app) == 0
    assert cm.invalidate_group('products', app=app) == 0