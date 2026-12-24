"""固定动作表；不提供任意命令、脚本或业务数据库入口。"""
from dataclasses import asdict
import base64
from pathlib import Path
import shutil
import tempfile
from urllib.parse import urlsplit

from erp_shared.desktop import LocalImageEditRequest, validate_action
from . import browser_ai_runtime, collection, embedded_collection
from .browser_debug_service import browser_operation, finish_browser_session, open_auth_link_in_browser
from .cli import _cli_command_parts, _run_codex_cli_text
from .gemini_canvas_runtime import (
    GeminiCanvasProvider,
    check_canvas_connection,
    list_canvas_accounts,
    login_canvas_account,
    logout_canvas_account,
    toggle_canvas_account,
)
from .operation import remaining_seconds


def dispatch(config, operation, params):
    params = validate_action(operation, params)
    timeout = max(1, int(remaining_seconds(3600)))
    if operation.startswith('video.'):
        from .video.executor import execute_video
        return execute_video(config.directory, operation, params)
    if operation == 'config.read':
        return {'models': config.read()}
    if operation == 'config.write':
        return config.update(params['models'])
    if operation == 'canvas.accounts':
        return {'accounts': list_canvas_accounts()}
    if operation == 'canvas.account.logout':
        return logout_canvas_account(params['profile'])
    if operation == 'canvas.account.toggle':
        return toggle_canvas_account(params['profile'], params['enabled'])
    if operation == 'browser.status':
        embedded = embedded_collection.status()
        external = collection.browser_status(config)
        if not external['connected']:
            return embedded
        tabs = embedded['current_tabs'] + external['current_tabs']
        return {**external, 'current_tabs': tabs, 'tabs_count': len(tabs)}
    if operation == 'collect.read':
        if embedded_collection.is_1688_url(params['product_url'] or params['tab_url']):
            with browser_operation(config.browser_port):
                return embedded_collection.read(**params)
        return collection.read_collection(config, **params)
    if operation == 'collect.verify':
        with browser_operation(config.browser_port):
            if embedded_collection.is_1688_url(params['source_url']):
                return embedded_collection.verify(**params)
            return collection.inspect_verification(config, **params)
    if operation == 'auth.open':
        if urlsplit(params['url']).scheme not in {'http', 'https'}:
            raise ValueError('授权链接必须使用 HTTP 或 HTTPS。')
        return open_auth_link_in_browser(**params)
    model = config.model(params['model'])
    timeout = min(timeout, params.get('timeout_seconds') or timeout)
    if operation == 'cli.status':
        executable = _cli_command_parts(str(model.get('command') or 'codex'))[0]
        return {'command': str(model.get('command') or 'codex'), 'command_path': shutil.which(executable) or ''}
    if operation == 'cli.run':
        text = _run_codex_cli_text(config.directory, model, params['prompt'], timeout)
        if params['probe_image']:
            text = _inline_cli_probe_image(text, config.directory)
        return {'text': text}
    if operation in {'canvas.check', 'canvas.edit', 'canvas.account.login'}:
        return _dispatch_browser_ai(config, operation, params, model, timeout)
    port = browser_ai_runtime.browser_ai_port(model)
    profile = browser_ai_runtime.browser_ai_profile_dir(config.directory, model)
    managed = browser_ai_runtime.normalize_browser_mode(model.get('browser_mode')) == 'managed_profile'
    with browser_operation(port):
        keep_for_login = False
        try:
            result = _dispatch_browser_ai(config, operation, params, model, timeout)
            keep_for_login = operation == 'browser.ai.open' and not result['ready']
            return result
        except browser_ai_runtime.BrowserLoginRequired:
            keep_for_login = True
            raise
        finally:
            if managed and not keep_for_login:
                finish_browser_session(port, profile)


def _dispatch_browser_ai(config, operation, params, model, timeout):
    if operation == 'browser.ai.open':
        return asdict(browser_ai_runtime.open_browser_ai_page(config.directory, model, timeout))
    if operation == 'browser.ai.chat':
        return asdict(browser_ai_runtime.run_browser_ai_chat(config.directory, model, params['prompt'], timeout=timeout))
    if operation == 'canvas.check':
        checked = check_canvas_connection(config.directory, model, timeout, force_login=params['force_login'])
        ready_accounts = int(checked.get('ready_accounts') or 1) if isinstance(checked, dict) else 1
        max_concurrency = (
            int(checked.get('max_concurrency') or ready_accounts)
            if isinstance(checked, dict) and checked.get('max_concurrency') is not None
            else ready_accounts
        )
        return {
            'ok': True, 'profile_dir': '', 'browser_url': browser_ai_runtime.browser_ai_url(model),
            'port': 0, 'ready_accounts': ready_accounts, 'max_concurrency': max_concurrency,
        }
    if operation == 'canvas.account.login':
        return login_canvas_account(
            config.directory,
            model,
            profile=params['profile'],
            force_login=params['force_login'],
            check_only=params['check_only'],
            timeout=timeout,
        )
    if operation == 'canvas.edit':
        with tempfile.TemporaryDirectory(prefix='champion-canvas-') as directory:
            images = []
            for index, item in enumerate(params['images']):
                encoded = item.get('data')
                if not isinstance(encoded, str) or len(encoded) > 28 * 1024 * 1024:
                    raise ValueError('源图片无效或超过 20 MB。')
                path = Path(directory) / f'{index}.image'
                path.write_bytes(base64.b64decode(encoded, validate=True))
                images.append({'id': str(item.get('id') or ''), 'path': str(path)})
            raw_modalities = params.get('response_modalities')
            results = GeminiCanvasProvider().edit_images(LocalImageEditRequest(
                app_dir=config.directory, model=model, prompt=params['prompt'], images=images,
                mode=params['mode'], count=params['count'], timeout_seconds=timeout,
                combine_references=params['combine_references'],
                aspect_ratio=params.get('aspect_ratio', ''),
                max_output_tokens=params.get('max_output_tokens'),
                response_modalities=tuple(raw_modalities) if raw_modalities else None,
            ))
            return {'images': [{**{k: v for k, v in item.items() if k != 'bytes'},
                                'data': base64.b64encode(item['bytes']).decode('ascii')} for item in results]}
    raise ValueError('不支持的本机操作。')


def _inline_cli_probe_image(text, directory):
    """CLI 生成文件只在本机检查，后端探测不读取服务器上的同名路径。"""
    from erp_shared.ai_parsing import parse_json_text
    from urllib.parse import urlsplit, unquote
    import json
    from PIL import Image
    try:
        data = parse_json_text(text)
    except ValueError:
        # 沿用原 CLI 探测支持的 file:// 回执。
        import re
        match = re.search(r"file://[^\s)>\]\"']+", text)
        if not match:
            return text
        data = {'can_generate_image': True, 'image_path': match.group(0)}
    value = data.get('image_path') or data.get('path') or data.get('local_path')
    if not value:
        return text
    path = Path(unquote(urlsplit(value).path)) if str(value).startswith('file://') else Path(value)
    if not path.is_absolute():
        path = directory / path
    if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError('CLI 未返回可读取的图片，或图片超过 20 MB。')
    with Image.open(path) as image:
        image.verify()
    for key in ('image_path', 'path', 'local_path'):
        data.pop(key, None)
    data['image_base64'] = base64.b64encode(path.read_bytes()).decode('ascii')
    return json.dumps(data, ensure_ascii=False)
