# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2020/4/16.
"""

from sqlalchemy import desc, func

from app.core.cache import cached_json, invalidate_products, make_key, request_host
from app.core.db import db
from app.models.product import Product
from app.models.m2m import Product2Image, Order2Product
from app.models.order import Order
from app.libs.enums import OrderStatusEnum
from app.libs.error_code import ProductException

__author__ = 'Allen7D'


class ProductDao():
    @staticmethod
    def create_product():
        pass

    @staticmethod
    def update_product(id, **fields):
        '''按 id 更新商品；仅更新传入的字段，提交成功后失效商品缓存。

        :param id: 商品 id
        :param fields: 允许更新的字段(name/price/stock/summary/category_id)
        :return: 更新后的商品对象
        '''
        product = Product.get_or_404(id=id)
        if not fields:
            return product
        with db.auto_commit():
            product.update(commit=False, **fields)
        # 只有提交成功才会执行到这里；回滚会抛出，缓存保持原样
        invalidate_products()
        return product

    @staticmethod
    def delete_product(id):
        product = Product.get_or_404(id=id)
        product.delete()
        # 删除已完成 commit，此时失效才不会把回滚前的数据写回缓存
        invalidate_products()

    # 获取最近上架的商品
    @staticmethod
    def get_most_recent(count):
        products = Product.query.order_by(desc(Product.create_time)) \
            .limit(count).all()
        return {
            'items': products
        }

    # 获取某商品详情
    @staticmethod
    def get_product(id):
        '''按 id 查商品详情；命中缓存时不查库，未命中/Redis 不可用时回退数据库。

        缓存 key 带上请求 host，因为 main_image / images 由 request.host_url 拼出。
        '''
        key = make_key('products', 'detail', id, host=request_host())
        from app.config.setting import CACHE_TTL_PRODUCT_DETAIL
        return cached_json(key, CACHE_TTL_PRODUCT_DETAIL,
                           lambda: Product.get_or_404(id=id).hide('category_id'))

    # 查询某类别商品列表
    @staticmethod
    def get_list_by_category(c_id, page, size):
        '''
        :param c_id: 类别id
        :param page:
        :param size:
        :return:
        '''
        key = make_key('products', 'list', c_id, page=page, size=size, host=request_host())
        from app.config.setting import CACHE_TTL_PRODUCT_LIST
        return cached_json(key, CACHE_TTL_PRODUCT_LIST,
                           lambda: ProductDao._query_list_by_category(c_id, page, size))

    @staticmethod
    def _query_list_by_category(c_id, page, size):
        paginator = Product.query \
            .filter_by(category_id=c_id) \
            .paginate(page=page, per_page=size, error_out=False)
        return {
            'total': paginator.total,
            'current_page': paginator.page,
            'items': paginator.items
        }

    # 查询某类别下所有商品(不分页)
    @staticmethod
    def get_all_by_category(c_id):
        key = make_key('products', 'all', c_id, host=request_host())
        from app.config.setting import CACHE_TTL_PRODUCT_LIST
        return cached_json(key, CACHE_TTL_PRODUCT_LIST,
                           lambda: {'items': Product.query.filter_by(category_id=c_id).all()})

    # 热门商品 id：按订单明细数量求和, 仅统计已支付/已发货订单
    @staticmethod
    def get_hot_product_ids(limit=15):
        '''按 Order2Product.count 汇总销量排序。

        注意: Order2Product 继承 BaseModel(硬删除, 没有 delete_time 列),
        因此这里只过滤 Order.delete_time, 不能对 order_product 用 delete_time。
        '''
        rows = db.session.query(
            Order2Product.product_id,
            func.sum(Order2Product.count).label('total')
        ).join(
            Order, Order.id == Order2Product.order_id
        ).filter(
            Order.order_status.in_([OrderStatusEnum.PAID.value, OrderStatusEnum.DELIVERED.value]),
            Order.delete_time.is_(None)
        ).group_by(
            Order2Product.product_id
        ).order_by(
            func.sum(Order2Product.count).desc()
        ).limit(limit).all()
        return [row[0] for row in rows]

    # 热门商品列表：无销量数据时回退到最新商品
    @staticmethod
    def get_hot_products(count=15):
        key = make_key('products', 'hot', count=count, host=request_host())
        from app.config.setting import CACHE_TTL_HOT_PRODUCT
        return cached_json(key, CACHE_TTL_HOT_PRODUCT,
                           lambda: ProductDao._query_hot_products(count))

    @staticmethod
    def _query_hot_products(count):
        product_ids = ProductDao.get_hot_product_ids(limit=count)
        if product_ids:
            ordered = ProductDao._fetch_products_by_ids(product_ids)
            if ordered:
                return {'items': ordered}
        # 没有任何符合条件的订单时, 回退到最新商品
        return ProductDao.get_most_recent(count=count)

    @staticmethod
    def _fetch_products_by_ids(product_ids):
        '''按 id 批量取商品, 并保持传入的顺序(销量序)。'''
        products = Product.query.filter(Product.id.in_(product_ids)).all()
        by_id = {p.id: p for p in products}
        return [by_id[pid] for pid in product_ids if pid in by_id]

    # 排序商品图片
    @staticmethod
    def reorder_image(p_id, src_order, dest_order):
        '''
        :param p_id: 商品id
        :param src_order: 图片的原顺序
        :param dest_order: 图片的新顺序
        :return:
        '''
        [min, max] = sorted([src_order, dest_order])
        pending_reorder_list = Product2Image.query.filter(
            Product2Image.product_id == p_id,
            Product2Image.order.between(min, max)
        ).order_by(Product2Image.order.asc()).all()

        if len(pending_reorder_list) <= 1:
            raise ProductException(msg='该商品仅有一张图片，无法重新排序')

        # 往后移动(1,2,「3」,4,5 ==> 1,2,4,5,「3」)
        # 3放在5的位置(即prev_order为3，next_order为5)
        if src_order < dest_order:
            with db.auto_commit():
                src_obj = pending_reorder_list.pop(0)  # 抛除首位
                dest_obj = pending_reorder_list[-1]
                src_obj.update(commit=False, order=dest_obj.order)
                # order向前移动(变小)
                for obj in pending_reorder_list:
                    obj.update(commit=False, order=obj.order - 1)

        # 往后移动(1,2,「3」,4,5 ==> 「3」,1,2,4,5)
        # 3放在5的位置(即prev_order为3，next_order为1)
        if src_order >= dest_order:
            with db.auto_commit():
                src_obj = pending_reorder_list.pop()  # 抛除末位
                dest_obj = pending_reorder_list[0]
                src_obj.update(commit=False, order=dest_obj.order)
                # order向后移动(变大)
                for obj in pending_reorder_list:
                    obj.update(commit=False, order=obj.order + 1)

        # 两个分支都已提交，此时才失效；图片顺序只影响商品详情
        invalidate_products()
