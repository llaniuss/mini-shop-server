# -*- coding: utf-8 -*-
"""
Stage 5A —— 缓存击穿(stampede)保护的单元测试。

全部使用内存假 Redis，不依赖真实 Redis/PostgreSQL；等待与并发用
「可控的假时钟 + 钩子」模拟，不引入真实线程，结果完全确定。
"""

import importlib.util
import os
import sys

import pytest


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load('_cache_stage5a', os.path.join(_REPO_ROOT, 'app', 'core', 'cache.py'))


class FakeRedis:
    """只实现击穿保护用到的方法，并暴露钩子以模拟并发时序。"""

    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.commands = []
        self.fail = False
        self.fail_release = False
        # 抢到锁之后立刻执行，用于模拟「别的请求刚好在我拿锁后写入了缓存」
        self.on_lock_acquired = None

    def _maybe_fail(self):
        if self.fail:
            raise ConnectionError('fake redis is down')

    def get(self, key):
        self.commands.append(('get', key))
        self._maybe_fail()
        return self.store.get(key)

    def set(self, key, value, nx=False, ex=None):
        self.commands.append(('set', key, nx, ex))
        self._maybe_fail()
        if nx and key in self.store:
            return None  # 锁已被别人持有
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = int(ex)
        if nx and self.on_lock_acquired is not None:
            self.on_lock_acquired(key)
        return True

    def setex(self, key, ttl, value):
        self.commands.append(('setex', key, ttl))
        self._maybe_fail()
        self.store[key] = value
        self.ttls[key] = int(ttl)
        return True

    def delete(self, *keys):
        self.commands.append(('delete',) + keys)
        self._maybe_fail()
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                self.ttls.pop(key, None)
                removed += 1
        return removed

    def incr(self, key):
        self.commands.append(('incr', key))
        self._maybe_fail()
        self.store[key] = str(int(self.store.get(key, 0)) + 1)
        return int(self.store[key])

    def mget(self, *keys):
        self.commands.append(('mget',) + tuple(keys))
        self._maybe_fail()
        return [self.store.get(key) for key in keys]

    def eval(self, script, numkeys, key, token):
        self.commands.append(('eval', key, token))
        if self.fail_release:
            raise ConnectionError('release failed')
        self._maybe_fail()
        # 与 Lua 脚本语义一致：只有 token 匹配才删除
        if self.store.get(key) == token:
            del self.store[key]
            self.ttls.pop(key, None)
            return 1
        return 0

    def scan_iter(self, match=None, count=None):
        self.commands.append(('scan_iter', match))
        self._maybe_fail()
        import fnmatch
        for key in list(self.store):
            if match is None or fnmatch.fnmatchcase(key, match):
                yield key


class FakeApp:
    def __init__(self, **cfg):
        defaults = {
            'CACHE_ENABLED': True,
            'REDIS_URL': 'redis://x/0',
            'CACHE_KEY_PREFIX': 'mini-shop:',
            'CACHE_LOCK_TTL': 5,
            'CACHE_LOCK_WAIT': 0.5,
            'CACHE_LOCK_POLL': 0.05,
        }
        defaults.update(cfg)
        self.config = defaults
        self.extensions = {}


@pytest.fixture
def client():
    return FakeRedis()


@pytest.fixture
def app(client, monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: client)
    return FakeApp()


class FakeClock:
    """替代 cache 模块里的 time：单调时钟可推进，sleep 只记录不真睡。"""

    def __init__(self):
        self.now = 1000.0
        self.slept = []
        self.on_sleep = None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(seconds)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """只替换 cache 模块内部的 time，不影响真实 time 模块。"""
    fake = FakeClock()
    monkeypatch.setattr(cm, 'time', fake)
    return fake


# ── 锁的获取与令牌 ───────────────────────────────────────────────────

def test_lock_key_is_scoped_to_the_data_key():
    assert cm.lock_key('mini-shop:products:detail:1') == 'mini-shop:products:detail:1:lock'


def test_lock_tokens_are_unique():
    tokens = {cm.new_lock_token() for _ in range(20)}
    assert len(tokens) == 20


def test_acquire_writes_token_with_nx_and_expiry(app, client):
    key = cm.make_key('products', 'detail', 1)

    status, token = cm.try_acquire_lock(key, app=app)

    assert status == cm.LOCK_ACQUIRED
    # 锁里存的必须是持有者的令牌，释放时才能比对
    assert client.store[cm.lock_key(key)] == token
    # EX 保证持有者崩溃后锁会自动过期，不会永久堵死这个 key
    assert client.ttls[cm.lock_key(key)] == 5
    assert any(cmd[0] == 'set' and cmd[2] is True for cmd in client.commands)


def test_second_acquire_is_busy_while_lock_held(app, client):
    key = cm.make_key('products', 'detail', 1)

    first_status, first_token = cm.try_acquire_lock(key, app=app)
    second_status, second_token = cm.try_acquire_lock(key, app=app)

    assert first_status == cm.LOCK_ACQUIRED
    assert second_status == cm.LOCK_BUSY
    assert first_token != second_token
    # 抢锁失败不能改动已有的锁
    assert client.store[cm.lock_key(key)] == first_token


def test_acquire_uses_configured_ttl(app, client):
    app.config['CACHE_LOCK_TTL'] = 7
    key = cm.make_key('t')
    cm.try_acquire_lock(key, app=app)
    assert client.ttls[cm.lock_key(key)] == 7


# ── 释放 ─────────────────────────────────────────────────────────────

def test_release_removes_own_lock(app, client):
    key = cm.make_key('t')
    _status, token = cm.try_acquire_lock(key, app=app)

    assert cm.release_lock(key, token, app=app) is True
    assert cm.lock_key(key) not in client.store


def test_release_keeps_lock_when_token_does_not_match(app, client):
    key = cm.make_key('t')
    _status, owner_token = cm.try_acquire_lock(key, app=app)

    # 别人拿着过期令牌来释放，不能删掉当前持有者的锁
    assert cm.release_lock(key, 'someone-else-token', app=app) is False
    assert client.store[cm.lock_key(key)] == owner_token


def test_release_without_token_is_a_noop(app, client):
    key = cm.make_key('t')
    cm.try_acquire_lock(key, app=app)
    assert cm.release_lock(key, '', app=app) is False
    assert cm.lock_key(key) in client.store


def test_release_swallows_redis_errors(app, client):
    key = cm.make_key('t')
    _status, token = cm.try_acquire_lock(key, app=app)
    client.fail_release = True

    # 释放失败只能返回 False，绝不能把异常抛给业务代码
    assert cm.release_lock(key, token, app=app) is False


def test_release_when_redis_is_down_returns_false(app, client):
    key = cm.make_key('t')
    _status, token = cm.try_acquire_lock(key, app=app)
    client.fail = True

    assert cm.release_lock(key, token, app=app) is False


# ── 锁过期与持有者崩溃后的恢复 ───────────────────────────────────────

def test_lock_expiry_allows_recovery_after_owner_failure(app, client):
    key = cm.make_key('t')

    crashed_status, _crashed_token = cm.try_acquire_lock(key, app=app, ttl=1)
    assert crashed_status == cm.LOCK_ACQUIRED
    # 持有者崩溃：既不放锁也不写缓存。模拟 TTL 到期自动删除。
    del client.store[cm.lock_key(key)]

    calls = []
    result = cm.load_with_stampede_guard(
        key, 60, lambda: calls.append(1) or {'v': 1}, app=app
    )

    assert result == {'v': 1}
    assert calls == [1]
    assert cm.cache_get(key, app=app) == {'v': 1}
    assert cm.lock_key(key) not in client.store


def test_lock_is_released_even_when_producer_raises(app, client):
    key = cm.make_key('t')

    def boom():
        raise ValueError('boom')

    with pytest.raises(ValueError):
        cm.load_with_stampede_guard(key, 60, boom, app=app)

    # finally 必须放锁，否则该 key 会被堵到 TTL 结束
    assert cm.lock_key(key) not in client.store
    # 失败时不应写入数据条目（指标计数器不属于数据缓存）
    assert key not in client.store


def test_lock_is_released_when_cache_write_fails(app, client):
    key = cm.make_key('t')
    client.fail = False

    def compute():
        return {'v': 1}

    # 让写缓存失败（模拟序列化不可写），锁仍然要释放
    original = cm.cache_set
    cm.cache_set = lambda *a, **kw: False
    try:
        result = cm.load_with_stampede_guard(key, 60, compute, app=app)
    finally:
        cm.cache_set = original

    assert result == {'v': 1}
    assert cm.lock_key(key) not in client.store


# ── 抢锁后重查缓存 ───────────────────────────────────────────────────

def test_recheck_after_acquire_returns_value_written_by_another_request(app, client):
    key = cm.make_key('t')
    calls = []

    def write_from_other_request(lock_key):
        # 模拟：我在拿锁的瞬间，另一个请求刚好写完了缓存
        if lock_key == cm.lock_key(key):
            import json
            client.store[key] = json.dumps({'v': 'other'})
            client.ttls[key] = 60

    client.on_lock_acquired = write_from_other_request

    result = cm.load_with_stampede_guard(
        key, 60, lambda: calls.append(1) or {'v': 'mine'}, app=app
    )

    # 抢到锁后必须重查，命中他人结果就不再重复计算
    assert result == {'v': 'other'}
    assert calls == []


def test_hit_path_never_takes_a_lock(app, client):
    key = cm.make_key('t')
    cm.cache_set(key, {'v': 1}, ttl=60, app=app)
    client.commands.clear()

    result = cm.load_with_stampede_guard(key, 60, lambda: pytest.fail('should not run'), app=app)

    assert result == {'v': 1}
    assert not any(cmd[0] == 'set' for cmd in client.commands)


# ── 并发请求：只重建一次 ─────────────────────────────────────────────

def test_concurrent_requests_execute_producer_once(app, client):
    key = cm.make_key('products', 'list', 1)
    calls = []

    def producer():
        calls.append(1)
        return {'items': ['a']}

    # 第 1 个请求抢锁重建，其余 4 个请求随后到达
    results = [cm.load_with_stampede_guard(key, 60, producer, app=app) for _ in range(5)]

    assert results == [{'items': ['a']}] * 5
    assert calls == [1]


def test_interleaved_contenders_wait_and_do_not_duplicate_work(app, client, clock):
    """真正的竞争时序：A 持锁计算期间，B~E 同时到达同一条过期 key。

    重叠 5 个请求：A 计算完成后写入缓存，B~E 在等待中拿到同一结果，
    producer 总共只执行一次。
    """
    key = cm.make_key('products', 'list', 1)
    produced = []
    holder = {}
    contenders = []

    def producer():
        produced.append(1)
        value = {'items': ['a']}
        holder['value'] = value
        # A 算完之后（写入缓存之前），模拟 B~E 恰好在此时并发请求同一个 key
        for _ in range(4):
            contenders.append(cm.load_with_stampede_guard(key, 60, producer, app=app))
        return value

    # 等待期间由持锁者 A 完成写入：用假时钟的 sleep 钩子模拟「结果刚刚出现」
    def publish(_seconds):
        import json
        if 'value' in holder:
            client.store[key] = json.dumps(holder['value'])
            client.ttls[key] = 60

    clock.on_sleep = publish

    first = cm.load_with_stampede_guard(key, 60, producer, app=app)

    assert first == {'items': ['a']}
    assert contenders == [{'items': ['a']}] * 4
    # 关键断言：尽管有 5 个重叠请求，producer 只被调用了一次
    assert len(produced) == 1


def test_waiting_request_returns_value_published_during_wait(app, client, clock):
    key = cm.make_key('products', 'detail', 7)
    # 模拟另一个进程正持有锁
    client.store[cm.lock_key(key)] = 'other-owner'
    client.ttls[cm.lock_key(key)] = 5

    def publish_during_wait(_seconds):
        # 等待轮询期间，锁持有者写完缓存
        import json
        client.store[key] = json.dumps({'v': 'published'})
        client.ttls[key] = 60

    clock.on_sleep = publish_during_wait
    calls = []
    result = cm.load_with_stampede_guard(key, 60, lambda: calls.append(1) or {'v': 'mine'}, app=app)

    assert result == {'v': 'published'}
    assert calls == []


def test_waiter_computes_without_overwriting_when_wait_expires(app, client):
    key = cm.make_key('products', 'detail', 7)
    app.config['CACHE_LOCK_WAIT'] = 0.05
    # 别人持有锁，且始终不写缓存
    client.store[cm.lock_key(key)] = 'other-owner'
    calls = []

    result = cm.load_with_stampede_guard(
        key, 60, lambda: calls.append('mine') or {'v': 'mine'}, app=app
    )

    # 等待超时后自己算一份返回，保证请求不失败
    assert result == {'v': 'mine'}
    assert calls == ['mine']
    # 但不得写入缓存，以免覆盖锁持有者的结果
    assert key not in client.store
    # 也不得动别人的锁
    assert client.store[cm.lock_key(key)] == 'other-owner'


def test_waiter_stops_early_when_redis_dies_mid_wait(app, client, clock):
    key = cm.make_key('products', 'detail', 9)
    app.config['CACHE_LOCK_WAIT'] = 5
    client.store[cm.lock_key(key)] = 'other-owner'

    def kill_redis(_seconds):
        client.fail = True

    clock.on_sleep = kill_redis
    calls = []

    result = cm.load_with_stampede_guard(
        key, 60, lambda: calls.append(1) or {'v': 'mine'}, app=app
    )

    # Redis 中途挂掉应立即回退，而不是空等满 5 秒
    assert result == {'v': 'mine'}
    assert calls == [1]
    assert len(clock.slept) <= 2


def test_wait_is_bounded_by_configured_deadline(app, client, clock):
    key = cm.make_key('t')
    app.config['CACHE_LOCK_WAIT'] = 0.2
    app.config['CACHE_LOCK_POLL'] = 0.05
    client.store[cm.lock_key(key)] = 'other-owner'

    cm.load_with_stampede_guard(key, 60, lambda: 'v', app=app)

    # 轮询次数受 deadline 约束（0.2 / 0.05 = 4 次），不会无限等待
    assert 1 <= len(clock.slept) <= 5
    assert all(s <= 0.05 for s in clock.slept)


def test_zero_wait_does_not_sleep(app, client, clock):
    key = cm.make_key('t')
    app.config['CACHE_LOCK_WAIT'] = 0
    client.store[cm.lock_key(key)] = 'other-owner'

    result = cm.load_with_stampede_guard(key, 60, lambda: 'computed', app=app)

    assert result == 'computed'
    assert clock.slept == []


# ── Key 之间互相独立 ─────────────────────────────────────────────────

def test_different_keys_do_not_block_each_other(app, client):
    key_a = cm.make_key('products', 'detail', 1)
    key_b = cm.make_key('products', 'detail', 2)

    status_a, token_a = cm.try_acquire_lock(key_a, app=app)
    status_b, token_b = cm.try_acquire_lock(key_b, app=app)

    assert status_a == cm.LOCK_ACQUIRED
    assert status_b == cm.LOCK_ACQUIRED
    assert token_a != token_b
    assert cm.lock_key(key_a) != cm.lock_key(key_b)


def test_cached_decorator_keys_are_independent(app, client):
    calls = []

    @cm.cached(ttl=60, key='products:detail')
    def compute(pid):
        calls.append(pid)
        return {'id': pid}

    assert compute(1) == {'id': 1}
    assert compute(2) == {'id': 2}
    assert compute(1) == {'id': 1}
    assert calls == [1, 2]


# ── 优雅降级 ─────────────────────────────────────────────────────────

def test_acquire_reports_unavailable_when_redis_down(app, client):
    client.fail = True
    status, token = cm.try_acquire_lock(cm.make_key('t'), app=app)
    assert status == cm.LOCK_UNAVAILABLE
    assert token  # 令牌照样生成，只是没用上


def test_load_falls_back_to_producer_when_redis_down(app, client):
    client.fail = True
    key = cm.make_key('t')
    calls = []

    result = cm.load_with_stampede_guard(
        key, 60, lambda: calls.append(1) or {'v': 1}, app=app
    )

    assert result == {'v': 1}
    assert calls == [1]


def test_cached_still_works_when_redis_down(app, client):
    client.fail = True
    calls = []

    @cm.cached(ttl=60, key='x')
    def compute():
        calls.append(1)
        return 'v'

    # 每次都要真正执行并返回正确结果，且不抛 Redis 异常
    assert compute() == 'v'
    assert compute() == 'v'
    assert calls == [1, 1]


def test_caching_disabled_never_locks(monkeypatch):
    disabled = FakeApp(CACHE_ENABLED=False)
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: None)
    calls = []

    status, _token = cm.try_acquire_lock('k', app=disabled)
    result = cm.load_with_stampede_guard(
        'k', 60, lambda: calls.append(1) or 'v', app=disabled
    )

    assert status == cm.LOCK_UNAVAILABLE
    assert result == 'v'
    assert calls == [1]


def test_operations_outside_app_context_do_not_raise(monkeypatch):
    monkeypatch.setattr(cm, 'get_client', lambda app_arg=None: None)
    status, _token = cm.try_acquire_lock('k')
    assert status == cm.LOCK_UNAVAILABLE
    assert cm.load_with_stampede_guard('k', 60, lambda: 'v') == 'v'
    assert cm.release_lock('k', 'token') is False
