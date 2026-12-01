# _*_ coding: utf-8 _*_
"""
  类别(分类)数据访问层。

  原先这三个查询直接写在 app/api/v1/category.py 里；抽到 DAO 后
  缓存与后续的失效逻辑都能落在同一层。
"""
from app.core.cache import cached_json, make_key, request_host
from app.models.category import Category

__author__ = 'Allen7D'


class CategoryDao():
    @staticmethod
    def get_all():
        '''所有类别(不分页)。

        category 表没有 parent_id, 不存在层级结构, 这里缓存的是扁平列表。
        '''
        key = make_key('categories', 'all', host=request_host())
        from app.config.setting import CACHE_TTL_CATEGORY
        return cached_json(
            key, CACHE_TTL_CATEGORY,
            lambda: Category.query.all()
        )

    @staticmethod
    def get_list(page, size):
        '''类别分页列表。'''
        key = make_key('categories', 'list', page=page, size=size, host=request_host())
        from app.config.setting import CACHE_TTL_CATEGORY
        return cached_json(
            key, CACHE_TTL_CATEGORY,
            lambda: CategoryDao._query_list(page, size)
        )

    @staticmethod
    def _query_list(page, size):
        paginator = Category.query.filter_by().paginate(page=page, per_page=size, error_out=False)
        return {
            'total': paginator.total,
            'current_page': paginator.page,
            'items': paginator.items
        }

    @staticmethod
    def get_category(id):
        '''单个类别；404 不入缓存。'''
        key = make_key('categories', 'detail', id, host=request_host())
        from app.config.setting import CACHE_TTL_CATEGORY
        return cached_json(
            key, CACHE_TTL_CATEGORY,
            lambda: Category.get_or_404(id=id)
        )
