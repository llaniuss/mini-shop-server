# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2019/1/21.

  兼容层：历史上这里用 cachelib.SimpleCache 做进程内缓存，现已统一委托给
  app/core/cache.py 的 Redis 实现。保留原有的 cached(timeout, key) 接口与
  key 语义（key.format(request.path, query+body 后缀)），避免外部调用方失效。
"""
from functools import wraps

from flask import request

from app.core.cache import cache_get, cache_lookup, cache_set

__author__ = 'Allen7D'

__all__ = ['cached', 'cache', 'build_legacy_key']


class _LegacyCacheShim(object):
    """兼容 `from app.libs.limiter import cache`。

    旧代码主要在模块内部使用它；这里保留一个可调用对象，避免导入失败。
    真正的读写请使用 app.core.cache 的公开函数。
    """

    def get(self, key):  # noqa: D102 - 兼容旧签名
        return cache_get(key)

    def set(self, key, value, timeout=0):  # noqa: D102 - 兼容旧签名
        return cache_set(key, value, ttl=timeout or None)

    def delete(self, key):  # noqa: D102 - 兼容旧签名
        from app.core.cache import cache_delete
        return bool(cache_delete(key))


cache = _LegacyCacheShim()


def build_legacy_key(key, path, query_args=None, body_args=None):
    """复刻历史实现拼 key 的方式。

    旧实现：suffix 由 query 参数再合并 JSON body 后，按插入顺序拼成 '&k=v'，
    最后执行 key.format(request.path, suffix)。
    """
    query_args = dict(query_args or {})
    body_args = dict(body_args or {})
    req_args = {**query_args, **body_args}
    suffix = ''
    for (k, v) in req_args.items():
        suffix = suffix + '&{}={}'.format(k, v)
    return key.format(path, suffix)


def cached(timeout=5 * 60, key='cached_{}_{}'):
    '''
    :param timeout: 缓存的秒数
    :param key: 缓存的key的格式
    :return:
    '''

    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            # 保持旧语义：key 来自 request.path 与请求参数，而不是函数实参
            cache_key = build_legacy_key(
                key,
                request.path,
                request.args.to_dict(),
                request.get_json(silent=True) or {},
            )
            found, value = cache_lookup(cache_key)
            if not found:
                value = f(*args, **kwargs)
                cache_set(cache_key, value, ttl=timeout)
            return value

        return decorated_function

    return decorator
