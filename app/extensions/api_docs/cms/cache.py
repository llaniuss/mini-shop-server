# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2020/6/30.
  缓存管理接口的 Swagger 文档。

  说明: 命中/未命中统计只统计「应用级」缓存查询(每个逻辑查询恰好一次),
  击穿保护的锁轮询与重查不会重复计数; Redis 不可用时降级读取不计入 miss。
"""
__author__ = 'Allen7D'

# ── 接口描述：区分「清数据缓存」与「重置监控计数」───────────────────

cache_stats_note = (
    '只读接口：返回命中/未命中的累计计数、总查询数、命中率，以及 Redis 当前是否可用。'
    '不修改任何缓存数据，也不重置计数。Redis 不可用时仍返回 200，'
    '计数为 null 而不是 0（避免与「从未发生过查询」混淆）。'
)

clear_cache_note = (
    '清除已缓存的业务数据（商品、分类、轮播图、用户等响应缓存），可按 group 只清某一组；'
    '省略 group 时清除全部数据缓存。这不会重置命中/未命中计数，'
    '监控指标请使用 DELETE /cms/cache/metrics。'
)

clear_cache_metrics_note = (
    '只重置命中/未命中的监控计数，不删除任何已缓存的业务数据；'
    '清理数据缓存请使用 DELETE /cms/cache。'
)

_stats_schema = {
    "available": True,
    "hits": 120,
    "misses": 30,
    "total": 150,
    "hit_rate": 0.8,
}

cache_stats = {
    "parameters": [],
    "security": [{"basicAuth": []}],
    "responses": {
        "200": {
            "description": "缓存统计(命中/未命中/命中率/Redis 可用性)",
            "examples": {
                "application/json": {
                    "error_code": 1,
                    "msg": "success",
                    "data": _stats_schema,
                }
            },
        }
    },
}

clear_cache_metrics = {
    "parameters": [],
    "security": [{"basicAuth": []}],
    "responses": {
        "200": {
            "description": "重置命中/未命中计数(不影响已缓存的数据)",
            "examples": {
                "application/json": {
                    "error_code": 1,
                    "msg": "success",
                    "data": {"reset": True, "removed": 2, "cache_available": True},
                }
            },
        }
    },
}
