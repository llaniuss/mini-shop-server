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
)
from app.core.token_auth import auth
from app.core.error import ParameterException
from app.libs.error_code import Success

__author__ = 'Allen7D'

api = Redprint(name='cache', module='缓存管理', api_doc=api_doc, alias='cms_cache')


@api.route('', methods=['DELETE'])
@api.route_meta(auth='清除缓存', module='缓存', mount=False)
@api.doc(auth=True)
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
