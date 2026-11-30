# _*_ coding: utf-8 _*_
"""
  Created by AI assistant for redis-caching change.
  Redis cache infrastructure — stage 1 only.

  Responsibilities in this stage:
  - Lazily create a redis-py client from app config on first use.
  - Track last-known availability without probing Redis at startup/import.
  - Never require Redis to be installed or reachable for the app to start.

  Client, config signature and availability are stored per Flask application in
  ``app.extensions['redis_cache']`` so that several app instances with different
  configurations can coexist in one process without sharing state.

  No cache operations, decorators, invalidation, or metrics in this stage.
"""
from __future__ import annotations

__author__ = 'OpenSpec add-redis-caching'

# 与 app/__init__.py::apply_cache 使用的 app.extensions['cache'](注册缓存模块本身)区分开：
# 该键只存放按应用隔离的运行时状态。
EXTENSION_KEY = 'redis_cache'


def _resolve_app(app=None):
    """返回显式的 app，或当前应用上下文中的 app；都没有时返回 None。"""
    if app is not None:
        return app
    try:
        from flask import current_app
        return current_app._get_current_object()
    except Exception:
        return None


def _get_state(app, create=False):
    """返回该应用的缓存运行时状态字典。

    :param create: 为 True 时不存在则创建；否则返回 None。
    """
    if app is None:
        return None
    state = app.extensions.get(EXTENSION_KEY)
    if state is None and create:
        state = {
            'client': None,
            'config_signature': None,
            'available': None,  # None = 未知/未检查, True/False = 最近已知状态
        }
        app.extensions[EXTENSION_KEY] = state
    return state


def _config_signature(app):
    return (
        app.config.get('REDIS_URL'),
        app.config.get('CACHE_SOCKET_CONNECT_TIMEOUT', 0.2),
        app.config.get('CACHE_SOCKET_TIMEOUT', 0.2),
        app.config.get('CACHE_KEY_PREFIX', 'mini-shop:'),
        bool(app.config.get('CACHE_ENABLED', False)),
    )


def get_client(app=None):
    """Return the lazy Redis client, or None when caching is disabled/unavailable.

    Never connects at import time or during create_app(). The redis package is
    imported lazily so environments without it can still boot when caching is
    disabled. State is kept per application in ``app.extensions['redis_cache']``.
    """
    app = _resolve_app(app)
    if app is None:
        return None

    state = _get_state(app, create=True)

    if not app.config.get('CACHE_ENABLED') or not app.config.get('REDIS_URL'):
        state['available'] = False
        state['client'] = None
        state['config_signature'] = _config_signature(app)
        return None

    sig = _config_signature(app)
    if state['client'] is not None and state['config_signature'] == sig:
        return state['client']

    try:
        import redis  # lazy import: redis is optional at startup
    except Exception:
        state['client'] = None
        state['config_signature'] = sig
        state['available'] = False
        return None

    try:
        state['client'] = redis.Redis.from_url(
            app.config['REDIS_URL'],
            socket_connect_timeout=app.config.get('CACHE_SOCKET_CONNECT_TIMEOUT', 0.2),
            socket_timeout=app.config.get('CACHE_SOCKET_TIMEOUT', 0.2),
            retry_on_timeout=False,
            decode_responses=True,
        )
        state['config_signature'] = sig
        state['available'] = None  # unknown until a real operation happens in later stages
        return state['client']
    except Exception:
        state['client'] = None
        state['config_signature'] = sig
        state['available'] = False
        return None


def is_available(app=None):
    """该应用的 Redis 是否可用（未知状态按不可用处理）。"""
    state = _get_state(_resolve_app(app))
    return bool(state.get('available')) if state else False


def set_available(value, app=None):
    """记录该应用的可用状态（供后续阶段在真实操作后回填）。"""
    state = _get_state(_resolve_app(app), create=True)
    if state is not None:
        state['available'] = bool(value) if value is not None else None


def reset_client(app=None):
    """清除指定应用的缓存运行时状态，不触碰 Redis。

    :param app: 要重置的应用；省略时使用当前应用上下文。
    """
    app = _resolve_app(app)
    if app is None:
        return None
    app.extensions.pop(EXTENSION_KEY, None)
    return None
