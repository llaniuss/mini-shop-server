# -*- coding: utf-8 -*-
"""
Stage 5D —— 已缓存 v1 接口的 Swagger 缓存说明的单元测试。

只做静态/结构校验，不需要数据库或 Redis：
- 说明文案里的 TTL 必须是引用 setting 常量得到的，而不是另写死的数字；
- 只有真正接入缓存的接口才挂缓存说明；
- CMS 三个缓存管理接口的描述必须能区分「清数据缓存」与「重置监控计数」。
"""

import os
import re

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(*parts):
    with open(os.path.join(_REPO_ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def _load(name, *parts):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, os.path.join(_REPO_ROOT, *parts))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cache_note_mod = _load('_cache_note_stage5d', 'app/extensions/api_docs', 'cache_note.py')
setting = _load('_setting_stage5d', 'app/config', 'setting.py')


# ── TTL 引用而非写死 ─────────────────────────────────────────────────

def test_duration_formatting():
    assert cache_note_mod._duration(300) == '5 分钟'
    assert cache_note_mod._duration(600) == '10 分钟'
    assert cache_note_mod._duration(1800) == '30 分钟'
    assert cache_note_mod._duration(3600) == '1 小时'
    assert cache_note_mod._duration(45) == '45 秒'


def test_cache_note_embeds_the_given_ttl():
    note = cache_note_mod.cache_note(1800)
    assert '30 分钟' in note
    assert 'Redis' in note


def test_cache_note_optional_parts():
    base = cache_note_mod.cache_note(300)
    assert '图片' not in base
    with_host = cache_note_mod.cache_note(300, host_specific=True)
    assert 'host' in with_host
    with_inv = cache_note_mod.cache_note(300, invalidation='WILL_INVALIDATE')
    assert 'WILL_INVALIDATE' in with_inv
    with_lim = cache_note_mod.cache_note(300, limitations='LIMITATION_X')
    assert 'LIMITATION_X' in with_lim


@pytest.mark.parametrize('module_name, note_name, ttl_const', [
    ('product', 'get_product_note', 'CACHE_TTL_PRODUCT_DETAIL'),
    ('product', 'get_list_by_category_note', 'CACHE_TTL_PRODUCT_LIST'),
    ('product', 'get_all_by_category_note', 'CACHE_TTL_PRODUCT_LIST'),
    ('category', 'get_all_category_note', 'CACHE_TTL_CATEGORY'),
    ('category', 'get_category_list_note', 'CACHE_TTL_CATEGORY'),
    ('category', 'get_category_note', 'CACHE_TTL_CATEGORY'),
    ('banner', 'get_banner_note', 'CACHE_TTL_BANNER'),
    ('user', 'get_user_note', 'CACHE_TTL_USER'),
])
def test_endpoint_note_uses_configured_ttl(module_name, note_name, ttl_const):
    mod = _load('_doc_{0}'.format(module_name),
                'app/extensions/api_docs', 'v1', '{0}.py'.format(module_name))
    note = getattr(mod, note_name)
    expected = cache_note_mod._duration(getattr(setting, ttl_const))
    assert 'Redis' in note
    assert expected in note


# ── 只给真正缓存的接口挂说明 ─────────────────────────────────────────

def test_cached_route_endpoints_pass_a_description():
    expected = {
        ('app', 'api', 'v1', 'product.py'): [
            'get_all_by_category', 'get_list_by_category', 'get_product'],
        ('app', 'api', 'v1', 'category.py'): [
            'get_all_category', 'get_category_list', 'get_category'],
        ('app', 'api', 'v1', 'banner.py'): ['get_banner'],
        ('app', 'api', 'v1', 'user.py'): ['get_user'],
    }
    for parts, funcs in expected.items():
        src = _read(*parts)
        for fn in funcs:
            # 找到该函数定义前的装饰器块
            idx = src.index('def {0}('.format(fn))
            head = src[:idx]
            deco = head[head.rindex('@api.route'):]
            assert 'description=api_doc.' in deco, '{0} 缺少缓存说明'.format(fn)


def test_uncached_endpoints_have_no_cache_description():
    """未接缓存的只读接口不应挂缓存说明。"""
    product = _read('app', 'api', 'v1', 'product.py')
    idx = product.index('def get_recent(')
    head = product[:idx]
    deco = head[head.rindex('@api.route'):]
    assert 'description=' not in deco

    user = _read('app', 'api', 'v1', 'user.py')
    idx = user.index('def get_auths(')
    head = user[:idx]
    deco = head[head.rindex('@api.route'):]
    assert 'description=' not in deco


def test_theme_detail_is_not_documented_as_cached():
    """主题详情当前未接缓存，不应出现缓存说明。"""
    theme = _read('app', 'api', 'v1', 'theme.py')
    assert 'description=api_doc.' not in theme


# ── CMS 缓存管理接口的描述区分 ───────────────────────────────────────

def test_cms_docs_distinguish_data_clear_from_metric_reset():
    mod = _load('_cms_cache_docs_stage5d',
                'app/extensions/api_docs', 'cms', 'cache.py')
    stats = mod.cache_stats_note
    clear = mod.clear_cache_note
    metrics = mod.clear_cache_metrics_note

    # 统计接口：只读
    assert '只读' in stats
    assert '不重置' in stats

    # 清数据缓存：不重置计数
    assert '不会重置' in clear
    assert 'metrics' in clear

    # 重置计数：不删数据，并指向正确的清理入口
    assert '不删除' in metrics
    assert 'DELETE /cms/cache' in metrics


def test_cms_routes_reference_the_notes():
    src = _read('app', 'api', 'cms', 'cache.py')
    for fn, note in [('clear_cache', 'clear_cache_note'),
                     ('cache_stats', 'cache_stats_note'),
                     ('clear_cache_metrics', 'clear_cache_metrics_note')]:
        idx = src.index('def {0}('.format(fn))
        head = src[:idx]
        deco = head[head.rindex('@api.route'):]
        assert 'description=api_doc.{0}'.format(note) in deco


# ── 描述器不破坏已有 specs ───────────────────────────────────────────

def test_redprint_doc_description_does_not_drop_parameters():
    from app.extensions.api_docs.redprint import Redprint
    import app.extensions.api_docs.redprint as rp

    captured = {}
    original = rp.swag_from
    rp.swag_from = lambda specs=None, **kw: (captured.__setitem__('s', specs) or (lambda f: f))
    try:
        api = Redprint(name='x', module='X')

        @api.doc(args=[], auth=True, description='CACHE NOTE')
        def handler():
            pass

        specs = captured['s']
        assert specs['description'] == 'CACHE NOTE'
        assert 'parameters' in specs
        assert specs['security'] == [{'basicAuth': []}]
    finally:
        rp.swag_from = original