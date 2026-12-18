"""共享模型绑定和本机连接配置分离；本机字段只交给当前桌面 owner。"""
from erp_shared.browser_ai import resolve_local_settings
from erp_shared.desktop import LOCAL_MODEL_FIELDS, local_configuration_fingerprint
from .desktop_connection_service import call_desktop, current_desktop_connection, DesktopUnavailable


def validate_api_binding(model, saved):
    """网页可以使用已有连接，新增或改变目标必须从配置所在的桌面发起。"""
    fields = ("api_device_id", "api_connection_id", "provider_id", "base_url")
    if all(model.get(field) == saved.get(field) for field in fields):
        return
    from erp_web.context import get_context
    from erp_web.schemas.requests import RequestValidationError

    key = current_desktop_connection()
    if not key or not get_context().desktop_connections.matches_api_device(key, model["api_device_id"]):
        raise RequestValidationError("请在保存此连接的电脑上配置本机 API。", status_code=409,
                                     error_code="OPERATION_UNAVAILABLE")


def prepare_local_model(model):
    if model.get('connection_type') not in {'browser', 'cli'}:
        return model
    result = dict(model)
    reference = str(model.get('local_connection_id') or model.get('id') or '')
    if not reference:
        raise ValueError('本机模型需要稳定的模型标识。')
    if current_desktop_connection():
        saved = call_desktop('config.read', timeout=30)['models'].get(reference)
        # 另一台桌面可能尚未配置此连接，保存其他设置时保留已有绑定。
        if saved is not None or not result.get('local_config_fingerprint'):
            result['local_config_fingerprint'] = local_configuration_fingerprint(
                saved or {},
                connection_type=model.get('connection_type'),
            )
    elif not result.get('local_connection_id'):
        raise DesktopUnavailable('请在桌面端配置并测试本机模型连接。')
    result['local_connection_id'] = reference
    for key in LOCAL_MODEL_FIELDS:
        result.pop(key, None)
    return result


def local_models_view(models):
    if not current_desktop_connection():
        return models
    local = {}
    if any(model.get('connection_type') in {'browser', 'cli'} for model in models):
        local = call_desktop('config.read', timeout=15)['models']
    result = []
    for model in models:
        if model.get("api_location") == "desktop":
            from erp_web.context import get_context

            current = get_context().desktop_connections.matches_api_device(
                current_desktop_connection(), model["api_device_id"]
            )
            result.append({**model, "api_device_current": current})
            continue
        if model.get('connection_type') not in {'browser', 'cli'}:
            result.append(model)
            continue
        reference = str(model.get('local_connection_id') or model.get('id') or '')
        saved = local.get(reference)
        resolved = resolve_local_settings(model, saved)
        merged = {**model, **resolved}
        if merged.get('canvas_managed') and merged.get('canvas_url') and (saved is not None or 'browser_url' in resolved):
            merged['browser_url'] = merged['canvas_url']
        result.append(merged)
    return result
