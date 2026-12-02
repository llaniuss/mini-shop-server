# -*- coding: utf-8 -*-
"""
Task 4.2 —— ThemeDao 关联商品变更后的缓存失效单元测试。

不依赖 PostgreSQL / Redis：只验证调用顺序与「提交成功才失效」的语义。
DAO 内部的数据库访问通过替身注入，缓存失效函数被替换为记录器。
"""
import contextlib

import pytest

import app.dao.theme as theme_mod
from app.dao.theme import ThemeDao


class FakeTheme:
    def __init__(self, products=None):
        self.products = list(products or [])


class FakeProduct:
    def __init__(self, pid):
        self.id = pid

    def __eq__(self, other):
        return isinstance(other, FakeProduct) and other.id == self.id

    def __hash__(self):
        return hash(self.id)


@pytest.fixture
def calls():
    return {'invalidate': 0, 'commits': 0}


@pytest.fixture
def patch_relation(monkeypatch):
    """把关系查询替换为固定的 theme/product。"""
    def _patch(theme, product):
        monkeypatch.setattr(
            ThemeDao, '_check_relation_exist',
            staticmethod(lambda t_id, p_id: (theme, product)),
        )
    return _patch


@pytest.fixture
def patch_commit(monkeypatch, calls):
    """把 auto_commit 替换为可成功/可失败的上下文管理器。"""
    def _patch(fail=False):
        @contextlib.contextmanager
        def fake_auto_commit():
            if fail:
                raise RuntimeError('commit failed')
            yield
            calls['commits'] += 1
        monkeypatch.setattr(theme_mod.db, 'auto_commit', fake_auto_commit)
    return _patch


@pytest.fixture(autouse=True)
def patch_invalidate(monkeypatch, calls):
    monkeypatch.setattr(theme_mod, 'invalidate_products',
                        lambda *a, **kw: calls.__setitem__('invalidate', calls['invalidate'] + 1))


# ── 成功路径 ─────────────────────────────────────────────────────────

def test_append_product_invalidates_after_commit(patch_relation, patch_commit, calls):
    theme, product = FakeTheme(), FakeProduct(1)
    patch_relation(theme, product)
    patch_commit(fail=False)

    ThemeDao.append_product(1, 1)

    assert calls['commits'] == 1
    assert calls['invalidate'] == 1
    assert product in theme.products


def test_delete_product_invalidates_after_commit(patch_relation, patch_commit, calls):
    product = FakeProduct(1)
    theme = FakeTheme([product])
    patch_relation(theme, product)
    patch_commit(fail=False)

    ThemeDao.delete_product(1, 1)

    assert calls['commits'] == 1
    assert calls['invalidate'] == 1
    assert product not in theme.products


def test_invalidation_happens_after_the_commit():
    """顺序断言：必须先提交成功，再失效缓存。"""
    events = []

    def fake_check(t_id, p_id):
        return FakeTheme(), FakeProduct(p_id)

    @contextlib.contextmanager
    def fake_auto_commit():
        events.append('commit_begin')
        yield
        events.append('commit_ok')

    import app.dao.theme as mod
    original_check = ThemeDao._check_relation_exist
    original_commit = mod.db.auto_commit
    original_invalidate = mod.invalidate_products
    try:
        ThemeDao._check_relation_exist = staticmethod(fake_check)
        mod.db.auto_commit = fake_auto_commit
        mod.invalidate_products = lambda *a, **kw: events.append('invalidate')
        ThemeDao.append_product(1, 1)
    finally:
        ThemeDao._check_relation_exist = original_check
        mod.db.auto_commit = original_commit
        mod.invalidate_products = original_invalidate

    assert events == ['commit_begin', 'commit_ok', 'invalidate']


# ── 失败路径：不得失效 ───────────────────────────────────────────────

def test_append_product_does_not_invalidate_when_commit_fails(patch_relation, patch_commit, calls):
    patch_relation(FakeTheme(), FakeProduct(1))
    patch_commit(fail=True)

    with pytest.raises(RuntimeError):
        ThemeDao.append_product(1, 1)

    assert calls['commits'] == 0
    assert calls['invalidate'] == 0


def test_delete_product_does_not_invalidate_when_commit_fails(patch_relation, patch_commit, calls):
    product = FakeProduct(1)
    patch_relation(FakeTheme([product]), product)
    patch_commit(fail=True)

    with pytest.raises(RuntimeError):
        ThemeDao.delete_product(1, 1)

    assert calls['commits'] == 0
    assert calls['invalidate'] == 0


def test_append_product_does_not_invalidate_when_relation_missing(monkeypatch, calls):
    """关系查询失败（404）时，尚未进入事务，自然也不应失效缓存。"""
    def raise_not_found(t_id, p_id):
        raise LookupError('theme not found')

    monkeypatch.setattr(ThemeDao, '_check_relation_exist', staticmethod(raise_not_found))

    with pytest.raises(LookupError):
        ThemeDao.append_product(1, 1)

    assert calls['invalidate'] == 0


def test_delete_product_does_not_invalidate_when_relation_missing(monkeypatch, calls):
    def raise_not_found(t_id, p_id):
        raise LookupError('product not found')

    monkeypatch.setattr(ThemeDao, '_check_relation_exist', staticmethod(raise_not_found))

    with pytest.raises(LookupError):
        ThemeDao.delete_product(1, 1)

    assert calls['invalidate'] == 0