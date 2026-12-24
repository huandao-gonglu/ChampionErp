"""普通业务查询组合根：只声明一次，自动生成页面路由及 AI 可发现的数据目录。"""
from erp_web.schemas.ai_sku_strategy import AI_SKU_STRATEGY_TEMPLATE_VERSION
from erp_web.schemas.business_data import BundleSimulationDataParameters, DashboardAnalyticsParameters, DraftDataParameters, DraftImageSetParameters, DraftIndexParameters, NoDataParameters, PricingDataParameters, ProductDataParameters, ProductIndexParameters
from erp_web.schemas.business_data import QuotaParameters, VideoProjectParameters, VideoTaskParameters
from erp_web.services.video_projects import project_view, task_view
from erp_web.services.video_preparation_view import draft_video_preparation
from erp_web.schemas.ozon_template_export import OzonCommissionQuery
from erp_web.schemas.collection import CollectionLinkQuery
from erp_web.schemas.sku_ocr import SkuOcrQuery
from erp_web.services.sku_ocr import product_ocr
from erp_web.schemas.managed_settings import TariffRulesQuery
from erp_web.runtime_units.draft_image_prepare import inspect_draft_image_set
from erp_web.services.catalog_query import index_payload
from erp_web.services.business_queries import BusinessQueries, BusinessQuery
from erp_web.services.dashboard_analytics import build_dashboard_analytics
from erp_web.services.bundle_simulation_data import draft_bundle_simulation_data
from erp_web.services.pricing_data import draft_pricing_data
from erp_web.services import config_queries
from erp_web.services.alibaba_authorization_service import onebound_quota_view
from erp_web.services.operation_availability import operation_availability
from erp_web.services.video_bgm_service import list_bgm_library
from erp_web.schemas.platform_query_capabilities import PublishJobsQueryRequest, PublishJobStatusQueryRequest, PublishLogsQueryRequest


def draft_content(context, request):
    content, error, _ = context.products.load_draft_content(request.draft_id)
    if error:
        raise ValueError('草稿不存在')
    return content['draft']


def product_skus(context, request):
    from erp_web.product_model.bundle_model import is_bundle_sku
    from erp_web.product_model.package_facts import resolve_packaging_profile, sku_package_states

    product, error, _ = context.products.load_required_product_from_body({'product_id': request.product_id})
    if error:
        raise ValueError('商品不存在')
    rows = []
    skus = [row for row in product.get('sku_items', []) if isinstance(row, dict)]
    selected = request.selected_sku_ids(row['id'] for row in skus)
    for row in skus:
        if row['id'] not in selected:
            continue
        resolved_profile, _ = resolve_packaging_profile(product, row)
        rows.append({
            **row,
            # 普通 SKU 也可与组合一同投影，不能根据首页是否出现子件字段判断整批。
            'is_bundle': is_bundle_sku(row),
            'bundle_components': row.get('bundle_components') or [],
            'resolved_packaging_profile': resolved_profile,
            'package_field_states': sku_package_states(row),
        })
    return {'product_id': request.product_id, 'updated_at': product['updated_at'], 'rows': rows}


BUSINESS_QUERIES = BusinessQueries((
    BusinessQuery('shipping.tariff_rules', '国际物流运费表：轻小件 Extra Small、普通件 Other 的尺寸重量售价限制、电池准入和费率；按 platform 查询。', TariffRulesQuery,
                  lambda context, request: context.tariffs.rules(request), 'rules',
                  ('id', 'carrier', 'service', 'group', 'max_g', 'max_edge_cm', 'max_sum_cm', 'price_max',
                   'price_currency', 'fixed', 'per_g', 'currency', 'step_g', 'battery', 'liquid'), permission='pricing.read', http_path='/api/shipping/tariffs/rules'),
    BusinessQuery('shipping.tariff_versions', '当前国际物流运费表来源、版本与更新状态。', NoDataParameters,
                  lambda context, _: context.tariffs.detail(), 'items', permission='pricing.read', http_path='/api/shipping/tariffs'),
    BusinessQuery('yandex.warehouses', 'Yandex 核价/刊登使用的远端发布仓、运输模式与比价物流方案。默认 pricing_options 已列出全部当前配置候选，不由本地报单收货地址决定；核对当前配置无需读取历史草稿。只读缓存，不刷新远端。', NoDataParameters,
                  lambda context, _: context.yandex_logistics.detail(), 'pricing_options', permission='pricing.read', http_path='/api/yandex/warehouses'),
    BusinessQuery('pricing.ozon_commissions', 'Ozon 导出佣金表版本、按中英俄名称检索的类型、已确认映射及目标店铺修正。只读本地表，按 category_id、type_id 和 shop 查修正。', OzonCommissionQuery,
                  lambda context, request: context.ozon_commissions.query(request), 'items', permission='pricing.read'),
    BusinessQuery('pricing.templates', '已有核价模板、固定费用及定价配置。', NoDataParameters,
                  lambda context, _: {'ok': True, **context.config.load_app_config()['pricing_templates']}, permission='pricing.read', http_path='/api/pricing/templates'),
    BusinessQuery('draft.content', '草稿完整业务资料，可展开 pricing 参数、sku_items 及已保存核价明细；不重新核价。', DraftDataParameters,
                  draft_content, '', ('draft_id', 'product_id', 'platform', 'title', 'updated_at'), permission='draft.read'),
    BusinessQuery('draft.video_preparation', '草稿的可用源片、适用图片及顺序、共用选片、SKU 例外和可复用工程。完整列表按字段读取，任务明细见 video.tasks。',
                  DraftDataParameters, draft_video_preparation, '',
                  ('draft_id', 'product_id', 'action', 'reason', 'source_count', 'image_count', 'selected', 'sku_exception_count'),
                  permission='draft.read'),
    BusinessQuery('draft.image_set', '草稿已生成套图批次（含工作台手动生成及对话生成）：返回批次状态、各共用主图与 SKU 页结果/页面 key、是否已应用到草稿，以及同草稿/同商品可用批次列表；只读不生图。', DraftImageSetParameters,
                  lambda context, request: inspect_draft_image_set(context, request.draft_id, batch_id=request.batch_id), '',
                  ('draft_id', 'has_image_set', 'batch_id', 'source', 'terminal', 'draft_busy', 'total', 'success', 'failed', 'unknown_count', 'already_applied', 'applicable_common_count', 'applicable_sku_count', 'pages', 'batches', 'product_batches'),
                  permission='draft.read'),
    BusinessQuery('draft.pricing', '逐 SKU 核价明细。shipping_summary 给出候选与决策的相对字段路径，用 fields 读取 sku_id 和这些路径即可核对物流，无需载入整份佣金回执或重复读取摘要。preview_id 读取未应用预览；历史未记录的筛选原因不能猜测。', PricingDataParameters,
                  lambda context, request: draft_pricing_data(context.products, context.pricing_cache, request), 'rows',
                  ('sku_id', 'target_key', 'applied_price', 'margin_percent', 'current_package', 'shipping_summary'), permission='pricing.read'),
    BusinessQuery('draft.bundle_simulations', '组合方案试算记录。按市场和可比组查 market_summaries、同卡选仓、候选构成、库存、包装、售价、利润、运费和过期状态。unsubmitted_sku_ids 为本次未单独试算的已选规格，旧记录可能缺失。', BundleSimulationDataParameters,
                  draft_bundle_simulation_data, 'candidates',
                  ('candidate_id', 'name', 'total_units', 'comparison_group', 'comparable_units', 'comparable_unit_label', 'available_stock', 'cost_cny', 'package_source', 'feasible', 'excluded_reason', 'quotes'),
                  permission='pricing.read'),
    BusinessQuery('product.sku_ocr', '本机识别的 SKU 原图标注。可用 params.sku_ids 限定非组合款。candidates 为本体候选 cm/kg，match_text 为去空白并合并全半角的款名比对文本，lines 含原文、置信度和坐标。pending 未识别，empty 无文字，unavailable 无可用原图。', SkuOcrQuery,
                  product_ocr, 'rows', ('sku_id', 'asset_id', 'sha256', 'status', 'candidates'), permission='product.read', not_found_status=404),
    BusinessQuery('product.skus', '商品规格、成本、本体和包装资料。is_bundle 标记 ERP 组合，bundle_components 为子件清单。按草稿已选 ID 传 params.sku_ids 可定向核对，metadata.updated_at 为商品版本。', ProductDataParameters,
                  product_skus, 'rows', ('id', 'active', 'is_bundle', 'product_dimensions', 'package_dimensions', 'packaging_profile', 'package_mode', 'rigid_capacity_ml', 'package_field_states'), permission='product.read'),
    BusinessQuery('logistics.settings', '报单货代、采购收货仓及地址配置；包含启用/默认状态和已确认物流商承接规则；用于采购/报单，不参与核价选渠道。缺少本地收货点不能据此排除核价渠道，核价发布仓见 yandex.warehouses。warehouses 为合作仓目录，carriers 为可配置枚举，不代表已经配置。只读本地缓存，不刷新远端。', NoDataParameters,
                  lambda context, _: context.fulfillment.receiving.logistics.detail(), 'addresses',
                  ('id', 'name', 'warehouse_id', 'warehouse_name', 'enabled', 'is_default', 'rules', 'remark'),
                  permission='order.read', http_path='/api/logistics/settings'),
    BusinessQuery('fulfillment.settings', '跨境巴士报单授权状态、合作渠道/仓库目录和默认报单规则；rules 是已保存规则，delivery_choices 只是订单配送来源。Yandex 另需读取 logistics.settings 的收货地址和承接规则，不能因默认规则为空认定未配置。只读本地资料，不自动报单。', NoDataParameters,
                  lambda context, _: context.fulfillment.settings(), '',
                  ('authorized', 'secret_configured', 'user_name', 'expires_at', 'rules'),
                  permission='order.read', http_path='/api/crossborderbus/settings'),
    BusinessQuery('settings.system', '系统设置：订单自动同步间隔、图片水印、微信转发类型；水印图片内容可展开，默认仅读取文字和样式。', NoDataParameters,
                  lambda context, _: context.config.system_settings(), '',
                  ('orders_auto_sync_interval_hours', 'watermark.text', 'watermark.opacity', 'watermark.size_percent', 'watermark.density', 'watermark.color', 'wechat_forward_types'),
                  http_path='/api/system-settings'),
    BusinessQuery('settings.forbidden_categories', '共享 Yandex 禁售类目名单及导入来源；按 categories 分页，未列出不等于平台允许发布。', NoDataParameters,
                  lambda context, _: context.config.forbidden_categories(), 'categories', ('category_id', 'name'), http_path='/api/system-settings/forbidden-categories'),
    BusinessQuery('settings.image_hosting', '管理员共享图片托管配置、默认目标、公开域名与最近保存的测试结果。普通账号仅只读默认目标公开状态；密钥只提供是否配置，历史测试不代表当前实时连通。', NoDataParameters,
                  lambda context, _: {'ok': True, 'image_hosting': context.config.public_image_hosting()}, 'image_hosting',
                  ('default_profile_id', 'profiles'), http_path='/api/image-hosting'),
    BusinessQuery('settings.image_presets', '套图视觉风格预设与平台默认风格：含内置及用户自定义风格、主图/副图/SKU/缺图SKU 模板与固定槽位；可按需读取用于出图选择。', NoDataParameters,
                  lambda context, _: {'ok': True, **context.config.image_presets_view(include_system_prompt=True)}, 'presets',
                  ('id', 'name', 'description', 'builtin', 'platforms', 'aspect_ratio'), http_path='/api/image-presets'),
    BusinessQuery('settings.models', '已配置 AI 模型名称、启用状态、模型类型及功能绑定；不读取密钥、命令、浏览器配置或本机文件。', NoDataParameters,
                  config_queries.model_settings, 'models', ('id', 'name', 'enabled', 'model', 'connection_type', 'capabilities')),
    BusinessQuery('settings.model_bindings', 'AI 功能与模型的绑定及生成参数；未显式绑定的功能不代表没有可用模型，运行时按模型能力选择。', NoDataParameters,
                  lambda context, request: config_queries.model_settings(context, request)['bindings']),
    BusinessQuery('settings.store', '店铺名称、平台/站点、业务仓标识、刊登默认值及本地授权状态。实际发布币种以各店铺 currency_configuration 为准，listing 只是全局默认值；不刷新授权，不提供凭据。', NoDataParameters,
                  config_queries.store_settings, 'stores'),
    BusinessQuery('settings.collection', '1688 采集自动识别偏好、Cookie 是否保存及 API 超时；配置状态不代表授权实时有效。', NoDataParameters,
                  config_queries.collection_settings),
    BusinessQuery('settings.pricing_defaults', '核价默认费用、利润率、汇率接口超时和缓存时长；不返回可能含凭据的接口地址。', NoDataParameters,
                  config_queries.pricing_defaults, permission='pricing.read'),
    BusinessQuery('settings.approval', '业务工具审批模式：ask 为询问审批，auto 为自动审批（仅本地准备类操作自动批准），full 为完全授权；只读当前保存偏好，不代表任何额外业务授权。', NoDataParameters,
                  lambda context, _: {'mode': context.config.ai_tool_approval_mode()}),
    BusinessQuery('settings.sku_strategy', '当前账号的默认商品上架经营策略（as_is 原样上架 / value_first 性价比优先 / profit_first 利润优先 / custom 自定义）及模板版本；只读偏好，不代表额外授权。', NoDataParameters,
                  lambda context, _: {**context.config.ai_sku_strategy_default(), 'template_version': AI_SKU_STRATEGY_TEMPLATE_VERSION}),
    BusinessQuery('operations.availability', '当前请求的模型与桌面能力限制；仅描述本次连接，不代表其他设备都不可用。', NoDataParameters,
                  lambda context, _: {'ok': True, **operation_availability(context.config.load_app_config())}, http_path='/api/operation-availability'),
    BusinessQuery('collection.links', '个人空间的采集 URL、添加时间、方式、最近状态与商品结果。', NoDataParameters,
                  lambda context, _: context.collection_links.list(), 'items',
                  ('id', 'url', 'createdAt', 'mode', 'status', 'title', 'productId'), permission='product.read'),
    BusinessQuery('collection.history', '指定采集链接的实际操作时间、结果和错误记录。', CollectionLinkQuery,
                  lambda context, request: context.collection_links.history(request.id), 'items', permission='product.read'),
    BusinessQuery('products.index', '当前空间商品索引，按需分页读取；按列表位置选择商品仍使用带快照的商品查询能力。', ProductIndexParameters,
                  index_payload, 'items',
                  ('id', 'product_id', 'name', 'title', 'updated_at'), permission='product.read', http_path='/api/products-index'),
    BusinessQuery('drafts.index', '草稿索引；scope 指定活动、归档或全部，按位置引用仍使用带快照的草稿查询能力。', DraftIndexParameters,
                  index_payload, 'items',
                  ('draft_id', 'product_id', 'platform', 'title', 'updated_at'), permission='draft.read', http_path='/api/drafts-index'),
    BusinessQuery('publish.logs', '本地发布日志；只读历史，日志不代表平台实时状态。', PublishLogsQueryRequest,
                  lambda context, request: {'ok': True, 'items': context.db.list_publish_logs(limit=request.limit)}, 'items',
                  permission='publish.read', http_path='/api/publish-logs'),
    BusinessQuery('publish.jobs', '发布任务分页列表，状态与平台过滤；读取不重试、不发布、不轮询。', PublishJobsQueryRequest,
                  lambda context, request: {'ok': True, **context.publishing_bus.list_jobs(**request.model_dump())}, 'items',
                  ('job_id', 'product_name', 'status', 'updated_at'),
                  permission='publish.read', http_path='/api/publish-bus/jobs'),
    BusinessQuery('publish.job', '指定发布任务的公开状态；读取不推进或重试任务。', PublishJobStatusQueryRequest,
                  lambda context, request: {'ok': True, 'job': context.publishing_bus.get_public_status(request.job_id)},
                  default_fields=('job.job_id', 'job.draft_id', 'job.product_id', 'job.product_name', 'job.status', 'job.display_status'),
                  permission='publish.read', http_path='/api/publish-bus/status', not_found_status=404),
    BusinessQuery('dashboard.analytics', '运营大屏聚合分析：三平台订单履约分布、近 7/14/30 天订单与商品产出趋势、在线商品与任务概览；仅读取本地快照，不刷新远端。',
                  DashboardAnalyticsParameters,
                  lambda context, request: build_dashboard_analytics(context, days=request.days, time_zone=request.time_zone),
                  '', ('window_days', 'order_summary', 'platform_breakdown', 'catalog_summary', 'online_summary', 'trends'),
                  permission='order.read'),
    BusinessQuery('alibaba.onebound_quota',
                  '万邦调用额度：当前账号已授权买家的余额，以及基础额度、下单收入、各类调用支出的构成；'
                  '管理员额外可见 Key 状态及全部买家，可用 entry_member_id 筛选买家流水。entries 用 entry_offset、entry_limit 分页，默认最近 500 条。只读本地账本。',
                  QuotaParameters, onebound_quota_view,
                  '', ('active_provider', 'configured', 'authorized', 'buyer', 'key'),
                  permission='order.read'),
    BusinessQuery('video.tasks', '按商品、草稿或任务编号查看视频制作进度、选材、质检和采用回执。按 offset、limit 继续。',
                  VideoTaskParameters, task_view, 'items',
                  ('draft_id', 'task_id', 'status', 'preset', 'step', 'progress', 'reason', 'video_id', 'project_id', 'adoption'),
                  permission='product.read'),
    BusinessQuery('video.project', '商品视频工程的原始素材、校对、处理选项和质检，可按字段展开字幕与时间轴。',
                  VideoProjectParameters, project_view, '',
                  ('project_id', 'project.preset', 'project.source_id', 'project.images', 'project.output_id',
                   'project.quality.passed', 'missing_images', 'missing_music'), permission='product.read'),
    BusinessQuery('video.bgm_library',
                  '商品视频可用的背景音乐列表：包含系统内置轻音乐（含管理员上传的共享音源）与当前账号上传的历史音频。',
                  NoDataParameters,
                  lambda context, _: {
                      'ok': True,
                      **list_bgm_library(
                          context.paths.data_dir / 'video_bgm',
                          shared_root=context.shared_paths.data_dir / 'video_bgm_builtin',
                      ),
                  },
                  'items', ('id', 'name', 'source', 'removable', 'duration', 'size_bytes'),
                  permission='product.read'),
))


def build_business_data_catalog(context):
    return BUSINESS_QUERIES.bind(context)


__all__ = ['BUSINESS_QUERIES', 'build_business_data_catalog']
