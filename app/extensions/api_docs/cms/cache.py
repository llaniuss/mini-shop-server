# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2020/6/30.
  缓存管理接口的 Swagger 文档。

  说明: 命中/未命中统计只统计「应用级」缓存查询(每个逻辑查询恰好一次),
  击穿保护的锁轮询与重查不会重复计数; Redis 不可用时降级读取不计入 miss。
"""
__author__ = 'Allen7D'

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
