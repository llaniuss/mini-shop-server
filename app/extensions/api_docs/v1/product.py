# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/12/4.
"""
from app.core.swagger_filed import IntegerQueryFiled
from app.config.setting import (
    CACHE_TTL_PRODUCT_DETAIL, CACHE_TTL_PRODUCT_LIST, CACHE_TTL_HOT_PRODUCT,
)
from app.extensions.api_docs.cache_note import cache_note

__author__ = 'Allen7D'

count = IntegerQueryFiled(
    name='count', description='商品数', enum=[1, 2, 3, 4, 5, 10, 15], default=1
)

# ── 缓存说明（仅用于已接入 Redis 缓存的接口）─────────────────────────

get_product_note = cache_note(
    CACHE_TTL_PRODUCT_DETAIL,
    host_specific=True,
    invalidation='商品删除、图片排序或在 CMS 管理端修改成功后，相关缓存会立即失效。',
    limitations='不存在的 id 返回 404，且不会写入缓存。',
)

get_list_by_category_note = cache_note(
    CACHE_TTL_PRODUCT_LIST,
    host_specific=True,
    invalidation='商品或分类变更成功后，商品列表缓存会立即失效。',
    limitations='该接口需要登录：缓存只影响响应体，登录校验仍会在每次请求时执行，'
                '不会因为缓存命中而被跳过。',
)

get_all_by_category_note = cache_note(
    CACHE_TTL_PRODUCT_LIST,
    host_specific=True,
    invalidation='商品或分类变更成功后，该缓存会立即失效。',
)

get_hot_products_note = cache_note(
    CACHE_TTL_HOT_PRODUCT,
    host_specific=True,
    invalidation='商品或分类变更成功后，热门榜单缓存会立即失效。',
    limitations='热门榜单按已支付/已发货订单的销量汇总得出；当没有任何符合条件的订单时，'
                '回退为最近上架的商品列表。榜单使用更长的缓存 TTL。',
)