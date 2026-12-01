# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2020/6/30.
"""
from app.core.cache import cached_json, make_key, request_host
from app.models.banner import Banner
from app.libs.error_code import BannerException
__author__ = 'Allen7D'


class BannerDao(object):
    @staticmethod
    def get_list(page, size):
        paginator = Banner.query.filter_by() \
            .paginate(page=page, per_page=size, error_out=True)
        paginator.hide('items')
        return {
            'total': paginator.total,
            'current_page': paginator.page,
            'items': paginator.items
        }

    @staticmethod
    def get_banner(id):
        '''按 id 查轮播图(含 items 与 image)；404 不入缓存。

        banner 表没有 active/status 列, 因此这里只按 id 缓存, 不臆造"激活"概念。
        '''
        key = make_key('banners', 'detail', id, host=request_host())
        from app.config.setting import CACHE_TTL_BANNER
        return cached_json(
            key, CACHE_TTL_BANNER,
            lambda: Banner.query.filter_by(id=id).first_or_404(e=BannerException)
        )
