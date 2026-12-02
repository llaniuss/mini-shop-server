# -*- coding: utf-8 -*-
"""
Stage 6 —— 缓存性能基准测试（独立脚本，不属于生产代码）。

对比三种场景下同一个接口的响应时延：
  baseline : CACHE_ENABLED=False                （纯数据库）
  cold     : 开启缓存，但每次请求前删除目标 key   （每次都是未命中）
  warm     : 开启缓存，先预热，再连续请求        （命中）

通过真实 HTTP 调用(werkzeug 本地端口 + requests 会话)测量，包含 Flask 处理、
SQLAlchemy 查询、Redis 往返与 JSON 序列化；不含公网/客户端网络开销。

用法示例：
  set SQLALCHEMY_DATABASE_URI=postgresql+pg8000://postgres:postgres123@127.0.0.1:55432/zerd
  set REDIS_URL=redis://127.0.0.1:6379/15
  set SECRET_KEY=benchmark-secret
  uv run python benchmarks/benchmark_cache.py --iterations 50
"""
import argparse
import json
import logging
import os
import statistics
import sys
import threading
import time
from urllib.parse import urlsplit

import requests
from werkzeug.serving import make_server

# 基准测试只需要结果，屏蔽 werkzeug 的每条请求日志
logging.getLogger('werkzeug').setLevel(logging.ERROR)


def _free_port():
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    """在后台线程里跑一个真实的 WSGI 服务。"""

    def __init__(self, app):
        self.port = _free_port()
        self.host = '127.0.0.1'
        self.base_url = 'http://{0}:{1}'.format(self.host, self.port)
        self._server = make_server(self.host, self.port, app, threaded=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        # 等待端口可用，避免首个请求计入连接建立失败
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                requests.get(self.base_url + '/', timeout=0.5)
                break
            except Exception:
                time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._thread.join(timeout=5)
        return False


def _stats(samples_ms):
    ordered = sorted(samples_ms)
    n = len(ordered)
    p95_index = max(0, min(n - 1, int(round(0.95 * (n - 1)))))
    return {
        'n': n,
        'mean': statistics.mean(ordered),
        'p50': statistics.median(ordered),
        'p95': ordered[p95_index],
        'min': ordered[0],
        'max': ordered[-1],
    }


def _measure(url, headers, iterations, before_request=None, untimed_warmup=1):
    """测量单次请求耗时。

    每个场景先做 untimed_warmup 次不计时的请求，用来建立 TCP 连接与
    预热解释器路径，使三个场景在同等条件下比较（不删除/修改数据语义）。
    """
    session = requests.Session()
    samples = []
    try:
        for _ in range(max(int(untimed_warmup), 0)):
            rv = session.get(url, headers=headers, timeout=10)
            if rv.status_code != 200:
                raise RuntimeError('warmup {0} -> {1}'.format(url, rv.status_code))

        for _ in range(iterations):
            if before_request is not None:
                before_request()
            start = time.perf_counter()
            rv = session.get(url, headers=headers, timeout=10)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            if rv.status_code != 200:
                raise RuntimeError('{0} -> {1}: {2}'.format(url, rv.status_code, rv.text[:200]))
            samples.append(elapsed_ms)
    finally:
        session.close()
    return samples


def build_app(cache_enabled):
    from app import create_app
    app = create_app()
    app.config['CACHE_ENABLED'] = bool(cache_enabled)
    # 预热在这一阶段不参与测量，避免干扰首次请求
    app.config['CACHE_WARM_ENABLED'] = False
    from app.core import cache as cache_module
    cache_module.reset_client(app)
    return app


def login(base_url, account, secret):
    rv = requests.post(base_url + '/v1/token',
                       json={'account': account, 'secret': secret, 'type': 101}, timeout=10)
    rv.raise_for_status()
    token = rv.json()['data']['token']
    import base64
    raw = base64.b64encode(bytes(token + ':', 'utf-8')).decode()
    return {'Authorization': 'Basic ' + raw}


def benchmark_endpoint(app, label, path, iterations, auth=None, key_builder=None):
    """对同一个接口跑 baseline / cold / warm 三组测量。"""
    from app.core import cache as cache_module

    results = {}

    # baseline：缓存关闭
    baseline_app = build_app(cache_enabled=False)
    with Server(baseline_app) as srv:
        headers = login(srv.base_url, 'super@qq.com', '123456') if auth else {}
        samples = _measure(srv.base_url + path, headers, iterations)
        results['baseline'] = _stats(samples)

    # cold：缓存开启，每次请求前删除目标 key
    with Server(app) as srv:
        headers = login(srv.base_url, 'super@qq.com', '123456') if auth else {}
        host = srv.base_url

        def clear_key():
            if key_builder is None:
                return
            with app.app_context():
                cache_module.cache_delete(key_builder(host))

        samples = _measure(srv.base_url + path, headers, iterations, before_request=clear_key)
        results['cold'] = _stats(samples)

    # warm：缓存开启，先预热一次，再连续测量
    with Server(app) as srv:
        headers = login(srv.base_url, 'super@qq.com', '123456') if auth else {}
        warmup_rv = requests.get(srv.base_url + path, headers=headers, timeout=10)
        assert warmup_rv.status_code == 200
        samples = _measure(srv.base_url + path, headers, iterations)
        results['warm'] = _stats(samples)

    return results


def _reduction(baseline, warm):
    if baseline <= 0:
        return 0.0
    return (baseline - warm) / baseline * 100.0


def main():
    parser = argparse.ArgumentParser(description='缓存性能基准测试')
    parser.add_argument('--iterations', type=int, default=50)
    parser.add_argument('--json-out', default='')
    args = parser.parse_args()

    if not os.environ.get('SQLALCHEMY_DATABASE_URI'):
        print('缺少 SQLALCHEMY_DATABASE_URI', file=sys.stderr)
        return 2
    if not os.environ.get('REDIS_URL'):
        print('缺少 REDIS_URL', file=sys.stderr)
        return 2

    from app.core.cache import make_key

    app = build_app(cache_enabled=True)

    endpoints = [
        {
            'name': 'product_detail',
            'path': '/v1/product/1',
            'auth': False,
            'key_builder': lambda host: make_key('products', 'detail', 1, host=host),
        },
        {
            'name': 'product_list',
            'path': '/v1/product/list/by_category?category_id=3&page=1&size=10',
            'auth': True,
            # 分页参数需与请求一致
            'key_builder': lambda host: make_key(
                'products', 'list', 3, page=1, size=10, host=host),
        },
    ]

    report = {'iterations': args.iterations, 'endpoints': {}}

    for spec in endpoints:
        result = benchmark_endpoint(
            app, spec['name'], spec['path'], args.iterations,
            auth=spec['auth'], key_builder=spec['key_builder'],
        )
        report['endpoints'][spec['name']] = result

        print()
        print('=== {0} ({1}) ==='.format(spec['name'], spec['path']))
        print('{0:<10} {1:>8} {2:>10} {3:>10} {4:>10}'.format(
            'scenario', 'n', 'p50(ms)', 'p95(ms)', 'mean(ms)'))
        for scenario in ('baseline', 'cold', 'warm'):
            st = result[scenario]
            print('{0:<10} {1:>8} {2:>10.2f} {3:>10.2f} {4:>10.2f}'.format(
                scenario, st['n'], st['p50'], st['p95'], st['mean']))

        reduction_p50 = _reduction(result['baseline']['p50'], result['warm']['p50'])
        reduction_mean = _reduction(result['baseline']['mean'], result['warm']['mean'])
        result['p50_reduction_pct'] = reduction_p50
        result['mean_reduction_pct'] = reduction_mean
        print('p50 reduction (warm vs baseline): {0:.1f}%'.format(reduction_p50))
        print('mean reduction (warm vs baseline): {0:.1f}%'.format(reduction_mean))

    if args.json_out:
        with open(args.json_out, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print('\nwrote', args.json_out)

    # 清理基准测试写入的缓存(仅按数据前缀删除，绝不使用 FLUSHDB/FLUSHALL)
    with app.app_context():
        from app.core.cache import flush_data_cache
        flush_data_cache()

    return 0


if __name__ == '__main__':
    raise SystemExit(main())