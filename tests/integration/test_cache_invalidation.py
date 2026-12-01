# -*- coding: utf-8 -*-
"""
Stage 4 —— 失效行为的集成测试(需要 PostgreSQL + Redis)。

环境不可用时会整体 skip，不会让 CI 因缺少服务而失败。
运行前请确保已 `docker compose up -d db redis` 并设置好 .env。
"""
import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get('SQLALCHEMY_DATABASE_URI'),
    reason='需要 SQLALCHEMY_DATABASE_URI；集成测试在当前环境跳过',
)


def _redis_available():
    try:
        import redis
        url = os.environ.get('REDIS_URL')
        if not url:
            return False
        redis.Redis.from_url(url, socket_connect_timeout=0.2).ping()
        return True
    except Exception:
        return False


@pytest.fixture(scope='module')
def live_app():
    if not _redis_available():
        pytest.skip('需要可用的 Redis')
    from app import create_app
    app = create_app()
    return app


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


def test_read_after_write_reflects_change(live_app, api_client, admin_token):
    """更新用户昵称后，GET /v1/user 应立即返回新值(缓存已失效)。"""
    from app.models.user import User
    from app.core.cache import invalidate_user

    with live_app.app_context():
        user = User.query.filter_by(id=1).first()
        if user is None:
            pytest.skip('缺少测试用户')

    headers = _auth_header(admin_token)
    # 先读一次，建立缓存
    api_client.get('/v1/user', headers=headers)

    new_nick = 'cache-test-{0}'.format(os.getpid())
    api_client.put('/v1/user', headers=headers, json={'nickname': new_nick})

    rv = api_client.get('/v1/user', headers=headers)
    assert rv.status_code == 200
    assert rv.get_json()['data']['nickname'] == new_nick


def test_user_cache_isolated_between_users(live_app):
    """失效某个用户不应影响另一个用户的缓存条目。"""
    from app.core.cache import cache_set, is_available, invalidate_user, cache_get

    if not is_available():
        pytest.skip('Redis 不可用')

    k1 = 'mini-shop:user:1:self:host=h'
    k2 = 'mini-shop:user:2:self:host=h'
    cache_set(k1, {'id': 1})
    cache_set(k2, {'id': 2})

    invalidate_user(1)

    assert cache_get(k1) is None
    assert cache_get(k2) == {'id': 2}


def test_cms_clear_group_leaves_other_groups(live_app, api_client, admin_token):
    from app.core.cache import cache_set, cache_get, flush_data_cache

    flush_data_cache()
    cache_set('mini-shop:banners:detail:1:host=h', {'b': 1})
    cache_set('mini-shop:products:detail:1:host=h', {'p': 1})

    rv = api_client.delete('/cms/cache?group=banners', headers=_auth_header(admin_token))
    assert rv.status_code == 200
    body = rv.get_json()
    assert body['data']['cleared'] == 'banners'
    assert body['data']['removed'] == 1
    assert cache_get('mini-shop:banners:detail:1:host=h') is None
    assert cache_get('mini-shop:products:detail:1:host=h') == {'p': 1}


def test_cms_clear_rejects_unknown_group(api_client, admin_token):
    rv = api_client.delete('/cms/cache?group=nope', headers=_auth_header(admin_token))
    assert rv.status_code == 400
    assert rv.get_json()['error_code'] == 10120


def test_cms_clear_requires_admin(api_client):
    rv = api_client.delete('/cms/cache')
    assert rv.status_code == 401


def test_cms_clear_preserves_metrics(live_app, api_client, admin_token):
    from app.core.cache import cache_set, cache_get

    cache_set('cache:metrics:hits', 7)
    cache_set('mini-shop:products:detail:1:host=h', {})

    api_client.delete('/cms/cache', headers=_auth_header(admin_token))

    assert cache_get('cache:metrics:hits') == 7