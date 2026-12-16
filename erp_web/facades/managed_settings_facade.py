"""共享配置与个人运费版本的 HTTP 适配。"""
from pydantic import ValidationError

from erp_web.context import get_context
from erp_web.schemas.managed_settings import ExchangeRateTestRequest
from erp_web.schemas.requests import RequestValidationError
from erp_web.services import onebound_quota_service
from erp_web.services.account_request import current_session


def _result(action):
    try:
        return action(), 200
    except RequestValidationError as exc:
        return {'ok': False, 'error': str(exc), 'error_code': exc.error_code}, exc.status_code
    except ValidationError:
        return {'ok': False, 'error': '设置参数无效，请检查文件、日期、地址和数值范围。'}, 400
    except FileNotFoundError:
        return {'ok': False, 'error': '运费版本文件缺失，请重新导入。'}, 400
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}, 400


def _save_managed_settings(context, body):
    store = context.config.shared_config
    previous_onebound_key = str(store.enterprise_application('onebound').get('api_key') or '').strip()
    incoming_onebound = body.get('onebound') if isinstance(body, dict) and isinstance(body.get('onebound'), dict) else None
    raw_secret = incoming_onebound.get('api_secret') if incoming_onebound else None
    submitted_secret = isinstance(raw_secret, str) and bool(raw_secret.strip())
    saved = store.save_managed_settings(body)
    saved_onebound_key = str((saved.get('onebound') or {}).get('api_key') or '').strip()
    if saved_onebound_key and (saved_onebound_key != previous_onebound_key or submitted_secret):
        onebound_quota_service.restore_key(
            context.onebound_quota,
            saved_onebound_key,
            clear_auth_block=context.external_requests.clear_auth_block,
        )
    return saved


def managed_settings_payload(body=None):
    context = get_context()
    store = context.config.shared_config
    return _result(lambda: store.managed_settings() if body is None else _save_managed_settings(context, body))


def test_exchange_rates_payload(body):
    try:
        request = ExchangeRateTestRequest.model_validate(body)
    except ValidationError:
        return {'ok': False, 'error': '请填写有效的汇率 API 地址和 1–120 秒的超时时间。'}, 400
    result = get_context().exchange_rates.probe_rates(
        request.exchange_rate_api_url,
        request.exchange_rate_timeout_seconds,
    )
    return result, 200 if result.get('ok') else 400


def tariff_settings_payload(body, *, upgrade=False):
    service = get_context().tariffs
    if upgrade:
        return _result(lambda: service.upgrade(body))
    session = current_session()
    return _result(lambda: service.import_file(body, is_admin=bool(session and session.user['role'] == 'admin')))


__all__ = ['managed_settings_payload', 'test_exchange_rates_payload', 'tariff_settings_payload']
