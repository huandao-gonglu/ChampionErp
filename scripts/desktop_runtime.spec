# -*- mode: python ; coding: utf-8 -*-
"""只打包本机执行器及共享纯契约，不收集 ERP 后端或业务数据。"""
from pathlib import Path
import sys
import shutil
import os
import certifi
from PyInstaller.utils.hooks import collect_submodules, copy_metadata
root = Path(SPECPATH).parent
python_license = next((candidate for candidate in (
    Path(sys.base_prefix) / 'LICENSE.txt',
    Path(sys.base_prefix) / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'LICENSE.txt',
) if candidate.is_file()), None)
if python_license is None:
    raise RuntimeError('构建环境缺少 Python 许可证文件，请补齐运行时分发资源。')
datas = [(str(root / 'LICENSE'), '.'), (str(python_license), 'licenses/python')]
datas.append((certifi.where(), 'certifi'))
fonts = root / 'erp_web' / 'assets' / 'fonts'
datas += [(str(fonts / name), 'video-assets/fonts') for name in ('NotoSansCJKsc-Regular.otf', 'OFL.txt')]
binaries = []
for name in ('ffmpeg', 'ffprobe'):
    executable = shutil.which(name)
    if not executable:
        raise RuntimeError(f'打包视频执行器需要安装 {name}')
    binaries.append((str(Path(executable).resolve()), 'video-bin'))
# 发行环境可指定与实际二进制配套的声明。Homebrew 直接使用当前安装包的许可证。
ffmpeg_dir = Path(shutil.which('ffmpeg')).resolve().parent.parent
licenses = Path(os.environ.get('FFMPEG_LICENSE_DIR', ffmpeg_dir))
notices = [file for file in licenses.iterdir() if file.is_file() and file.name.upper().startswith(('LICENSE', 'COPYING', 'NOTICE'))]
if not notices:
    raise RuntimeError('缺少随 FFmpeg 分发的许可证，请配置 FFMPEG_LICENSE_DIR')
datas += [(str(file), 'licenses/ffmpeg') for file in notices]
for name in ('certifi', 'pydantic', 'pillow', 'opencv-python-headless', 'numpy'):
    datas += copy_metadata(name, recursive=True)
a = Analysis([str(root / 'scripts' / 'desktop_runtime_entry.py')], pathex=[str(root)],
    datas=datas, binaries=binaries, hiddenimports=collect_submodules('desktop_runtime') + collect_submodules('erp_shared'),
    excludes=['erp_web', 'sqlite3', 'pydantic_ai', 'openai', 'botocore', 'wechatbot', 'pytest', 'tkinter'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='champion-erp-runtime', console=True)
coll = COLLECT(exe, a.binaries, a.datas, name='champion-erp-runtime')
