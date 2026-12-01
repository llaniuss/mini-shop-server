# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2020/4/16.
"""
from app.core.cache import invalidate_user
from app.models.address import Address

__author__ = 'Allen7D'


class AddressDao():
    # 更新「配送信息」
    @staticmethod
    def update_address(id, user_id, **form):
        address = Address.get_or_404(id=id, user_id=user_id)
        address.update(**form)
        # User.keys() 会把 address 一并返回，因此地址变化要失效该用户负载
        invalidate_user(user_id)

    # 删除「配送信息」
    @staticmethod
    def delete_address(id, user_id):
        address = Address.get_or_404(id=id, user_id=user_id)
        address.delete()
        invalidate_user(user_id)
