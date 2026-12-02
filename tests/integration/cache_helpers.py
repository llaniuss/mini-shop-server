# -*- coding: utf-8 -*-
"""
集成测试共享工具。

不发请求、不建应用，只提供「Redis 可用性探测」和「统计 SQL 次数」两个小工具，
避免在各测试文件里重复实现。
"""
import os
from contextlib import contextmanager


def redis_url():
    return os.environ.get('REDIS_URL')


def redis_available():
    """REDIS_URL 存在且能 ping 通才算可用。"""
    try:
        import redis
        url = redis_url()
        if not url:
            return False
        redis.Redis.from_url(url, socket_connect_timeout=0.5).ping()
        return True
    except Exception:
        return False


def live_services_available():
    """集成测试的前置条件：数据库 URI 与 Redis 都已就绪。"""
    return bool(os.environ.get('SQLALCHEMY_DATABASE_URI')) and redis_available()


@contextmanager
def count_statements(db):
    """在 with 块内记录所有发往数据库的 SQL 语句。"""
    from sqlalchemy import event

    statements = []

    def _before(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db.engine
    event.listen(engine, 'before_cursor_execute', _before)
    try:
        yield statements
    finally:
        event.remove(engine, 'before_cursor_execute', _before)


def count_selects(statements, table=None):
    """统计 SELECT 次数；给定 table 时只统计命中该表的语句。"""
    selects = [s for s in statements if s.lstrip().upper().startswith('SELECT')]
    if table:
        needle = table.lower()
        selects = [s for s in selects if needle in s.lower()]
    return len(selects)