# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/11/26.
"""
from app.config.setting import CACHE_TTL_BANNER
from app.extensions.api_docs.cache_note import cache_note

__author__ = 'Allen7D'

# ── 缓存说明（轮播图详情已接入 Redis 缓存）───────────────────────────

get_banner_note = cache_note(
    CACHE_TTL_BANNER,
    host_specific=True,
    invalidation='轮播图或其条目经 CMS 管理端修改成功后，缓存会立即失效。',
    limitations='banner 表没有 active/status 字段，因此按 id 缓存，不做「启用状态」筛选；'
                '不存在的 id 返回 404，且不会写入缓存。',
)