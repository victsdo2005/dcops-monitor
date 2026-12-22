# -*- mode: python ; coding: utf-8 -*-
# DCOPSMonitor 打包配置（PyInstaller onedir，与原版 exe 结构一致）
# 用法：在 DCOPSMonitor-src 目录执行  python build.py  或
#       pyinstaller DCOPSMonitor.spec --noconfirm
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = [
    ('sounds', 'sounds'),
    ('config.json', '.'),
]
# playwright 需要带上内置驱动（node + driver package）
datas += collect_data_files('playwright')

hiddenimports = [
    'toast',
    'pystray',
    'pystray._util',
    'pystray._util.win32',
    'pystray._win32',
]
hiddenimports += collect_submodules('playwright')

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=['tkinter'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='DCOPSMonitor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # windowed：托盘常驻，无黑窗
    icon=None,              # 如有 .ico 可填入
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='DCOPSMonitor',
)
