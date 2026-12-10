"""按桌面发行目录内同一份最低版本策略校验新业务请求，并向在线桌面推送新版本通知。"""
import json
from pathlib import Path
import re
from threading import Lock

from erp_web.schemas.api import DesktopInstallers, DesktopUpdateNotice

RELEASES = Path('/var/www/champion-erp/desktop-updates')
VERSION = r'(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}'
CLIENT = re.compile(rf'((?:darwin|win32|linux)-(?:arm64|x64))/({VERSION})')

_POLICY_CACHE_LOCK = Lock()
_POLICY_CACHE: dict[str, tuple[int, int, int, dict]] = {}


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(map(int, value.split('.')))


def _load_policy(target: str) -> dict | None:
    policy_path = RELEASES / target / 'latest.json'
    cache_key = str(policy_path)
    try:
        stat = policy_path.stat()
    except FileNotFoundError:
        with _POLICY_CACHE_LOCK:
            _POLICY_CACHE.pop(cache_key, None)
        return None
    stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _POLICY_CACHE_LOCK:
        cached = _POLICY_CACHE.get(cache_key)
        if cached is not None and cached[:3] == stamp:
            return cached[3]
    try:
        policy = json.loads(policy_path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        with _POLICY_CACHE_LOCK:
            _POLICY_CACHE.pop(cache_key, None)
        return None
    except ValueError as error:
        raise RuntimeError('已发布的桌面版本策略无效') from error
    if not isinstance(policy, dict):
        raise RuntimeError('已发布的桌面版本策略无效')
    with _POLICY_CACHE_LOCK:
        _POLICY_CACHE[cache_key] = (*stamp, policy)
    return policy


def minimum_update(client):
    if not client:
        return None
    match = CLIENT.fullmatch(client)
    if not match:
        raise ValueError('桌面版本标识无效')
    target, version = match.groups()
    policy = _load_policy(target)
    if policy is None:
        return None
    floor = policy['minimum']
    if not isinstance(floor, str) or not re.fullmatch(VERSION, floor) or f"{policy.get('platform')}-{policy.get('arch')}" != target:
        raise RuntimeError('已发布的桌面版本策略无效')
    if _version_tuple(version) < _version_tuple(floor):
        return floor
    return None


def available_update(client: str | None) -> DesktopUpdateNotice | None:
    """检查在线桌面端是否有更高已发布版本；文件缺失或损坏时静默返回 None，不中断长轮询。"""
    if not client:
        return None
    match = CLIENT.fullmatch(client)
    if not match:
        return None
    target, current_version = match.groups()
    try:
        policy = _load_policy(target)
    except (OSError, RuntimeError, ValueError):
        return None
    if policy is None:
        return None
    version = policy.get('version')
    floor = policy.get('minimum')
    if (
        not isinstance(version, str)
        or not isinstance(floor, str)
        or not re.fullmatch(VERSION, version)
        or not re.fullmatch(VERSION, floor)
        or f"{policy.get('platform')}-{policy.get('arch')}" != target
    ):
        return None
    latest_tuple = _version_tuple(version)
    floor_tuple = _version_tuple(floor)
    current_tuple = _version_tuple(current_version)
    if floor_tuple > latest_tuple or latest_tuple <= current_tuple:
        return None
    return {
        'version': version,
        'minimum': floor,
        'required': current_tuple < floor_tuple,
    }


def available_installers() -> DesktopInstallers:
    items = []
    for platform, arch, label, suffix in (
        ('win32', 'x64', 'Windows 64 位', '.exe'),
        ('win32', 'arm64', 'Windows ARM', '.exe'),
        ('darwin', 'arm64', 'macOS Apple 芯片', '.dmg'),
        ('darwin', 'x64', 'macOS Intel 芯片', '.dmg'),
        ('linux', 'x64', 'Linux 64 位', '.AppImage'),
        ('linux', 'arm64', 'Linux ARM', '.AppImage'),
    ):
        target = f'{platform}-{arch}'
        try:
            manifest = json.loads((RELEASES / target / 'latest.json').read_text(encoding='utf-8'))
            version = manifest['version']
            filename = manifest['installer']['file']
            if (not re.fullmatch(VERSION, version) or filename != 'installer' + suffix
                    or manifest['platform'] != platform or manifest['arch'] != arch):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue
        items.append({'label': label, 'version': version, 'url': f'/desktop-updates/{target}/{version}/{filename}'})
    return {'ok': True, 'items': items}
