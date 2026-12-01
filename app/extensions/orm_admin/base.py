# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2020/3/3.
"""
from flask_admin.contrib.sqla import ModelView as _ModelView
from sqlalchemy import func

from app.core.cache import invalidate_group, invalidate_models, invalidate_user

__author__ = 'Allen7D'

# 模型名(小写) -> 需要失效的资源分组（对应 invalidate_models 的键）。
MODEL_GROUP_MAP = {
    'product': ('product',),
    'category': ('category',),
    'banner': ('banner',),
    'banneritem': ('banner',),
}

# 按 owner uid 精确失效的模型，避免 CMS 修改某用户时误清其他用户缓存。
USER_PAYLOAD_OWNER_ATTR = {
    'user': 'id',
    'address': 'user_id',
}


class ModelView(_ModelView):
    column_exclude_list = ['create_time', 'update_time', 'delete_time']  # 隐藏字段
    page_size = 10  # 分页
    column_display_pk = True  # 是否显示主键
    can_create = True  # 可新增, 默认True
    can_edit = True  # 可修改, 默认True
    can_delete = True  # 可删除, 默认True

    def __add__(self, other):
        self.column_exclude_list = list(set(self.column_exclude_list + other.column_exclude_list))
        return self

    # 对于查询，进行条件过滤
    def get_query(self):
        if hasattr(self.model, 'delete_time'):
            return self.session.query(self.model).filter(self.model.delete_time == None)
        return super(ModelView, self).get_query()

    # 对于查询统计，进行条件过滤
    def get_count_query(self):
        if hasattr(self.model, 'delete_time'):
            return self.session.query(func.count('*')).filter(self.model.delete_time == None)
        return super(ModelView, self).get_count_query()

    # 记录变更的模型名，供 after_model_change / after_model_delete 失效
    def _model_group_names(self):
        """返回该模型对应的缓存失效分组列表，供钩子使用。"""
        return MODEL_GROUP_MAP.get(self.model.__name__.lower())

    def _invalidate_model(self, model):
        model_name = self.model.__name__.lower()
        group_names = self._model_group_names()
        if group_names:
            invalidate_models(*group_names)

        owner_attr = USER_PAYLOAD_OWNER_ATTR.get(model_name)
        if not owner_attr:
            return
        try:
            uid = getattr(model, owner_attr, None)
        except Exception:
            # 删除后实例可能已 detached，属性不可读；退回整组失效以保证正确性
            invalidate_group('users')
            return
        if uid is not None:
            invalidate_user(uid)

    # 对模型修改后失效缓存
    def after_model_change(self, form, model, is_created):
        super(ModelView, self).after_model_change(form, model, is_created)
        self._invalidate_model(model)

    # 对模型删除后失效缓存
    def after_model_delete(self, model):
        super(ModelView, self).after_model_delete(model)
        self._invalidate_model(model)
