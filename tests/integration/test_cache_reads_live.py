# -*- coding: utf-8 -*-
"""
Stage 6 —— 真实 PostgreSQL + Redis 下的缓存读取、指标、击穿保护与预热集成测试。

覆盖现有单元测试无法证明的部分：
- 真实 Redis 中确实写入了缓存键，且第二次请求不再查库；
- 指标接口返回的是真实计数；
- Redis 不可用时接口仍然可用(fail-open)；
- 并发下击穿保护只重构一次；
- 预热在真实 host + 真实数据库下写出可被命中的键。

约定：所有直接调用缓存函数的代码都必须在 app context 内；
测试自行清理数据，不依赖执行顺序；绝不使用 FLUSHDB/FLUSHALL。
"""
import threading
import time

import pytest

from tests.integration.cache_helpers import (
    live_services_available, count_statements, count_selects,
)

pytestmark = pytest.mark.skipif(
    not live_services_available(),
    reason='需要真实 PostgreSQL + Redis；集成测试在当前环境跳过',
)

# 测试客户端的 request.host_url
HOST = 'http://localhost'


@pytest.fixture(scope='module')
def live_app():
    from app import create_app
    return create_app()


@pytest.fixture()
def api_client(live_app):
    return live_app.test_client()


def _auth_header(token):
    from tests.utils import authorization
    return {'Authorization': authorization(token)}


@pytest.fixture()
def admin_token(live_app):
    from tests.utils import login
    with live_app.test_client() as c:
        return login(c, 'super@qq.com', '123456')


def _clear(app):
    from app.core.cache import flush_data_cache, reset_metrics
    with app.app_context():
        flush_data_cache()
        reset_metrics()


# ── 缓存命中：真实 Redis + 第二次请求不查库 ──────────────────────────

def test_product_detail_is_served_from_cache(live_app, api_client):
    _clear(live_app)
    path = '/v1/product/1'

    first = api_client.get(path)
    assert first.status_code == 200

    with live_app.app_context():
        from app.core.db import db
        with count_statements(db) as stmts:
            second = api_client.get(path)

    assert second.status_code == 200
    assert second.get_json() == first.get_json()
    # 第二次请求完全不查库
    assert count_selects(stmts) == 0


def test_product_list_is_served_from_cache(live_app, api_client, admin_token):
    _clear(live_app)
    url = '/v1/product/list/by_category?category_id=3&page=1&size=10'
    headers = _auth_header(admin_token)

    first = api_client.get(url, headers=headers)
    assert first.status_code == 200

    with live_app.app_context():
        from app.core.db import db
        with count_statements(db) as stmts:
            second = api_client.get(url, headers=headers)

    assert second.status_code == 200
    assert second.get_json() == first.get_json()
    # 仍需做登录校验，但不应再查 product 表
    assert count_selects(stmts, table='product') == 0


def test_category_listing_is_served_from_cache(live_app, api_client):
    _clear(live_app)

    first = api_client.get('/v1/category/all')
    assert first.status_code == 200

    with live_app.app_context():
        from app.core.db import db
        with count_statements(db) as stmts:
            second = api_client.get('/v1/category/all')

    assert second.get_json() == first.get_json()
    assert count_selects(stmts, table='category') == 0


def test_banner_detail_is_served_from_cache(live_app, api_client):
    _clear(live_app)

    first = api_client.get('/v1/banner/1')
    assert first.status_code == 200

    with live_app.app_context():
        from app.core.db import db
        with count_statements(db) as stmts:
            second = api_client.get('/v1/banner/1')

    assert second.get_json() == first.get_json()
    assert count_selects(stmts, table='banner') == 0


def test_user_payload_hit_increments_metric(live_app, api_client, admin_token):
    """用户负载按 uid 缓存；认证仍查库，但响应体来自缓存(命中数增加)。"""
    from app.core.cache import read_metrics

    _clear(live_app)
    headers = _auth_header(admin_token)

    first = api_client.get('/v1/user', headers=headers)
    assert first.status_code == 200
    second = api_client.get('/v1/user', headers=headers)
    assert second.get_json() == first.get_json()

    with live_app.app_context():
        metrics = read_metrics()
    assert metrics['misses'] >= 1
    assert metrics['hits'] >= 1


# ── 变更失效 ─────────────────────────────────────────────────────────

def test_product_delete_invalidates_detail_and_list(live_app):
    from app.core.db import db
    from app.core.cache import cache_set, cache_get, cache_delete, make_key
    from app.models.product import Product
    from app.dao.product import ProductDao

    with live_app.app_context():
        probe = Product()
        probe.category_id = 3
        probe.name = 'cache-probe'
        probe.price = 100
        probe.stock = 1
        probe.summary = 'probe'
        db.session.add(probe)
        db.session.commit()
        pid = probe.id

    detail = make_key('products', 'detail', pid, host=HOST)
    listing = make_key('products', 'list', 3, page=1, size=10, host=HOST)
    try:
        with live_app.app_context():
            cache_set(detail, {'id': pid})
            cache_set(listing, {'items': [pid]})
            assert cache_get(detail) is not None

            ProductDao.delete_product(pid)

            assert cache_get(detail) is None
            assert cache_get(listing) is None
    finally:
        with live_app.app_context():
            row = Product.query.get(pid)  # 绕过软删除过滤，清理探针数据
            if row is not None:
                row.hard_delete()
            cache_delete(detail, listing)


def test_admin_model_map_invalidates_expected_groups(live_app):
    """分类/轮播图没有真实写入接口，实际失效入口是 admin 钩子的模型映射。"""
    from app.core.cache import cache_set, cache_get, cache_delete, make_key, invalidate_models

    ck = make_key('categories', 'all', host=HOST)
    pk = make_key('products', 'detail', 1, host=HOST)
    bk = make_key('banners', 'detail', 1, host=HOST)
    try:
        with live_app.app_context():
            cache_set(ck, {})
            cache_set(pk, {})
            cache_set(bk, {})

            invalidate_models('category')
            assert cache_get(ck) is None
            assert cache_get(pk) is None
            assert cache_get(bk) == {}

            cache_set(ck, {})
            cache_set(pk, {})
            invalidate_models('banner')
            assert cache_get(bk) is None
    finally:
        with live_app.app_context():
            cache_delete(ck, pk, bk)


# ── 配置暴露与 TTL 真实过期 ─────────────────────────────────────────

def test_create_app_exposes_cache_config(live_app):
    """1.2：create_app() 应把缓存配置暴露到 app.config。"""
    cfg = live_app.config
    assert cfg['REDIS_URL']
    assert 'CACHE_ENABLED' in cfg
    for name in ('CACHE_TTL_PRODUCT_LIST', 'CACHE_TTL_PRODUCT_DETAIL',
                 'CACHE_TTL_CATEGORY', 'CACHE_TTL_BANNER', 'CACHE_TTL_USER'):
        assert isinstance(cfg[name], int) and cfg[name] > 0


def test_ttl_expiry_on_real_redis(live_app):
    """2.1：真实 Redis 下，条目应在 TTL 到期后消失。"""
    import time
    from app.core.cache import cache_set, cache_get, cache_delete, make_key

    key = make_key('products', 'ttl-probe', host=HOST)
    try:
        with live_app.app_context():
            assert cache_set(key, {'v': 1}, ttl=1) is True
            assert cache_get(key) == {'v': 1}
        time.sleep(1.3)
        with live_app.app_context():
            assert cache_get(key) is None
    finally:
        with live_app.app_context():
            cache_delete(key)


def test_two_hosts_get_host_correct_image_urls(live_app):
    """3.6：同一接口在不同 host 下应返回各自 host 的图片 URL。"""
    from app.core.cache import flush_data_cache

    with live_app.app_context():
        flush_data_cache()

    with live_app.test_client() as c:
        a = c.get('/v1/product/1', base_url='http://a.example')
        b = c.get('/v1/product/1', base_url='http://b.example')

    assert a.status_code == b.status_code == 200
    data_a = a.get_json()['data']
    data_b = b.get_json()['data']

    assert data_a['main_image'].startswith('http://a.example')
    assert data_b['main_image'].startswith('http://b.example')
    # 两条 host 维度的 key 互不覆盖
    assert data_a['main_image'] != data_b['main_image']


# ── CMS 统计 ─────────────────────────────────────────────────────────

def test_cms_stats_reports_real_counters(live_app, api_client, admin_token):
    _clear(live_app)

    api_client.get('/v1/category/all')  # miss
    api_client.get('/v1/category/all')  # hit

    rv = api_client.get('/cms/cache/stats', headers=_auth_header(admin_token))
    assert rv.status_code == 200
    data = rv.get_json()['data']

    assert data['available'] is True
    assert data['misses'] >= 1
    assert data['hits'] >= 1
    assert data['total'] == data['hits'] + data['misses']
    assert 0.0 <= data['hit_rate'] <= 1.0
    assert data['hit_rate'] == pytest.approx(data['hits'] / data['total'])


def test_cms_stats_requires_admin(api_client):
    rv = api_client.get('/cms/cache/stats')
    assert rv.status_code == 401


# ── Redis 不可用：fail-open ──────────────────────────────────────────

def test_redis_unavailable_keeps_api_working():
    from app import create_app
    from app.core import cache as cm

    app = create_app()
    # 指向一个没有监听的端口，模拟 Redis 不可用
    app.config['REDIS_URL'] = 'redis://127.0.0.1:6399/0'
    app.config['CACHE_ENABLED'] = True
    cm.reset_client(app)

    with app.test_client() as c:
        product = c.get('/v1/product/1')
        assert product.status_code == 200
        assert product.get_json()['data']['id'] == 1

        categories = c.get('/v1/category/all')
        assert categories.status_code == 200
        assert categories.get_json()['data']

    with app.app_context():
        assert cm.is_available(app) is False


# ── 击穿保护：并发下只重构一次 ───────────────────────────────────────

def test_stampede_protection_single_recompute(live_app):
    from app.core import cache as cm

    key = cm.make_key('products', 'detail', 'stampede-probe', host=HOST)
    with live_app.app_context():
        cm.cache_delete(key)

    workers = 4
    barrier = threading.Barrier(workers)
    calls = []
    results = []

    def producer():
        time.sleep(0.2)  # 让并发的等待方有机会观察到「别的请求正在算」
        calls.append(1)
        return {'v': 1}

    def worker():
        with live_app.app_context():
            barrier.wait(timeout=5)
            results.append(cm.load_with_stampede_guard(key, 60, producer))

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    try:
        assert len(results) == workers
        assert all(r == {'v': 1} for r in results)
        # 关键断言：并发请求下 producer 只执行了一次
        assert calls == [1]
    finally:
        with live_app.app_context():
            cm.cache_delete(key)


# ── 预热：真实 host + 真实数据库 ─────────────────────────────────────

def test_cache_warming_populates_real_host_keys():
    from app import create_app
    from app.core import warmup
    from app.core.cache import cache_get, make_key, flush_data_cache, reset_metrics

    app = create_app()
    app.config['CACHE_WARM_ENABLED'] = True
    app.config['CACHE_WARM_HOST'] = HOST
    app.config['CACHE_WARM_PRODUCT_PAGES'] = 1
    app.config['CACHE_WARM_CATEGORY_LIMIT'] = 2
    app.config['CACHE_WARM_BANNER_LIMIT'] = 1

    with app.app_context():
        flush_data_cache()
        reset_metrics()

    result = warmup.warm_cache(app)

    try:
        assert result.get('host') == HOST + '/'
        assert 'categories:all' in result['warmed']
        assert result['failed'] == []

        with app.app_context():
            warmed = cache_get(make_key('categories', 'all', host=HOST))
            assert warmed, '预热后应能在真实 host 下读到分类缓存'

            # 真实请求使用同一 host，应能直接命中
            with app.test_client() as c:
                rv = c.get('/v1/category/all', base_url=HOST)
                assert rv.status_code == 200
                assert rv.get_json()['data'] == warmed
    finally:
        with app.app_context():
            flush_data_cache()
            reset_metrics()