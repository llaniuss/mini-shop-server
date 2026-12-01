# _*_ coding: utf-8 _*_
"""
  启动时的缓存预热(best-effort cache warming)。

  设计要点：
  - **一次**: 每个 app 实例最多执行一次，重复调用直接返回上次结果。
  - **不阻塞启动**: 任何失败（Redis 不可用 / 数据库查询失败 / 单个条目录入失败）
    都只记录日志，绝不让 create_app() 抛异常。
  - **复用既有逻辑**: 全部通过现有 DAO 方法读写，不重复拼 key、不重复序列化、
    不重复定义 TTL。
  - **尊重 host 维度**: 缓存 payload 里的图片 URL 由 request.host_url 拼出，
    key 也带 host（见 app/core/cache.py::request_host）。预热必须在一个「真实
    host」的请求上下文里执行，否则会写出 `host=` 这种永远不会被读取的条目。
    因此预热 host 由 CACHE_WARM_HOST 显式给出；未配置时宁可不预热。

  生命周期选择见 app/__init__.py::apply_cache_warming 的注释。
"""
from __future__ import annotations

import threading

__author__ = 'OpenSpec add-redis-caching'

# 每个 app 实例的预热状态存在 app.extensions 下，保证多实例互不影响。
EXTENSION_KEY = 'cache_warming'

# 进程级锁只用于「让判定与占位原子化」，不共享任何预热结果。
_WARM_LOCK = threading.Lock()

STATUS_PENDING = 'pending'
STATUS_RUNNING = 'running'
STATUS_DONE = 'done'


def _state(app, create=False):
    """返回该 app 的预热状态字典。"""
    if app is None:
        return None
    state = app.extensions.get(EXTENSION_KEY)
    if state is None and create:
        state = {'status': STATUS_PENDING, 'result': None}
        app.extensions[EXTENSION_KEY] = state
    return state


def is_warmed(app) -> bool:
    """该 app 是否已经执行过预热（成功的、跳过的、失败的都算执行过）。"""
    state = _state(app)
    return bool(state and state.get('status') == STATUS_DONE)


def warm_result(app):
    """返回上一次预热的摘要；未执行过返回 None。"""
    state = _state(app)
    return state.get('result') if state else None


def _log(app, level, message):
    """统一走 app.logger；日志本身出错也不能影响启动。"""
    try:
        getattr(app.logger, level)(message)
    except Exception:
        pass


# ── 预热地址与可用性 ─────────────────────────────────────────────────

# 这些协议说明配置者写的是「公网地址」；而本项目没装 ProxyFix，Flask 只会看到 http
_TLS_SCHEMES = ('https', 'wss')

# 进程级标记：只提示一次，避免多 worker / 重复调用时刷屏
_HOST_HINTED = set()


def _host_warning(app, base_url):
    """当配置的预热 host 很可能与真实 request.host_url 不一致时给出一次性提示。

    背景：Flask 的 request.host_url 由 WSGI 环境推导。本项目没有配置 ProxyFix，
    因此即使前面有终止 TLS 的反向代理，Flask 看到的仍是 http://host:port。
    这里只提示，不发请求、不改代理行为、不影响任何 key。
    """
    try:
        from urllib.parse import urlsplit
        parts = urlsplit(base_url)
    except Exception:
        return ''

    host_key = base_url
    if host_key in _HOST_HINTED:
        return ''
    _HOST_HINTED.add(host_key)

    if parts.scheme in _TLS_SCHEMES:
        return ('CACHE_WARM_HOST is "{0}" but Flask computes request.host_url as '
                'http://... because ProxyFix is not configured; warmed keys will '
                'not match real requests. Set CACHE_WARM_HOST to the exact '
                'http://host:port that Flask sees.').format(base_url)
    return ''


def warm_base_url(app):
    """把 CACHE_WARM_HOST 归一化成 base_url；未配置时返回空串。

    之所以要求显式配置：key 里的 host 片段必须与真实请求一致，
    凭空猜一个 host 只会写出没人读的缓存条目。

    注意：这里不做任何 host/scheme 归一化以外的推断。CACHE_WARM_HOST 必须与
    Flask 实际看到的 request.host_url 完全一致（含 scheme 与端口），否则写出的
    条目永远不会被真实请求命中。
    """
    host = (app.config.get('CACHE_WARM_HOST') or '').strip()
    if not host:
        return ''
    if '://' not in host:
        scheme = app.config.get('PREFERRED_URL_SCHEME') or 'http'
        host = '{0}://{1}'.format(scheme, host)
    return host.rstrip('/') + '/'


def _redis_ready(app) -> bool:
    """预热前的可用性探测：不可用就整段跳过，避免白跑数据库查询。

    这里显式 ping 一次并把结果回填到缓存模块的可用状态，仍然不改变
    「连接是懒创建」的性质——只是提前触发了那一次懒创建。
    """
    from app.core import cache

    client = cache.get_client(app)
    if client is None:
        cache.set_available(False, app)
        return False
    try:
        client.ping()
    except Exception:
        cache.set_available(False, app)
        _log(app, 'warning', 'cache warming skipped: redis unavailable')
        return False
    cache.set_available(True, app)
    return True


# ── 单项预热 ─────────────────────────────────────────────────────────

def _rollback_session(app):
    """best-effort 回滚 Session；回滚本身失败也绝不外泄。

    单条预热失败后 Session 可能停在「必须回滚」的状态。预热是在首个请求的
    应用上下文里执行的（与生产请求共用同一个 db.session，见 Flask-SQLAlchemy
    的 teardown_appcontext 才清理会话），若不在这里回滚，同一请求后续的查询
    会抛 PendingRollbackError，把预热失败扩大成首个用户请求 500。
    """
    try:
        from app.core.db import db  # 与项目其他模块一致，延迟导入避免循环依赖
        db.session.rollback()
    except Exception as exc:
        # 回滚失败只记录，不影响后续预热项，也不影响启动
        _log(app, 'warning', 'cache warming rollback failed: {0}'.format(exc))


def _guarded(app, summary, name, fn):
    """执行单个预热项；失败只记录，不影响其他项。"""
    try:
        fn()
    except Exception as exc:
        summary['failed'].append(name)
        _log(app, 'warning', 'cache warming failed for {0}: {1}'.format(name, exc))
        # 失败项可能让 Session 不可再用，必须先回滚再继续后面的预热项
        _rollback_session(app)
        return False
    summary['warmed'].append(name)
    return True


def _item_id(item):
    """预热的目标都是 ORM 实例（Category / Banner），取它们的 id。"""
    return getattr(item, 'id', None)


def _warm_categories():
    """分类是首页/分类页的公共数据，变更少、TTL 长，最值得预热。"""
    from app.dao.category import CategoryDao

    return CategoryDao.get_all()


def _warm_product_lists(app, summary, categories):
    """每个类别只预热第一页（可配置），页大小取请求默认值。"""
    from app.dao.product import ProductDao

    limit = int(app.config.get('CACHE_WARM_CATEGORY_LIMIT', 10))
    pages = max(int(app.config.get('CACHE_WARM_PRODUCT_PAGES', 1)), 0)
    size = int(app.config.get('SIZE_DEFAULT', 10))
    if pages <= 0 or size <= 0 or not isinstance(categories, (list, tuple)):
        return

    for item in list(categories)[:limit]:
        cid = _item_id(item)
        if cid is None:
            continue
        for page in range(1, pages + 1):
            _guarded(
                app, summary, 'products:list:{0}:page={1}'.format(cid, page),
                lambda cid=cid, page=page: ProductDao.get_list_by_category(
                    c_id=cid, page=page, size=size
                ),
            )


def _warm_banners(app, summary):
    """预热最多 CACHE_WARM_BANNER_LIMIT 个「已存在」的 banner。

    当前 Banner 模型没有 active/status 字段，因此这里无法也只不应该挑选
    「启用中」的 banner：只按 BannerDao.get_list 返回的既有顺序预热前 N 个，
    不臆造任何状态概念，也不改动 Banner 模型或 DAO 语义。

    列表查询失败记为 'banners'；单个 banner 详情失败记为 'banners:detail:{id}'，
    互不影响。
    """
    from app.dao.banner import BannerDao

    limit = int(app.config.get('CACHE_WARM_BANNER_LIMIT', 5))
    if limit <= 0:
        return

    listing = {}
    if not _guarded(app, summary, 'banners',
                    lambda: listing.update(BannerDao.get_list(page=1, size=limit))):
        return

    for item in (listing.get('items') or []):
        bid = _item_id(item)
        if bid is None:
            continue
        _guarded(
            app, summary, 'banners:detail:{0}'.format(bid),
            lambda bid=bid: BannerDao.get_banner(id=bid),
        )


# ── 入口 ─────────────────────────────────────────────────────────────

def warm_cache(app=None):
    """预热常用缓存；最多执行一次，永不抛出。

    返回一个摘要 dict（含 skipped / warmed / failed），便于日志与测试断言。
    """
    if app is None:
        from flask import current_app
        app = current_app._get_current_object()

    state = _state(app, create=True)

    # 先占位再干活：并发的另一个初始化线程看到 running 就会直接返回，
    # 不会重复查库、重复写缓存。
    with _WARM_LOCK:
        if state['status'] == STATUS_RUNNING:
            return {'skipped': 'warmer_running'}
        if state['status'] == STATUS_DONE:
            # 已经预热过：重复调用是幂等的，返回上次结果的副本
            return _copy_summary(state['result'] or {'skipped': 'already_warmed'})
        state['status'] = STATUS_RUNNING

    try:
        result = _warm(app)
    except Exception as exc:  # 兜底：任何意外都不能让启动失败
        _log(app, 'warning', 'cache warming aborted: {0}'.format(exc))
        result = {'skipped': 'error', 'error': str(exc)}
    finally:
        with _WARM_LOCK:
            state['status'] = STATUS_DONE
            state['result'] = result

    # 返回副本：调用方改动不会污染缓存的内部状态
    return _copy_summary(result)


def _copy_summary(result):
    """浅拷贝摘要，并复制 warmed/failed 列表，避免调用方改到内部状态。"""
    if not isinstance(result, dict):
        return result
    copied = dict(result)
    for key in ('warmed', 'failed'):
        if isinstance(copied.get(key), list):
            copied[key] = list(copied[key])
    return copied


def _warm(app):
    """真正执行预热；所有路径都返回摘要而不是抛异常。"""
    if not app.config.get('CACHE_ENABLED'):
        _log(app, 'debug', 'cache warming skipped: cache disabled')
        return {'skipped': 'cache_disabled'}

    if not app.config.get('CACHE_WARM_ENABLED'):
        return {'skipped': 'warming_disabled'}

    base_url = warm_base_url(app)
    if not base_url:
        # CACHE_WARM_HOST 为空：宁可不预热，也不要写出 host 不匹配的死条目
        _log(app, 'warning',
             'cache warming skipped: CACHE_WARM_HOST is not configured')
        return {'skipped': 'no_warm_host'}

    # 只在真正要预热时提示一次；被跳过时不会打扰日志
    if not _redis_ready(app):
        return {'skipped': 'redis_unavailable'}

    hint = _host_warning(app, base_url)
    if hint:
        _log(app, 'warning', hint)

    summary = {'warmed': [], 'failed': [], 'host': base_url}

    # 在真实 host 的请求上下文里执行，request.host_url 与线上请求一致，
    # 因此 DAO 拼出的 key 和图片 URL 都能被后续真实请求命中。
    with app.test_request_context(base_url=base_url):
        # 分类列表同时是商品列表预热的「类别来源」；它失败只是不预热商品列表，
        # 不影响 banner 这一段。
        categories = []

        def load_categories():
            categories.extend(_warm_categories() or [])

        if _guarded(app, summary, 'categories:all', load_categories):
            _warm_product_lists(app, summary, categories)

        _warm_banners(app, summary)

    _log(app, 'info', 'cache warming done: warmed={0} failed={1}'.format(
        len(summary['warmed']), len(summary['failed'])))
    return summary
