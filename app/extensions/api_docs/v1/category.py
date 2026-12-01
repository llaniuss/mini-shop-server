# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/11/26.
"""
from app.config.setting import CACHE_TTL_CATEGORY
from app.extensions.api_docs.cache_note import cache_note

__author__ = 'Allen7D'

# ── 缓存说明（分类只读接口均已接入 Redis 缓存）───────────────────────

get_all_category_note = cache_note(
    CACHE_TTL_CATEGORY,
    host_specific=True,
    invalidation='分类经 CMS 管理端修改成功后，分类与商品列表缓存会立即失效。',
)

get_category_list_note = cache_note(
    CACHE_TTL_CATEGORY,
    host_specific=True,
    invalidation='分类经 CMS 管理端修改成功后，该分页缓存会立即失效。',
    limitations='缓存按 page、size 与 host 分别保存，不同分页互不共用。',
)

get_category_note = cache_note(
    CACHE_TTL_CATEGORY,
    host_specific=True,
    invalidation='分类经 CMS 管理端修改成功后，该缓存会立即失效。',
    limitations='不存在的 id 返回 404，且不会写入缓存。',
)