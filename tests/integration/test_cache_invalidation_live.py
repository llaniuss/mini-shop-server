# -*- coding: utf-8 -*-
"""
Stage 4 —— 失效行为的集成测试(需要 PostgreSQL + Redis)。

环境不可用时会整体 skip，不会让 CI 因缺少服务而失败。
运行前请确保已 `docker compose up -d db redis` 并设置好
SQLALCHEMY_DATABASE_URI / REDIS_URL。

注意：直接调用 cache_set / cache_get 必须在一个 app context 内，
否则缓存模块无法解析应用，会安全地退化为 no-op（测试会误判为「缓存没生效」）。
"""
import os

import pytest

from tests.integration.cache_helpers import live_services_available

pytestmark = pytest.mark.skipif(
    not live_services_available(),
    reason='需要真实 PostgreSQL + Redis；集成测试在当前环境跳过',
)


@pytest.fixture(scope='module')
def live_app():
    from app import create_app
    return create_app()


@pytest.fixture()
def api_client(live_app):
    return live_app.test_client()


@pytest.fixture()
def ctx(live_app):
    with live_app.app_context():
        yield live_app


def _auth_header(token):
    from tests.utils import authorization
    return {'Authorization': authorization(token)}


@pytest.fixture()
def admin_token(live_app):
    from tests.utils import login
    with live_app.test_client() as c:
        return login(c, 'super@qq.com', '123456')


def test_read_after_write_reflects_change(live_app, api_client, admin_token):
    """更新用户昵称后，GET /v1/user 应立即返回新值(缓存已失效)。"""
    from app.models.user import User
    from app.core.cache import invalidate_user

    with live_app.app_context():
        user = User.query.filter_by(id=1).first()
        if user is None:
            pytest.skip('缺少测试用户')
        original_nickname = user.nickname

    headers = _auth_header(admin_token)
    new_nick = 'cache-test-{0}'.format(os.getpid())
    try:
        # 先读一次，建立缓存
        first = api_client.get('/v1/user', headers=headers)
        assert first.status_code == 200

        updated = api_client.put('/v1/user', headers=headers, json={'nickname': new_nick})
        # 本项目 Success(error_code=1) 返回 201 Created
        assert updated.status_code in (200, 201)

        rv = api_client.get('/v1/user', headers=headers)
        assert rv.status_code == 200
        assert rv.get_json()['data']['nickname'] == new_nick
    finally:
        # 还原数据，保证测试可重复且不依赖执行顺序
        with live_app.app_context():
            user = User.query.filter_by(id=1).first()
            if user is not None:
                user.update(nickname=original_nickname)
            invalidate_user(1)


def test_user_cache_isolated_between_users(live_app):
    """失效某个用户不应影响另一个用户的缓存条目。"""
    from app.core.cache import cache_set, cache_get, cache_delete, invalidate_user

    k1 = 'mini-shop:user:1:self:host=h'
    k2 = 'mini-shop:user:2:self:host=h'
    with live_app.app_context():
        cache_set(k1, {'id': 1})
        cache_set(k2, {'id': 2})
        try:
            invalidate_user(1)

            assert cache_get(k1) is None
            assert cache_get(k2) == {'id': 2}
        finally:
            cache_delete(k1, k2)


def test_cms_clear_group_leaves_other_groups(live_app, api_client, admin_token):
    from app.core.cache import cache_set, cache_get, cache_delete, flush_data_cache

    banners_key = 'mini-shop:banners:detail:1:host=h'
    products_key = 'mini-shop:products:detail:1:host=h'
    with live_app.app_context():
        flush_data_cache()
        cache_set(banners_key, {'b': 1})
        cache_set(products_key, {'p': 1})

    rv = api_client.delete('/cms/cache?group=banners', headers=_auth_header(admin_token))
    assert rv.status_code == 200
    body = rv.get_json()
    assert body['data']['cleared'] == 'banners'
    assert body['data']['removed'] == 1

    with live_app.app_context():
        assert cache_get(banners_key) is None
        assert cache_get(products_key) == {'p': 1}
        cache_delete(products_key)


def test_cms_clear_rejects_unknown_group(api_client, admin_token):
    rv = api_client.delete('/cms/cache?group=nope', headers=_auth_header(admin_token))
    assert rv.status_code == 400
    assert rv.get_json()['error_code'] == 10120


def test_cms_clear_requires_admin(api_client):
    rv = api_client.delete('/cms/cache')
    assert rv.status_code == 401


def test_cms_clear_preserves_metrics(live_app, api_client, admin_token):
    """清数据缓存只删业务数据，指标命名空间必须保留。"""
    from app.core.cache import (
        cache_set, cache_get, cache_delete, flush_data_cache,
        metrics_key, METRIC_HITS,
    )

    hits_key = metrics_key(METRIC_HITS)
    data_key = 'mini-shop:products:detail:1:host=h'
    with live_app.app_context():
        flush_data_cache()
        cache_set(hits_key, 7)
        cache_set(data_key, {})

    rv = api_client.delete('/cms/cache', headers=_auth_header(admin_token))
    assert rv.status_code == 200

    with live_app.app_context():
        try:
            assert cache_get(hits_key) == 7
            assert cache_get(data_key) is None
        finally:
            cache_delete(hits_key, data_key)


def test_group_invalidation_preserves_metrics(live_app):
    from app.core.cache import (
        cache_set, cache_get, cache_delete, invalidate_group,
        metrics_key, METRIC_HITS, METRIC_MISSES,
    )

    hits_key = metrics_key(METRIC_HITS)
    misses_key = metrics_key(METRIC_MISSES)
    with live_app.app_context():
        cache_set(hits_key, 3)
        cache_set(misses_key, 4)
        cache_set('mini-shop:products:detail:1:host=h', {})
        try:
            invalidate_group('products')

            assert cache_get(hits_key) == 3
            assert cache_get(misses_key) == 4
            assert cache_get('mini-shop:products:detail:1:host=h') is None
        finally:
            cache_delete(hits_key, misses_key)


def test_reset_metrics_keeps_cached_data(live_app, api_client, admin_token):
    """重置指标只清计数，不删已缓存的数据。"""
    from app.core.cache import (
        cache_set, cache_get, cache_delete, reset_metrics,
        metrics_key, METRIC_HITS,
    )

    hits_key = metrics_key(METRIC_HITS)
    data_key = 'mini-shop:categories:all:host=h'
    with live_app.app_context():
        cache_set(hits_key, 5)
        cache_set(data_key, {'items': []})

    rv = api_client.delete('/cms/cache/metrics', headers=_auth_header(admin_token))
    assert rv.status_code == 200
    assert rv.get_json()['data']['reset'] is True

    with live_app.app_context():
        try:
            assert cache_get(data_key) == {'items': []}
            assert cache_get(hits_key) in (None, 0)
        finally:
            cache_delete(hits_key, data_key)
            reset_metrics()