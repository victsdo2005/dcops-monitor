"""
打包后修复脚本：把通用 CRT（UCRT）铺进 PyInstaller 产物的 _internal 目录。

背景：
  目标机报 "Failed to load Python DLL ... python313.dll  LoadLibrary: 找不到指定的模块"，
  是因为 python313.dll 依赖的 ucrtbase.dll / api-ms-win-crt-*.dll 在目标机 System32 缺失。
  把这些 DLL 放到 _internal（与 python313.dll 同级），即可实现 app-local 部署、零外部依赖。

用法（在打包完成后执行，可一次传多个产物目录）：
  python add_ucrt.py dist/DCOPSMonitor dist/DCOPSMonitorDebug
"""

import glob
import os
import shutil
import sys

UCRT_SRC = 'C:\\Windows\\System32\\downlevel'
PATTERNS = ['ucrtbase.dll', 'api-ms-win-crt-*.dll']


def collect_sources():
    files = []
    for pat in PATTERNS:
        files.extend(glob.glob(os.path.join(UCRT_SRC, pat)))
    return sorted(set(files))


def main():
    targets = sys.argv[1:] or ['dist/DCOPSMonitor', 'dist/DCOPSMonitorDebug']
    sources = collect_sources()
    if not sources:
        print('!! 未在 %s 找到 UCRT DLL，无法补齐' % UCRT_SRC)
        sys.exit(1)
    print('UCRT 源文件 %d 个（来自 %s）' % (len(sources), UCRT_SRC))
    for pkg in targets:
        internal = os.path.join(pkg, '_internal')
        if not os.path.isdir(internal):
            print('跳过（_internal 不存在）: %s' % pkg)
            continue
        for f in sources:
            shutil.copy2(f, internal)
        print('已铺入 %d 个 UCRT DLL -> %s' % (len(sources), internal))


if __name__ == '__main__':
    main()
