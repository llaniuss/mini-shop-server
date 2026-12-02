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
import os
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


def test_theme_relation_change_invalidates_product_cache(live_app):
    """Task 4.2：主题关联商品变更后，商品缓存应被清掉(真实 DB + Redis)。"""
    from app.core.cache import cache_set, cache_get, cache_delete, make_key
    from app.models.theme import Theme
    from app.models.product import Product
    from app.dao.theme import ThemeDao

    with live_app.app_context():
        theme = Theme.query.order_by(Theme.id).first()
        if theme is None:
            pytest.skip('缺少主题数据')
        linked_ids = {p.id for p in theme.products}
        candidate = next((p.id for p in Product.query.all() if p.id not in linked_ids), None)
        if candidate is None:
            pytest.skip('没有可追加的商品')
        theme_id = theme.id

    detail = make_key('products', 'detail', candidate, host=HOST)
    listing = make_key('products', 'list', 3, page=1, size=10, host=HOST)
    appended = False
    try:
        with live_app.app_context():
            cache_set(detail, {'id': candidate})
            cache_set(listing, {'items': [candidate]})
            assert cache_get(detail) is not None

            ThemeDao.append_product(theme_id, candidate)
            appended = True

            assert cache_get(detail) is None
            assert cache_get(listing) is None

            # 再次写入，验证「移除商品」同样会失效
            cache_set(detail, {'id': candidate})
            ThemeDao.delete_product(theme_id, candidate)
            appended = False
            assert cache_get(detail) is None
    finally:
        # 确保不留下脏关联
        if appended:
            with live_app.app_context():
                try:
                    ThemeDao.delete_product(theme_id, candidate)
                except Exception:
                    pass
        with live_app.app_context():
            cache_delete(detail, listing)


def _admin_user_id(live_app, account='super@qq.com'):
    from app.models.identity import Identity
    with live_app.app_context():
        identity = Identity.query.filter_by(identifier=account).first()
        if identity is None:
            pytest.skip('缺少测试账号 {0}'.format(account))
        return identity.user_id


# ── 3.5 认证用户数据缓存 ─────────────────────────────────────────────

def test_auth_user_cache_populated_and_invalidated(live_app, api_client, admin_token):
    from app.core.cache import cache_get, cache_delete, make_key
    from app.models.user import User

    uid = _admin_user_id(live_app)
    key = make_key('user', uid, 'auth')
    headers = _auth_header(admin_token)

    with live_app.app_context():
        cache_delete(key)
        original = User.query.filter_by(id=uid).first()
        original_nickname = original.nickname

    try:
        # 第一次请求把认证用户写入缓存
        assert api_client.get('/v1/user', headers=headers).status_code == 200
        with live_app.app_context():
            cached = cache_get(key)
        assert cached is not None
        assert cached['id'] == uid

        # 更新资料后，该用户的认证缓存应被立即清掉
        new_nick = 'auth-cache-{0}'.format(os.getpid())
        assert api_client.put('/v1/user', headers=headers,
                              json={'nickname': new_nick}).status_code in (200, 201)
        with live_app.app_context():
            assert cache_get(key) is None

        # 再读应拿到新值，并重新填充缓存
        rv = api_client.get('/v1/user', headers=headers)
        assert rv.get_json()['data']['nickname'] == new_nick
        with live_app.app_context():
            assert cache_get(key)['nickname'] == new_nick
    finally:
        with live_app.app_context():
            user = User.query.filter_by(id=uid).first()
            if user is not None:
                user.update(nickname=original_nickname)
            cache_delete(key)


def test_auth_user_cache_expiry_reloads_from_database(live_app, api_client, admin_token):
    from app.core.cache import cache_set, cache_get, cache_expire, cache_delete, make_key

    uid = _admin_user_id(live_app)
    key = make_key('user', uid, 'auth')
    headers = _auth_header(admin_token)

    try:
        with live_app.app_context():
            # 写入一个明显过期的伪造值，再让它在 1 秒后过期
            cache_set(key, {'id': uid, 'nickname': 'STALE-CACHE-VALUE',
                            'auth': 1, 'group_id': None})
            cache_expire(key, 1)
        time.sleep(1.3)
        with live_app.app_context():
            assert cache_get(key) is None

        # 过期后请求应回到数据库加载，而不是返回伪造值
        rv = api_client.get('/v1/user', headers=headers)
        assert rv.status_code == 200
        assert rv.get_json()['data']['nickname'] != 'STALE-CACHE-VALUE'
    finally:
        with live_app.app_context():
            cache_delete(key)


# ── 3.7 热门商品 ─────────────────────────────────────────────────────

def test_hot_products_endpoint_is_cached(live_app, api_client):
    from app.core.db import db

    _clear(live_app)

    first = api_client.get('/v1/product/hot?count=5')
    assert first.status_code == 200
    items = first.get_json()['data']['items']
    assert isinstance(items, list) and len(items) <= 5

    with live_app.app_context():
        with count_statements(db) as stmts:
            second = api_client.get('/v1/product/hot?count=5')

    assert second.status_code == 200
    assert second.get_json() == first.get_json()
    # 第二次完全由缓存提供，不再查 product 表
    assert count_selects(stmts, table='product') == 0


def test_hot_products_falls_back_to_recent_when_no_paid_orders(live_app):
    """种子数据没有已支付订单，热门榜单应回退为最近商品。"""
    from app.dao.product import ProductDao

    with live_app.app_context():
        result = ProductDao._query_hot_products(5)
        recent = ProductDao.get_most_recent(5)
    assert [p.id for p in result['items']] == [p.id for p in recent['items']]


def test_paid_order_promotes_product_into_hot_set(live_app):
    """创建一笔已支付订单后，其商品应进入热门集合(按销量排序)。"""
    from app.core.db import db
    from app.core.cache import invalidate_products
    from app.models.order import Order
    from app.models.m2m import Order2Product
    from app.dao.product import ProductDao
    from app.libs.enums import OrderStatusEnum

    probe_product_id = 5
    order_id = None
    try:
        with live_app.app_context():
            order = Order()
            order.order_no = 'cache-hot-{0}'.format(os.getpid())
            order.user_id = 1
            order.order_status = OrderStatusEnum.PAID.value
            order.total_count = 1000
            order.total_price = 1.0
            db.session.add(order)
            db.session.commit()
            order_id = order.id

            db.session.add(Order2Product(order_id=order_id,
                                         product_id=probe_product_id,
                                         count=1000))
            db.session.commit()

            hot_ids = ProductDao.get_hot_product_ids(limit=5)
            assert hot_ids, '已支付订单应产生热门商品'
            assert hot_ids[0] == probe_product_id

            hot = ProductDao._query_hot_products(5)
            assert [p.id for p in hot['items']][0] == probe_product_id
    finally:
        with live_app.app_context():
            if order_id is not None:
                for line in Order2Product.query.filter_by(order_id=order_id).all():
                    db.session.delete(line)
                order = Order.query.get(order_id)
                if order is not None:
                    order.hard_delete()
                db.session.commit()
            invalidate_products()


# ── 4.2 / 6.4 商品更新与 Flask-Admin 失效 ────────────────────────────

def test_product_update_via_api_invalidates_and_returns_fresh(live_app, api_client, admin_token):
    from app.core.cache import cache_get, cache_delete, make_key
    from app.models.product import Product

    with live_app.app_context():
        product = Product.query.get(1)
        if product is None:
            pytest.skip('缺少商品数据')
        original_name = product.name

    detail = make_key('products', 'detail', 1, host=HOST)
    headers = _auth_header(admin_token)
    new_name = 'api-update-{0}'.format(os.getpid())
    try:
        # 先建立缓存
        assert api_client.get('/v1/product/1').status_code == 200
        with live_app.app_context():
            assert cache_get(detail) is not None

        rv = api_client.put('/v1/product/1', headers=headers, json={'name': new_name})
        assert rv.status_code in (200, 201)

        with live_app.app_context():
            assert cache_get(detail) is None

        fresh = api_client.get('/v1/product/1')
        assert fresh.get_json()['data']['name'] == new_name
    finally:
        with live_app.app_context():
            product = Product.query.get(1)
            if product is not None:
                product.update(name=original_name)
            cache_delete(detail)


def test_admin_model_view_edit_invalidates_product_cache(live_app, api_client):
    """6.4：通过 Flask-Admin 的 ModelView 钩子修改商品后，缓存应失效。"""
    from app.core.cache import cache_get, cache_delete, make_key
    from app.core.db import db
    from app.models.product import Product
    from app.extensions.orm_admin.model_views.product import ProductView

    with live_app.app_context():
        product = Product.query.get(1)
        if product is None:
            pytest.skip('缺少商品数据')
        original_name = product.name

    detail = make_key('products', 'detail', 1, host=HOST)
    new_name = 'admin-edit-{0}'.format(os.getpid())
    try:
        assert api_client.get('/v1/product/1').status_code == 200
        with live_app.app_context():
            assert cache_get(detail) is not None

            view = ProductView(Product, db.session)
            product = Product.query.get(1)
            product.update(name=new_name)  # 模拟管理端保存并提交
            view.after_model_change(form=None, model=product, is_created=False)

            # 钩子应清掉商品缓存
            assert cache_get(detail) is None

        fresh = api_client.get('/v1/product/1')
        assert fresh.get_json()['data']['name'] == new_name
    finally:
        with live_app.app_context():
            product = Product.query.get(1)
            if product is not None:
                product.update(name=original_name)
            cache_delete(detail)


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