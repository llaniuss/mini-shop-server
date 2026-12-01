# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/11/25.
"""
from app.core.swagger_filed import BodyField
from app.config.setting import CACHE_TTL_USER
from app.extensions.api_docs.cache_note import cache_note

__author__ = 'Allen7D'

email = BodyField(name='email', type='string', description='邮箱', enum=['462870781@qq.com'])
nickname = BodyField(name='nickname', type='string', description='昵称', enum=['Allen7D'])
account = BodyField(name='account', type='string', description='', enum=["999@qq.com"])
password = BodyField(name='password', type='string', description='密码', enum=['123456'])
type = BodyField(name='type', type='integer', description='登录方式', enum=[101])

# ── 缓存说明（仅「查询自身」的响应体走缓存）──────────────────────────

get_user_note = cache_note(
    CACHE_TTL_USER,
    host_specific=True,
    invalidation='本人更新资料、修改密码、更换权限组、换绑/解绑账号、修改地址或注销成功后，'
                 '该用户的缓存会立即失效，且不影响其他用户。',
    limitations='缓存只保存该接口的响应体；Token 校验与权限检查仍然每次请求都查数据库，'
                '不会因为缓存命中而放宽。缓存按用户 id 隔离，绝不跨用户共用。',
)