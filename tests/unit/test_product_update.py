# -*- coding: utf-8 -*-
"""
Task 4.2 —— ProductDao.update_product 与 UpdateProductValidator 的单元测试。

不依赖 PostgreSQL / Redis：只验证提交语义(成功才失效)、部分更新与参数校验。
"""
import contextlib

import pytest
from flask import Flask

import app.dao.product as product_mod
from app.dao.product import ProductDao
from app.validators.forms import UpdateProductValidator
from app.libs.error_code import ParameterException


class FakeProduct:
    def __init__(self, pid=1, **fields):
        self.id = pid
        self.__dict__.update(fields)
        self.update_calls = []

    def update(self, commit=True, **kwargs):
        self.update_calls.append((commit, kwargs))
        for key, value in kwargs.items():
            setattr(self, key, value)
        return self


@pytest.fixture
def calls():
    return {'invalidate': 0, 'commits': 0}


@pytest.fixture(autouse=True)
def patch_invalidate(monkeypatch, calls):
    monkeypatch.setattr(product_mod, 'invalidate_products',
                        lambda *a, **kw: calls.__setitem__('invalidate', calls['invalidate'] + 1))


@pytest.fixture
def patch_commit(monkeypatch, calls):
    def _patch(fail=False):
        @contextlib.contextmanager
        def auto_commit():
            if fail:
                raise RuntimeError('commit failed')
            yield
            calls['commits'] += 1
        monkeypatch.setattr(product_mod.db, 'auto_commit', auto_commit)
    return _patch


@pytest.fixture
def patch_product(monkeypatch):
    def _patch(product):
        monkeypatch.setattr(product_mod.Product, 'get_or_404',
                            staticmethod(lambda **kw: product))
    return _patch


# ── DAO ──────────────────────────────────────────────────────────────

def test_update_product_applies_fields_and_invalidates(patch_product, patch_commit, calls):
    product = FakeProduct()
    patch_product(product)
    patch_commit(fail=False)

    result = ProductDao.update_product(1, name='新名字', stock=9)

    assert result.name == '新名字'
    assert result.stock == 9
    assert calls['commits'] == 1
    assert calls['invalidate'] == 1


def test_update_product_without_fields_is_a_noop(patch_product, patch_commit, calls):
    product = FakeProduct()
    patch_product(product)
    patch_commit(fail=False)

    ProductDao.update_product(1)

    assert product.update_calls == []
    assert calls['commits'] == 0
    assert calls['invalidate'] == 0


def test_update_product_does_not_invalidate_when_commit_fails(patch_product, patch_commit, calls):
    product = FakeProduct()
    patch_product(product)
    patch_commit(fail=True)

    with pytest.raises(RuntimeError):
        ProductDao.update_product(1, name='x')

    assert calls['commits'] == 0
    assert calls['invalidate'] == 0


def test_update_product_propagates_missing_product(monkeypatch, calls):
    def raise_not_found(**kw):
        raise LookupError('not found')

    monkeypatch.setattr(product_mod.Product, 'get_or_404', staticmethod(raise_not_found))

    with pytest.raises(LookupError):
        ProductDao.update_product(999, name='x')

    assert calls['invalidate'] == 0


# ── Validator ────────────────────────────────────────────────────────

def _validate(payload, method='PUT'):
    app = Flask(__name__)
    with app.test_request_context('/v1/product/1', method=method, json=payload):
        return UpdateProductValidator().dt_data


def test_validator_accepts_partial_fields():
    data = _validate({'name': 'abc'})
    assert data == {'name': 'abc'}


def test_validator_parses_all_fields():
    data = _validate({'name': 'n', 'price': 12.5, 'stock': 3,
                      'summary': 's', 'category_id': 2})
    assert data['price'] == 12.5
    assert data['stock'] == 3
    assert data['category_id'] == 2


def test_validator_rejects_negative_price():
    with pytest.raises(ParameterException):
        _validate({'price': -1})


def test_validator_rejects_negative_stock():
    with pytest.raises(ParameterException):
        _validate({'stock': -5})


def test_validator_rejects_non_positive_category_id():
    with pytest.raises(ParameterException):
        _validate({'category_id': 0})


def test_validator_rejects_too_long_name():
    with pytest.raises(ParameterException):
        _validate({'name': 'x' * 51})