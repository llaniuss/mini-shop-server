# _*_ coding: utf-8 _*_
"""
  Created by Allen7D on 2018/5/12.
"""
import os

from dotenv import load_dotenv
from flask import Flask
from werkzeug.exceptions import HTTPException
from sqlalchemy.exc import IntegrityError

from app.core.db import db
from app.core.auth import load_endpint_infos, mount_route_meta_to_endpoint
from app.core.redprint import RedprintAssigner
from app.core.error import APIException, ServerError, RepeatException
from app.core.logger import apply_request_log
from app.extensions.api_docs.swagger import apply_swagger
from app.extensions.default_view import apply_default_view
from app.extensions.orm_admin import apply_orm_admin

__version__ = "1.0.0"
__author__ = 'Allen7D'


def create_app():
    # 默认template_folder值就是'./templates'
    app = Flask(__name__, static_folder="./static", template_folder="./templates")

    load_config(app)
    register_blueprint(app)
    register_plugin(app)

    return app


def load_config(app):
    # 从项目根目录的 .env 文件加载环境变量(不覆盖已存在的系统环境变量)
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

    app.config.from_object('app.config.secure')
    app.config.from_object('app.config.setting')

    app.config.from_object('app.extensions.file.config')


def register_blueprint(app):
    '''注册蓝图'''
    app.config.from_object('app.extensions.api_docs.config')
    assigner = RedprintAssigner(app=app, rp_api_list=app.config['ALL_RP_API_LIST'])

    # 将红图的每个api的tag注入SWAGGER_TAGS中
    @assigner.handle_rp
    def handle_swagger_tag(api):
        app.config['SWAGGER_TAGS'].append(api.tag)

    bp_list = assigner.create_bp_list()
    for url_prefix, bp in bp_list:
        app.register_blueprint(bp, url_prefix=url_prefix)
    mount_route_meta_to_endpoint(app)
    load_endpint_infos(app)


def register_plugin(app):
    apply_json_encoder(app)  # JSON序列化
    apply_cors(app)  # 应用跨域扩展，使项目支持请求跨域
    connect_db(app)  # 连接数据库
    apply_cache(app)  # 初始化缓存模块(只读配置,不连接 Redis)
    apply_cache_warming(app)  # 登记首次请求前的缓存预热(失败不影响启动)
    handle_error(app)  # 统一处理异常

    # Debug模式(以下为非必选应用，且用户不可见)
    apply_default_view(app)  # 应用默认路由
    apply_orm_admin(app)  # 应用flask-admin, 可以进行简易的 ORM 管理
    apply_swagger(app)  # 应用flassger, 可以查阅Swagger风格的 API文档
    if app.config['DEBUG']:
        apply_request_log(app)  # 打印请求日志


def apply_json_encoder(app):
    from app.core.json_encoder import JSONEncoder
    app.json_encoder = JSONEncoder


def apply_cors(app):
    from flask_cors import CORS
    cors = CORS()
    cors.init_app(app, resources={"/*": {"origins": "*"}})


def connect_db(app):
    db.init_app(app)
    #  初始化使用
    with app.app_context():  # 手动将app推入栈
        db.create_all()  # 首次模型映射(ORM ==> SQL),若无则建表


def apply_cache(app):
    """初始化缓存模块。

    只读取配置并把 CACHE_ENABLED 归一化到 app.config，**不**建立任何 Redis 连接：
    Redis 是可选依赖，应用必须能在其不可用时正常启动。真正的懒连接发生在
    第一次缓存操作时，失败也会被上层以 fail-open 捕获。
    """
    from app.core import cache as cache_module

    enabled = bool(app.config.get('CACHE_ENABLED')) and bool(app.config.get('REDIS_URL'))
    app.config['CACHE_ENABLED'] = enabled
    if not enabled:
        app.logger.debug('cache disabled: REDIS_URL missing or CACHE_ENABLED is false')
    # 只登记可用状态查询函数，不触发连接
    app.extensions['cache'] = cache_module
    return cache_module


def apply_cache_warming(app):
    """登记「首次请求前预热缓存」的钩子。

    为什么用 before_first_request 而不是在 create_app() 里直接预热：
    - 项目锁定的 Flask 2.0.3 中 before_first_request 尚未废弃（3.0 才移除），
      它保证每个 app 实例在第一个真实请求前恰好执行一次；
    - 预热需要发起真实请求才能拿到 request.host_url，在 create_app() 阶段
      还没有任何请求上下文，只能靠猜测 host —— 那会写出永远命中不了的 key；
    - 放在首次请求时执行，可以避免拖慢 CI / 测试 / 多 worker 的启动，
      也不需要在导入期做副作用或起后台线程。

    warmup 模块自身再做一次「每实例只跑一次」的幂等保护，即使其他调用路径
    触发了预热也不会重复查库。
    """
    from app.core import warmup

    @app.before_first_request
    def _warm_cache_before_first_request():
        try:
            warmup.warm_cache(app)
        except Exception:  # 预热绝不能影响首个请求
            app.logger.warning('cache warming raised unexpectedly', exc_info=True)

    return warmup


def handle_error(app):
    @app.errorhandler(Exception)
    def framework_error(e):
        if isinstance(e, APIException):
            return e
        elif isinstance(e, HTTPException):
            return APIException(code=e.code, error_code=1007, msg=str(e.description))
        elif isinstance(e, IntegrityError) and 'duplicate key' in str(e.orig).lower():
            return RepeatException(msg='数据的unique字段重复')
        else:
            if not app.config['DEBUG']:
                return ServerError()  # 未知错误(统一为服务端异常)
            else:
                raise e