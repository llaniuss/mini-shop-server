# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/4/2.
  Flask 对配置项的限制，你必须保证命名全都大写，才能注入到current_app.config中
"""
import os

from app.libs.enums import ClientTypeEnum

__author__ = 'Allen7D'

'''
应用于Swagger的URL，会自动添加协议前缀(http://或者https://)，因为会切换协议前缀
'''
SERVER_URL = 'server.mini-shop.ivinetrue.com'  # 外部（云服务器）地址
# 所有红图的路径
API_PATH = 'app.api'
# all api by module(version)
# 可以控制Swagger API文档的显示顺序
ALL_RP_API_LIST = \
    ['v1-token'] + \
    ['cms-admin', 'cms-group', 'cms-auth', 'cms-menu', 'cms-element', 'cms-route', 'cms-oper_log', 'cms-login_log'] + \
    ['cms-file'] + \
    ['v1-user', 'v1-address',
     'v1-banner', 'v1-theme', 'v1-category', 'v1-product', 'v1-order', 'v1-pay'] + \
    ['cms-user', 'cms-article'] + \
    ['cms-order', 'cms-banner', 'cms-banner_item'] + \
    ['cms-notice', 'cms-dict_type', 'cms-dict', 'cms-config', 'cms-server', 'cms-cache']

# 所有endpoint的meta信息
EP_META = {}
EP_INFO_LIST = []
EP_INFOS = {}

# 分页配置
PAGE_DEFAULT = 1
SIZE_DEFAULT = 10

# 登录类型(站内)
CLINET_INNER_TYPES = (ClientTypeEnum.USERNAME, ClientTypeEnum.EMAIL, ClientTypeEnum.MOBILE)

# ===== 缓存配置 =====
# 总开关; 为 False 或 REDIS_URL 为空时, 所有缓存操作退化为直读数据库
CACHE_ENABLED = True
# Key 前缀(避免与同一 Redis 库里其他应用的 key 冲突)
CACHE_KEY_PREFIX = 'mini-shop:'
# 连接与读写超时(秒), 故意设得很短: 缓存不可用时不能拖慢请求
CACHE_SOCKET_CONNECT_TIMEOUT = 0.2
CACHE_SOCKET_TIMEOUT = 0.2
# 各类数据的 TTL(秒), 与任务书要求的 TTL 一一对应
CACHE_TTL_PRODUCT_LIST = 5 * 60           # 商品列表: 5 分钟
CACHE_TTL_PRODUCT_DETAIL = 10 * 60        # 商品详情: 10 分钟
CACHE_TTL_CATEGORY = 30 * 60              # 分类及层级: 30 分钟
CACHE_TTL_BANNER = 15 * 60                # 轮播图: 15 分钟
CACHE_TTL_USER = 60 * 60                  # 用户数据: 1 小时
CACHE_TTL_HOT_PRODUCT = 60 * 60           # 热门商品: 更长的 TTL
# 击穿保护(同一 key 同时只让一个请求重建)
CACHE_LOCK_TTL = 5                        # 锁的存活秒数; 持有者崩溃后会自动过期
CACHE_LOCK_WAIT = 1.0                     # 未抢到锁的请求最多等待几秒
CACHE_LOCK_POLL = 0.05                    # 等待期间轮询缓存结果的间隔(秒)
# 启动预热(首次请求前执行一次, best-effort, 失败不影响服务)
CACHE_WARM_ENABLED = os.environ.get('CACHE_WARM_ENABLED', 'true').lower() not in ('0', 'false', 'no', '')
# 必须填写 Flask 实际看到的 request.host_url(含 scheme 与端口), 可带协议也可只写 host:port。
# 缓存 key 与图片 URL 都按请求 host 区分, 因此 host 不一致的预热条目永远不会被命中。
# 本项目未配置 ProxyFix: 即使有终止 TLS 的反向代理, Flask 看到的仍是 http://host:port。
# 留空则跳过预热, 而不是写出一个没人会读的 host 条目。
CACHE_WARM_HOST = os.environ.get('CACHE_WARM_HOST', '')
# 预热边界: 最多预热多少个类别的商品列表第一页 / 多少个已存在的 banner
# (Banner 模型没有 active/status 字段, 因此只能预热「已存在」的前 N 个, 无法挑选启用状态)
CACHE_WARM_PRODUCT_PAGES = 1
CACHE_WARM_CATEGORY_LIMIT = 10
CACHE_WARM_BANNER_LIMIT = 5
