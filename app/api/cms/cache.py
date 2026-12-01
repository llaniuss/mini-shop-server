# _*_ coding: utf-8 _*_
"""
  缓存管理接口(管理员专用)。

  仅做两件事：查看可清除的分组 / 按分组或全量清除数据缓存。
  指标命名空间 cache:metrics:* 不在 DATA_PREFIXES 中，因此永远不会被清除。
"""
from flask import request

from app.extensions.api_docs.redprint import Redprint
from app.extensions.api_docs.cms import cache as api_doc
from app.core.cache import (
    DATA_PREFIXES,
    flush_data_cache,
    invalidate_group,
    is_available,
    read_metrics,
    reset_metrics,
)
from app.core.token_auth import auth
from app.core.error import ParameterException
from app.libs.error_code import Success

__author__ = 'Allen7D'

api = Redprint(name='cache', module='缓存管理', api_doc=api_doc, alias='cms_cache')


@api.route('', methods=['DELETE'])
@api.route_meta(auth='清除缓存', module='缓存', mount=False)
@api.doc(auth=True, description=api_doc.clear_cache_note)
@auth.admin_required
def clear_cache():
    '''清除缓存(可按分组)，指标命名空间不受影响

    查询参数 group 可选，取值见 GET /cms/cache/groups；
    省略时清除全部数据缓存。
    '''
    group = request.args.get('group')

    if not is_available():
        # Redis 不可用时如实告知，但绝不返回 500：此时也没有缓存可清
        return Success({
            'cleared': group or 'all',
            'removed': 0,
            'cache_available': False,
            'msg': 'Redis 不可用，未执行清除'
        })

    if group:
        if group not in DATA_PREFIXES:
            raise ParameterException(
                msg='未知的缓存分组: {0}'.format(group),
            )
        removed = invalidate_group(group)
        cleared = group
    else:
        removed = flush_data_cache()
        cleared = 'all'

    return Success({
        'cleared': cleared,
        'removed': removed,
        'cache_available': True,
    })


@api.route('/groups', methods=['GET'])
@api.route_meta(auth='查询缓存分组', module='缓存', mount=False)
@api.doc(auth=True)
@auth.admin_required
def list_cache_groups():
    '''列出可清除的缓存分组'''
    return Success({
        'groups': sorted(DATA_PREFIXES.keys()),
        'cache_available': is_available(),
    })


@api.route('/stats', methods=['GET'])
@api.route_meta(auth='查询缓存统计', module='缓存', mount=False)
@api.doc(auth=True, description=api_doc.cache_stats_note)
@auth.admin_required
def cache_stats():
    '''缓存统计：命中/未命中/命中率/Redis 可用性

    Redis 不可用时正常返回 200，指标为 null（不伪造 0），
    避免与「从未发生过查询」混淆。
    只返回聚合数字，不暴露任何缓存内容、key 或连接信息。
    '''
    # 以真实读取结果为准：读到指标即说明 Redis 可用，避免「未知状态」误报不可用
    metrics = read_metrics()

    if metrics is None:
        return Success({
            'available': False,
            'hits': None,
            'misses': None,
            'total': None,
            'hit_rate': None,
        })

    return Success({
        'available': True,
        'hits': metrics['hits'],
        'misses': metrics['misses'],
        'total': metrics['total'],
        'hit_rate': metrics['hit_rate'],
    })


@api.route('/metrics', methods=['DELETE'])
@api.route_meta(auth='重置缓存指标', module='缓存', mount=False)
@api.doc(auth=True, description=api_doc.clear_cache_metrics_note)
@auth.admin_required
def clear_cache_metrics():
    '''重置命中/未命中计数（与清缓存相互独立）

    普通清缓存(DELETE /cms/cache)不会重置指标；只有本接口会。
    '''
    if not is_available():
        return Success({
            'reset': False,
            'removed': 0,
            'cache_available': False,
            'msg': 'Redis 不可用，未重置指标',
        })

    return Success({
        'reset': True,
        'removed': reset_metrics(),
        'cache_available': True,
    })
