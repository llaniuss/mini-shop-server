# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/6/17.
  ↓↓↓ 产品接口 ↓↓↓
"""
from app.extensions.api_docs.redprint import Redprint
from app.extensions.api_docs.v1 import product as api_doc
from app.core.token_auth import auth
from app.dao.product import ProductDao
from app.libs.error_code import Success
from app.core.utils import paginate
from app.validators.forms import (
    CountValidator, CategoryIDValidator, ReorderValidator, UpdateProductValidator,
)

__author__ = 'Allen7D'

api = Redprint(name='product', module='产品', api_doc=api_doc)


@api.route('/recent', methods=['GET'])
@api.doc(args=['count'])
def get_recent():
    '''最新的商品'''
    count = CountValidator().validate_for_api().count.data
    rv = ProductDao.get_most_recent(count=count)
    return Success(rv)


@api.route('/hot', methods=['GET'])
@api.doc(args=['count'], description=api_doc.get_hot_products_note)
def get_hot_products():
    '''热门商品(按销量，缺失时回退为最新商品)'''
    count = CountValidator().validate_for_api().count.data
    return Success(ProductDao.get_hot_products(count=count))


@api.route('/all/by_category', methods=['GET'])
@api.doc(args=['g.query.category_id'], description=api_doc.get_all_by_category_note)
def get_all_by_category():
    '''查询类别下所有商品'''
    category_id = CategoryIDValidator().nt_data.category_id
    return Success(ProductDao.get_all_by_category(c_id=category_id))


@api.route('/list/by_category', methods=['GET'])
@api.doc(args=['g.query.page', 'g.query.size', 'g.query.category_id'], auth=True,
         description=api_doc.get_list_by_category_note)
@auth.login_required
def get_list_by_category():
    '''查询类别下商品列表'''
    category_id = CategoryIDValidator().nt_data.category_id
    page, size = paginate()
    rv = ProductDao.get_list_by_category(c_id=category_id, page=page, size=size)
    return Success(rv)


@api.route('/<int:id>', methods=['GET'])
@api.doc(args=['g.path.product_id'], description=api_doc.get_product_note)
def get_product(id):
    '''查询商品'''
    product = ProductDao.get_product(id=id)
    return Success(product)


@api.route('', methods=['POST'])
@api.route_meta(auth='新增商品', module='商品')
@api.doc(auth=True)
@auth.group_required
def create_product():
    '''新增商品'''
    return Success(error_code=1)


@api.route('/<int:id>', methods=['PUT'])
@api.route_meta(auth='更新商品', module='商品')
@api.doc(args=['g.path.product_id'], auth=True)
@auth.group_required
def update_product(id):
    '''更新商品(仅更新传入的字段)'''
    form = UpdateProductValidator().dt_data
    ProductDao.update_product(id, **form)
    return Success(error_code=1)


@api.route('/<int:id>', methods=['DELETE'])
@api.route_meta(auth='删除商品', module='商品')
@api.doc(args=['g.path.product_id'], auth=True)
@auth.group_required
def delete_product(id):
    '''删除商品'''
    ProductDao.delete_product(id)
    return Success(error_code=2)


@api.route('/<int:id>/reorder', methods=['PUT'])
@api.route_meta(auth='排序商品图片', module='商品')
@api.doc(args=['g.path.product_id', 'g.body.src_order', 'g.body.dest_order'], auth=True)
@auth.group_required
def reorder_image(id):
    '''排序商品图片'''
    validator = ReorderValidator().nt_data
    ProductDao.reorder_image(p_id=id, src_order=validator.src_order, dest_order=validator.dest_order)
    return Success(error_code=1)