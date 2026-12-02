# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/6/13.
"""
from collections import namedtuple
from functools import wraps

from flask import current_app, g, request
from flask_httpauth import HTTPBasicAuth as _HTTPBasicAuth
from itsdangerous import URLSafeTimedSerializer \
    as Serializer, BadSignature, SignatureExpired

from app.models.user import User
from app.libs.error_code import AuthFailed
from app.libs.enums import ClientTypeEnum, ScopeEnum
from app.core.auth import is_in_auth_scope
from app.core.cache import cached_json, make_key
from app.config.setting import CACHE_TTL_USER

__author__ = 'Allen7D'

'''
    「auth实例」被其他api蓝图调用时，已经用verify_password实现了自定义「verify_password_callback」方法
    HTTPBasicAuth自定义的方法包括：
      1. hash_password_callback
      2. verify_password_callback
      3. auth_error_callback
    其中，由于装饰器注入自定义的方法，所以会使用if判断后才执行
    如下
        if self.verify_password_callback:
            return self.verify_password_callback(username, client_password)
      
    因此，@auth.login_required作为授权解析，就能自动用上verify_password方法
'''


class HTTPBasicAuth(_HTTPBasicAuth):
    def __init__(self, scheme=None, realm=None):
        super(HTTPBasicAuth, self).__init__(scheme, realm)
        self.hash_password(None)
        self.verify_password(None)

    def admin_required(self, f):
        f.__doc__ = '👑' + f.__doc__

        @wraps(f)
        def decorated(*args, **kwargs):
            auth = request.authorization
            if request.method != 'OPTIONS':
                [username, client_password] = [auth.username, auth.password] \
                    if auth else ['', '']
                if self.verify_admin_callback:
                    self.verify_admin_callback(username, client_password)
            return f(*args, **kwargs)

        return decorated

    def verify_admin(self, f):
        self.verify_admin_callback = f
        return f

    def group_required(self, f):
        f.__doc__ = '🔰' + f.__doc__

        @wraps(f)
        def decorated(*args, **kwargs):
            auth = request.authorization
            if request.method != 'OPTIONS':
                [username, client_password] = [auth.username, auth.password] \
                    if auth else ['', '']
                if self.verify_group_callback:
                    self.verify_group_callback(username, client_password)
            return f(*args, **kwargs)

        return decorated

    def verify_group(self, f):
        self.verify_group_callback = f
        return f


auth = HTTPBasicAuth()
UserTuple = namedtuple('User', ['uid', 'ac_type', 'scope'])

# 认证时只需要这几个字段：id 用于定位、auth 用于 is_admin、group_id 用于权限组、
# nickname 仅用于日志展示。刻意不缓存 avatar 等含 host 的图片 URL。
AUTH_USER_FIELDS = ('id', 'nickname', 'auth', 'group_id')


class AuthUser(object):
    """认证流程使用的轻量用户对象。

    只暴露认证/日志实际用到的属性，避免把 ORM 实例(以及 session、懒加载)
    带入缓存路径。字段语义与 User 保持一致：
    - is_admin 等价于 User.is_admin
    - username 仍按 id 从 identity 表读取(仅日志等少数路径会用到)
    """

    __slots__ = AUTH_USER_FIELDS

    def __init__(self, payload=None):
        payload = payload or {}
        for field in AUTH_USER_FIELDS:
            setattr(self, field, payload.get(field))

    @property
    def is_admin(self):
        if self.auth is None:
            return False
        return ScopeEnum(self.auth) == ScopeEnum.ADMIN

    @property
    def username(self):
        from app.models.identity import Identity
        identity = Identity.get(user_id=self.id, type=ClientTypeEnum.USERNAME.value)
        return identity.identifier if identity else None


def _serialize_auth_user(user):
    """把用户对象压成可缓存的纯数据（不含 ORM 实例、不含 request 相关的 URL）。"""
    return {field: getattr(user, field, None) for field in AUTH_USER_FIELDS}


def _user_from_payload(payload):
    """由缓存数据还原认证用户对象。"""
    return AuthUser(payload)


def get_authenticated_user(uid):
    """按用户 id 取认证用户，命中缓存则不再查库（TTL = CACHE_TTL_USER）。

    key 形如 `mini-shop:user:{uid}:auth`，落在 `user:{uid}:*` 命名空间下，
    因此 UserDao 的资料/密码/权限组/删除、Address/Identity 的变更以及 CMS 管理端
    的用户修改都会通过 invalidate_user(uid) 立即失效，且不影响其他用户。
    不存在的用户仍走 404，且不会写入缓存。
    """
    key = make_key('user', uid, 'auth')
    payload = cached_json(key, CACHE_TTL_USER,
                          lambda: _serialize_auth_user(User.get_or_404(id=uid)))
    return _user_from_payload(payload)


##### 超级管理员的API校验 #####
@auth.verify_admin
def verify_admin(token, password):
    (uid, ac_type, scope) = decrypt_token(token)
    current_user = get_authenticated_user(uid)
    if not current_user.is_admin:
        raise AuthFailed(msg='该接口为超级管理员权限操作')
    g.user = current_user  # UserTuple(uid, ac_type, scope)


##### CMS授权的管理员的API校验 #####
@auth.verify_group
def verify_group(token, password):
    (uid, ac_type, scope) = decrypt_token(token)
    current_user = get_authenticated_user(uid)
    group_id = current_user.group_id
    # 非admin用户，先进行校验
    if not current_user.is_admin:
        if group_id is None:
            raise AuthFailed(msg='您还不属于任何权限组，请联系系统管理员获得权限')
        allowed = is_in_auth_scope(group_id, request.endpoint)
        if not allowed:
            raise AuthFailed(msg='权限不够，请联系系统管理员获得权限')

    g.user = current_user  # UserTuple(uid, ac_type, scope)


##### 普通用户的API校验 #####
@auth.verify_password
def verify_password(token, password):
    user_info = verify_auth_token(token)
    if not user_info:
        return False
    g.user = get_authenticated_user(user_info.uid)  # 用「g.user」来记录登录的状态；g只能用于一次请求
    return True


def verify_auth_token(token):
    # 经过token的解析(包含校验层)
    (uid, ac_type, scope) = decrypt_token(token)
    return UserTuple(uid, ac_type, scope)


def decrypt_token(token):
    '''
    解析(包含校验层)Token成 UserTuple(uid, ac_type, scope)
    :param token:
    :return:
    '''
    s = Serializer(current_app.config['SECRET_KEY'])
    try:
        data = s.loads(token, max_age=7200)  # token在请求头，设置最大有效期
    except BadSignature:
        raise AuthFailed(msg='token 无效', error_code=1002)
    except SignatureExpired:
        raise AuthFailed(msg='token 过期', error_code=1003)
    uid = data['uid']  # 用户ID
    ac_type = data['type']  # 登录方式
    scope = data['scope']  # 权限
    return UserTuple(uid, ac_type, scope)


def generate_auth_token(uid, ac_type, scope=None, expiration=7200):
    '''生成令牌'''
    s = Serializer(current_app.config['SECRET_KEY'])
    token = s.dumps({
        'uid': uid,
        'type': ac_type,
        'scope': scope
    })
    return {'token': token}
