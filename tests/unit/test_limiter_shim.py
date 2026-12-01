# -*- coding: utf-8 -*-
"""
app/libs/limiter.py 兼容层的单元测试。

重点验证 cached(timeout, key) 的旧 key 语义：
key.format(request.path, '&k=v' 按 query 后 body 的顺序拼接)
"""

import importlib.util
import os
import sys

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# 按文件路径加载 cache 模块，并注册为 app.core.cache，使 limiter 的绝对导入生效
cm = _load_module('_cache_for_limiter_test', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))

# 构造最小的包结构，让 `from app.core.cache import ...` 可解析
import types
if 'app' not in sys.modules:
    app_pkg = types.ModuleType('app'); app_pkg.__path__ = [os.path.join(_REPO_ROOT, 'app')]
    sys.modules['app'] = app_pkg
if 'app.core' not in sys.modules:
    core_pkg = types.ModuleType('app.core'); core_pkg.__path__ = [os.path.join(_REPO_ROOT, 'app', 'core')]
    sys.modules['app.core'] = core_pkg
sys.modules['app.core.cache'] = cm

limiter = _load_module('_limiter_under_test', os.path.join(_REPO_ROOT, 'app', 'libs', 'limiter.py'))


# ── 旧 Key 语义 ──────────────────────────────────────────────────────

def test_build_legacy_key_matches_original_format():
    key = limiter.build_legacy_key('cached_{}_{}', '/v1/product/recent', {'count': '5'}, {})
    assert key == 'cached_/v1/product/recent_&count=5'


def test_build_legacy_key_without_arguments():
    key = limiter.build_legacy_key('cached_{}_{}', '/v1/banner/1', {}, {})
    assert key == 'cached_/v1/banner/1_'


def test_build_legacy_key_merges_query_then_body():
    key = limiter.build_legacy_key(
        'cached_{}_{}', '/v1/x', {'a': '1'}, {'b': '2'}
    )
    assert key == 'cached_/v1/x_&a=1&b=2'


def test_build_legacy_key_body_overrides_same_name():
    key = limiter.build_legacy_key(
        'cached_{}_{}', '/v1/x', {'a': 'query'}, {'a': 'body'}
    )
    assert key == 'cached_/v1/x_&a=body'


def test_build_legacy_key_single_slot_template():
    # 历史某个版本使用 'view_%s' 风格；format 单槽位时可只传 path
    key = limiter.build_legacy_key('view_{0}', '/v1/y', {}, {})
    assert key == 'view_/v1/y'


# ── 兼容导出 ─────────────────────────────────────────────────────────

def test_module_exports_cached_and_cache():
    assert hasattr(limiter, 'cached')
    assert hasattr(limiter, 'cache')


def test_cache_shim_delegates_to_core(monkeypatch):
    calls = []

    monkeypatch.setattr(limiter, 'cache_get', lambda k: calls.append(('get', k)) or 'v')
    monkeypatch.setattr(limiter, 'cache_set', lambda k, v, ttl=None: calls.append(('set', k)) or True)

    assert limiter.cache.get('k') == 'v'
    limiter.cache.set('k2', 'v', timeout=30)
    assert ('get', 'k') in calls
    assert ('set', 'k2') in calls


# ── 装饰器行为 ───────────────────────────────────────────────────────

class _ReqArgs(dict):
    def to_dict(self):
        return dict(self)


class FakeRequest:
    def __init__(self, path, args=None, body=None):
        self.path = path
        self.args = _ReqArgs(args or {})
        self._body = body

    def get_json(self, silent=False):
        return self._body


def _patch_request(monkeypatch, req):
    monkeypatch.setattr(limiter, 'request', req)


def test_cached_uses_request_path_and_args_for_key(monkeypatch):
    store = {}

    def fake_set(k, v, ttl=None):
        store[k] = v
        return True

    monkeypatch.setattr(limiter, 'cache_lookup', lambda k: (k in store, store.get(k)))
    monkeypatch.setattr(limiter, 'cache_set', fake_set)
    _patch_request(monkeypatch, FakeRequest('/v1/product/recent', {'count': '5'}))

    calls = []

    @limiter.cached(timeout=60, key='cached_{}_{}')
    def view(count):
        calls.append(count)
        return {'count': count}

    view('5')
    view('5')

    assert calls == ['5']
    assert 'cached_/v1/product/recent_&count=5' in store


def test_cached_respects_timeout(monkeypatch):
    recorded = {}

    monkeypatch.setattr(limiter, 'cache_get', lambda k: None)
    monkeypatch.setattr(limiter, 'cache_set', lambda k, v, ttl=None: recorded.setdefault('ttl', ttl) or True)
    _patch_request(monkeypatch, FakeRequest('/v1/x'))

    @limiter.cached(timeout=42, key='cached_{}_{}')
    def view():
        return 'v'

    view()
    assert recorded['ttl'] == 42


def test_cached_caches_none_result(monkeypatch):
    state = {}

    def fake_set(k, v, ttl=None):
        state[k] = v
        return True

    monkeypatch.setattr(limiter, 'cache_lookup', lambda k: (k in state, state.get(k)))
    monkeypatch.setattr(limiter, 'cache_set', fake_set)
    _patch_request(monkeypatch, FakeRequest('/v1/x'))

    calls = []

    @limiter.cached(timeout=60, key='cached_{}_{}')
    def view():
        calls.append(1)
        return None

    view()
    view()
    assert calls == [1]


class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, k):
        return self.store.get(k)

    def set(self, k, v):
        self.store[k] = v
        return True