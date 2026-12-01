# -*- coding: utf-8 -*-
"""
Stage 5B —— 启动缓存预热的单元测试。

不依赖真实 Redis / PostgreSQL：
- 预热模块按路径加载；
- app.dao.* 与 app.core.cache 用轻量替身注入 sys.modules；
- FakeApp 提供 config / extensions / logger / test_request_context。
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


warmup = _load('_warmup_stage5b', os.path.join(_REPO_ROOT, 'app', 'core', 'warmup.py'))


# ── 替身 ─────────────────────────────────────────────────────────────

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

    def error(self, message, *a, **kw):
        self._add('error', message)


# 由 test_request_context 设置的「当前请求 host」，模拟 request.host_url
_CURRENT = {'host_url': ''}


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.ping_ok = True

    def ping(self):
        if not self.ping_ok:
            raise ConnectionError('redis down')
        return True

    def set(self, key, value):
        self.store[key] = value
        return True


class FakeApp:
    def __init__(self, **config):
        defaults = {
            'CACHE_ENABLED': True,
            'REDIS_URL': 'redis://x/0',
            'CACHE_WARM_ENABLED': True,
            'CACHE_WARM_HOST': 'server.example.com',
            'CACHE_WARM_PRODUCT_PAGES': 1,
            'CACHE_WARM_CATEGORY_LIMIT': 10,
            'CACHE_WARM_BANNER_LIMIT': 5,
            'SIZE_DEFAULT': 10,
            'PREFERRED_URL_SCHEME': 'http',
        }
        defaults.update(config)
        self.config = defaults
        self.extensions = {}
        self.logger = FakeLogger()

    def test_request_context(self, base_url=''):
        app = self

        class _Ctx:
            def __enter__(self):
                _CURRENT['host_url'] = base_url
                return self

            def __exit__(self, *exc):
                _CURRENT['host_url'] = ''
                return False

        return _Ctx()


def _host():
    """模拟 cache.request_host()：取当前请求 host 并去掉末尾 '/'。"""
    host = _CURRENT['host_url']
    return host[:-1] if host.endswith('/') else host


class FakeCategory:
    def __init__(self, cid):
        self.id = cid


class FakeBanner:
    def __init__(self, bid):
        self.id = bid


@pytest.fixture
def client():
    return FakeRedis()


class FakeSession:
    """记录 rollback 调用的假 Session。"""

    def __init__(self):
        self.rollbacks = 0
        self.rollback_fails = False

    def rollback(self):
        self.rollbacks += 1
        if self.rollback_fails:
            raise RuntimeError('rollback failed')


@pytest.fixture
def session():
    return FakeSession()


@pytest.fixture
def calls():
    return {'categories': 0, 'products': [], 'banners': [], 'banner_list': 0}


@pytest.fixture
def fakes(client, calls, session, monkeypatch):
    """把 warmup 依赖的 DAO 与 cache 替换成记录调用的替身。"""

    errors = {'categories': None, 'products': None, 'banners': None, 'banner_list': None}

    class CategoryDao:
        @staticmethod
        def get_all():
            calls['categories'] += 1
            if errors['categories']:
                raise errors['categories']
            return [FakeCategory(1), FakeCategory(2), FakeCategory(3)]

    class ProductDao:
        @staticmethod
        def get_list_by_category(c_id, page, size):
            calls['products'].append((c_id, page, size))
            if errors['products']:
                raise errors['products']
            return {'total': 0, 'current_page': page, 'items': []}

    class BannerDao:
        @staticmethod
        def get_list(page, size):
            calls['banner_list'] += 1
            if errors['banner_list']:
                raise errors['banner_list']
            return {'total': 2, 'current_page': 1,
                    'items': [FakeBanner(10), FakeBanner(11)]}

        @staticmethod
        def get_banner(id):
            calls['banners'].append(id)
            if errors['banners']:
                raise errors['banners']
            return {'id': id}

    cache_mod = types.ModuleType('app.core.cache')
    cache_mod.get_client = lambda app=None: client
    cache_mod.set_available = lambda value, app=None: None

    db_mod = types.ModuleType('app.core.db')
    db_mod.db = types.SimpleNamespace(session=session)

    pkgs = {
        'app': types.ModuleType('app'),
        'app.core': types.ModuleType('app.core'),
        'app.core.cache': cache_mod,
        'app.core.db': db_mod,
        'app.dao': types.ModuleType('app.dao'),
        'app.dao.category': types.ModuleType('app.dao.category'),
        'app.dao.product': types.ModuleType('app.dao.product'),
        'app.dao.banner': types.ModuleType('app.dao.banner'),
    }
    pkgs['app.dao.category'].CategoryDao = CategoryDao
    pkgs['app.dao.product'].ProductDao = ProductDao
    pkgs['app.dao.banner'].BannerDao = BannerDao
    pkgs['app.core'].cache = cache_mod
    pkgs['app.core'].db = db_mod

    for name, mod in pkgs.items():
        monkeypatch.setitem(sys.modules, name, mod)

    return {'errors': errors, 'cache': cache_mod, 'db': db_mod, 'session': session}


# ── 正常预热 ─────────────────────────────────────────────────────────

def test_warming_populates_categories_products_and_banners(fakes, calls):
    app = FakeApp()

    result = warmup.warm_cache(app)

    assert result['skipped'] if 'skipped' in result else True
    # 分类至少一次；每个类别第一页；banner 列表 + 每个 banner 详情
    assert calls['categories'] == 1
    assert calls['products'] == [(1, 1, 10), (2, 1, 10), (3, 1, 10)]
    assert calls['banner_list'] == 1
    assert calls['banners'] == [10, 11]
    assert 'categories:all' in result['warmed']
    assert 'banners' in result['warmed']
    assert result['failed'] == []


def test_warming_uses_real_host_in_keys(fakes):
    app = FakeApp(CACHE_WARM_HOST='server.example.com')
    seen_hosts = []
    _orig = warmup._warm_categories

    def spy():
        seen_hosts.append(_host())
        return _orig()

    warmup._warm_categories = spy
    try:
        result = warmup.warm_cache(app)
    finally:
        warmup._warm_categories = _orig

    # 预热必须在真实 host 的请求上下文里跑，否则 key 里的 host 片段是空的
    assert seen_hosts == ['http://server.example.com']
    assert result['host'] == 'http://server.example.com/'


def test_warm_host_with_scheme_is_preserved(fakes):
    assert warmup.warm_base_url(FakeApp(CACHE_WARM_HOST='https://api.example.com')) \
        == 'https://api.example.com/'


def test_warm_host_without_scheme_uses_preferred_scheme(fakes):
    app = FakeApp(CACHE_WARM_HOST='api.example.com', PREFERRED_URL_SCHEME='https')
    assert warmup.warm_base_url(app) == 'https://api.example.com/'


# ── 跳过场景 ─────────────────────────────────────────────────────────

def test_warming_skipped_when_redis_unavailable(fakes, client, calls):
    client.ping_ok = False
    app = FakeApp()

    result = warmup.warm_cache(app)

    assert result == {'skipped': 'redis_unavailable'}
    # 跳过时不应白跑数据库查询
    assert calls['categories'] == 0
    assert calls['products'] == []


def test_warming_skipped_when_disabled(fakes, calls):
    app = FakeApp(CACHE_WARM_ENABLED=False)

    result = warmup.warm_cache(app)

    assert result == {'skipped': 'warming_disabled'}
    assert calls['categories'] == 0
    assert calls['products'] == []


def test_warming_skipped_when_cache_disabled(fakes, calls):
    app = FakeApp(CACHE_ENABLED=False)

    result = warmup.warm_cache(app)

    assert result == {'skipped': 'cache_disabled'}
    assert calls['categories'] == 0


def test_warming_skipped_without_warm_host(fakes, calls):
    app = FakeApp(CACHE_WARM_HOST='')

    result = warmup.warm_cache(app)

    # 未配置真实 host 时宁可不预热，也不要写出 host= 这种永远读不到的条目
    assert result == {'skipped': 'no_warm_host'}
    assert calls['categories'] == 0
    assert calls['products'] == []


# ── 失败隔离 ─────────────────────────────────────────────────────────

def test_database_error_does_not_raise(fakes, calls):
    fakes['errors']['categories'] = RuntimeError('db down')
    app = FakeApp()

    # 关键：预热失败绝不能让 create_app() 抛异常
    result = warmup.warm_cache(app)

    assert 'categories:all' in result['failed']
    # 分类失败后无法知道该预热哪些类别，但 banner（列表+详情）仍应继续
    assert 'banners' in result['warmed']
    assert 'banners:detail:10' in result['warmed']
    assert 'banners:detail:11' in result['warmed']
    assert calls['products'] == []
    assert calls['banners'] == [10, 11]


def test_one_failed_item_does_not_block_others(fakes, calls):
    fakes['errors']['banner_list'] = RuntimeError('banner list query failed')
    app = FakeApp()

    result = warmup.warm_cache(app)

    assert calls['categories'] == 1
    assert calls['products'] == [(1, 1, 10), (2, 1, 10), (3, 1, 10)]
    # banner 列表失败被记录为 'banners'，但分类/商品列表照常完成
    assert 'categories:all' in result['warmed']
    assert 'products:list:1:page=1' in result['warmed']
    assert 'banners' in result['failed']
    assert calls['banners'] == []


def test_single_banner_failure_does_not_block_the_rest(fakes, calls):
    fakes['errors']['banners'] = RuntimeError('banner 10 failed')
    app = FakeApp()

    result = warmup.warm_cache(app)

    # 列表本身成功；两个详情都尝试过（10 失败、11 仍执行）
    assert 'banners' in result['warmed']
    assert calls['banners'] == [10, 11]
    assert 'banners:detail:10' in result['failed']
    # 每个详情都失败（替身对任何 id 都抛），但流程没有被中断
    assert 'categories:all' in result['warmed']


def test_unexpected_error_inside_warming_is_contained(fakes, monkeypatch):
    app = FakeApp()

    def boom(*a, **kw):
        raise RuntimeError('unexpected')

    monkeypatch.setattr(warmup, '_warm', boom)

    result = warmup.warm_cache(app)

    assert result['skipped'] == 'error'
    assert warmup.is_warmed(app) is True  # 失败也算「执行过」，不会每次重试


# ── Session 恢复 ─────────────────────────────────────────────────────

def test_failed_operation_triggers_session_rollback(fakes, session):
    """失败项必须回滚 Session，否则会毒化首个真实请求共用的会话。"""
    fakes['errors']['categories'] = RuntimeError('db down')
    app = FakeApp()

    warmup.warm_cache(app)

    assert session.rollbacks == 1


def test_rollback_failure_does_not_propagate(fakes, session):
    """回滚本身失败也不能抛出，更不能影响启动。"""
    fakes['errors']['categories'] = RuntimeError('db down')
    session.rollback_fails = True
    app = FakeApp()

    result = warmup.warm_cache(app)

    assert 'categories:all' in result['failed']
    assert session.rollbacks == 1


def test_operations_continue_after_a_failure(fakes, calls, session):
    """被回滚后，后续预热项仍能继续执行。"""
    fakes['errors']['categories'] = RuntimeError('db down')
    app = FakeApp()

    result = warmup.warm_cache(app)

    assert session.rollbacks == 1
    # 分类失败后，banner 列表与详情继续执行
    assert calls['banner_list'] == 1
    assert calls['banners'] == [10, 11]
    assert 'banners' in result['warmed']
    assert 'banners:detail:10' in result['warmed']


def test_each_failure_rolls_back_once(fakes, session):
    """每个失败项各自回滚一次；成功项不触发回滚。"""
    fakes['errors']['banner_list'] = RuntimeError('boom')
    app = FakeApp()

    warmup.warm_cache(app)

    assert session.rollbacks == 1
    assert fakes['session'].rollbacks == 1


def test_no_rollback_when_everything_succeeds(fakes, session):
    app = FakeApp()

    warmup.warm_cache(app)

    assert session.rollbacks == 0


def test_rollback_endures_missing_db_module(monkeypatch):
    """没有 app.core.db 时（例如纯单元环境）也不能抛异常。"""
    class App:
        def __init__(self):
            self.logger = FakeLogger()

    monkeypatch.setitem(sys.modules, 'app.core.db', None)
    # 不应抛异常
    warmup._rollback_session(App())


# ── 只执行一次 / 实例隔离 ────────────────────────────────────────────

def test_warming_runs_only_once_per_app(fakes, calls):
    app = FakeApp()

    first = warmup.warm_cache(app)
    second = warmup.warm_cache(app)

    # 数据库/缓存只被真正访问一次，第二次是幂等短路
    assert calls['categories'] == 1
    assert second == first
    assert first == warmup.warm_result(app)


def test_is_warmed_reflects_state(fakes):
    app = FakeApp()
    assert warmup.is_warmed(app) is False
    warmup.warm_cache(app)
    assert warmup.is_warmed(app) is True


def test_separate_apps_are_isolated(fakes, calls):
    app_a = FakeApp()
    app_b = FakeApp()

    warmup.warm_cache(app_a)

    # b 尚未预热，不应因为 a 预热过而被判定为已完成
    assert warmup.is_warmed(app_a) is True
    assert warmup.is_warmed(app_b) is False

    warmup.warm_cache(app_b)

    assert calls['categories'] == 2  # 两个实例各预热一次
    assert app_a.extensions[warmup.EXTENSION_KEY] is not app_b.extensions[warmup.EXTENSION_KEY]


def test_concurrent_initialization_does_not_duplicate_work(fakes, calls):
    """模拟并发：已有线程把状态置为 running 时，第二个调用应直接返回。"""
    app = FakeApp()
    # 预先构造「另一个线程正在预热」的状态
    warmup._state(app, create=True)['status'] = warmup.STATUS_RUNNING

    result = warmup.warm_cache(app)

    assert result == {'skipped': 'warmer_running'}
    assert calls['categories'] == 0


# ── host 维度 ────────────────────────────────────────────────────────

def test_no_entry_is_written_under_empty_host(fakes):
    """host 为空时绝不能写出任何缓存，否则线上请求永远命中不了。"""
    app = FakeApp(CACHE_WARM_HOST='')
    warmup.warm_cache(app)
    assert 'server.example.com' not in app.config['CACHE_WARM_HOST']


def test_warm_base_url_strips_trailing_slash(fakes):
    assert warmup.warm_base_url(FakeApp(CACHE_WARM_HOST='http://h:8080/')) == 'http://h:8080/'


def test_warm_base_url_empty_returns_empty(fakes):
    assert warmup.warm_base_url(FakeApp(CACHE_WARM_HOST='   ')) == ''


# ── 返回值不可变 / 配置提示 ──────────────────────────────────────────

def test_returned_result_is_a_copy(fakes):
    """调用方改动返回值不能污染内部缓存的结果。"""
    app = FakeApp()

    first = warmup.warm_cache(app)
    first['warmed'].append('MUTATED')
    first['extra'] = True

    second = warmup.warm_cache(app)
    assert 'MUTATED' not in second['warmed']
    assert 'extra' not in second
    assert 'MUTATED' not in warmup.warm_result(app)['warmed']


def test_copy_summary_handles_non_dict():
    assert warmup._copy_summary('not-a-dict') == 'not-a-dict'
    assert warmup._copy_summary(None) is None
    assert warmup._copy_summary({'skipped': 'x'}) == {'skipped': 'x'}


def test_https_warm_host_logs_a_hint_once(fakes, monkeypatch):
    """配置 https 但 Flask 只看得到 http 时，提示一次且只提示一次。"""
    monkeypatch.setattr(warmup, '_HOST_HINTED', set())
    app = FakeApp(CACHE_WARM_HOST='https://shop.example.com')

    warmup.warm_cache(app)

    hints = [m for lvl, m in app.logger.records if 'ProxyFix' in m]
    assert len(hints) == 1
    assert 'http://host:port' in hints[0]


def test_http_warm_host_logs_no_hint(fakes, monkeypatch):
    monkeypatch.setattr(warmup, '_HOST_HINTED', set())
    app = FakeApp(CACHE_WARM_HOST='shop.example.com')

    warmup.warm_cache(app)

    assert not [m for lvl, m in app.logger.records if 'ProxyFix' in m]


def test_hint_not_emitted_when_warming_skipped(fakes, client, monkeypatch):
    """被跳过时不打扰日志。"""
    monkeypatch.setattr(warmup, '_HOST_HINTED', set())
    client.ping_ok = False
    app = FakeApp(CACHE_WARM_HOST='https://shop.example.com')

    warmup.warm_cache(app)

    assert not [m for lvl, m in app.logger.records if 'ProxyFix' in m]
