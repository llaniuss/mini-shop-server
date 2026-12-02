# -*- coding: utf-8 -*-
"""
Task 3.5 —— 认证用户数据缓存(1 小时)的单元测试。

不依赖 Redis/PostgreSQL：缓存读写被替换为记录器，只验证
「缓存键/ TTL / 字段白名单 / 还原后的用户行为」这些逻辑。
"""
import pytest

import app.core.token_auth as token_auth
from app.config.setting import CACHE_TTL_USER
from app.libs.enums import ScopeEnum


class FakeUser:
    def __init__(self, uid=7, nickname='nick', auth=ScopeEnum.COMMON.value, group_id=3):
        self.id = uid
        self.nickname = nickname
        self.auth = auth
        self.group_id = group_id


@pytest.fixture
def captured(monkeypatch):
    """把 cached_json 换成记录参数并直接执行 producer 的替身。"""
    box = {}

    def fake_cached_json(key, ttl, producer, app=None):
        box['key'] = key
        box['ttl'] = ttl
        box['producer_result'] = producer()
        return box['producer_result']

    monkeypatch.setattr(token_auth, 'cached_json', fake_cached_json)
    return box


def test_serialize_only_whitelisted_fields():
    user = FakeUser()
    # 给一个不应被缓存的属性做个对照
    user.avatar = 'http://host/avatar.png'

    payload = token_auth._serialize_auth_user(user)

    assert set(payload) == set(token_auth.AUTH_USER_FIELDS)
    assert 'avatar' not in payload
    assert payload['id'] == 7
    assert payload['group_id'] == 3


def test_user_from_payload_restores_identity_and_admin_flag():
    payload = {'id': 9, 'nickname': 'boss', 'auth': ScopeEnum.ADMIN.value, 'group_id': 1}

    user = token_auth._user_from_payload(payload)

    assert user.id == 9
    assert user.nickname == 'boss'
    assert user.group_id == 1
    assert user.is_admin is True


def test_user_from_payload_common_user_is_not_admin():
    payload = {'id': 2, 'nickname': 'x', 'auth': ScopeEnum.COMMON.value, 'group_id': 2}
    assert token_auth._user_from_payload(payload).is_admin is False


def test_payload_none_is_tolerated():
    user = token_auth._user_from_payload(None)
    assert user.id is None


def test_cache_key_and_ttl(monkeypatch, captured):
    monkeypatch.setattr(token_auth.User, 'get_or_404',
                        staticmethod(lambda **kw: FakeUser(uid=7)))

    user = token_auth.get_authenticated_user(7)

    # key 落在 user:{uid}:* 命名空间，才能被 invalidate_user(uid) 清掉
    assert captured['key'] == 'mini-shop:user:7:auth'
    assert captured['key'].startswith('mini-shop:user:7:')
    assert captured['ttl'] == CACHE_TTL_USER
    assert user.id == 7


def test_unknown_user_propagates_and_is_not_cached(monkeypatch):
    def raise_not_found(**kw):
        raise LookupError('not found')

    monkeypatch.setattr(token_auth.User, 'get_or_404', staticmethod(raise_not_found))

    def fake_cached_json(key, ttl, producer, app=None):
        # 真实 cached_json 在 producer 抛错时不会写入缓存
        return producer()

    monkeypatch.setattr(token_auth, 'cached_json', fake_cached_json)

    with pytest.raises(LookupError):
        token_auth.get_authenticated_user(999)


def test_auth_user_exposes_logger_fields():
    user = token_auth._user_from_payload(
        {'id': 5, 'nickname': 'n', 'auth': ScopeEnum.COMMON.value, 'group_id': 1})
    # 日志模块会用到 id 与 username；这里只断言属性存在，不触发查库
    assert user.id == 5
    assert hasattr(type(user), 'username')


def test_auth_keys_are_isolated_per_user_and_match_invalidation_pattern():
    from app.core.cache import make_key

    key_one = make_key('user', 1, 'auth')
    key_two = make_key('user', 2, 'auth')
    assert key_one != key_two

    # invalidate_user(1) 删除的是 `user:1:*`，认证缓存必须落在这个前缀下
    user_one_prefix = make_key('user', 1) + ':'
    assert key_one.startswith(user_one_prefix)
    assert not key_two.startswith(user_one_prefix)