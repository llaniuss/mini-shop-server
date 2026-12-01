# _*_ coding: utf-8 _*_
"""
  Swagger 缓存说明文案的统一生成器。

  TTL 一律引用 app.config.setting 中的常量，不在文档里写死数字，
  这样调整缓存寿命后文档不会与实际行为脱节。
"""
from app.config.setting import (
    CACHE_TTL_PRODUCT_LIST,
    CACHE_TTL_PRODUCT_DETAIL,
    CACHE_TTL_CATEGORY,
    CACHE_TTL_BANNER,
    CACHE_TTL_USER,
)

__author__ = 'OpenSpec add-redis-caching'

__all__ = [
    'CACHE_TTL_PRODUCT_LIST', 'CACHE_TTL_PRODUCT_DETAIL', 'CACHE_TTL_CATEGORY',
    'CACHE_TTL_BANNER', 'CACHE_TTL_USER', 'cache_note',
]


def _duration(seconds):
    """把秒数转成便于阅读的中文时长，避免文档里出现 1800 这类原始值。"""
    seconds = int(seconds)
    if seconds % 3600 == 0:
        return '{0} 小时'.format(seconds // 3600)
    if seconds % 60 == 0:
        return '{0} 分钟'.format(seconds // 60)
    return '{0} 秒'.format(seconds)


def cache_note(ttl, host_specific=False, invalidation=None, limitations=None):
    """生成一段缓存说明，用于 Swagger 的接口描述。

    :param ttl: 缓存寿命（秒），应直接传入 setting 中的 CACHE_TTL_* 常量
    :param host_specific: 响应是否包含随 host 变化的图片等 URL
    :param invalidation: 写入成功后缓存如何失效（可选）
    :param limitations: 需要说明的限制/例外（可选）
    """
    parts = ['该响应可能直接由 Redis 缓存返回（缓存 TTL：{0}）。'.format(_duration(ttl))]
    if host_specific:
        parts.append('缓存按请求 host 区分，响应中的图片等 URL 随访问域名不同而变化。')
    if invalidation:
        parts.append(invalidation)
    if limitations:
        parts.append(limitations)
    return ''.join(parts)