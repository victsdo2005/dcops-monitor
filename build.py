"""一键打包脚本：把 DCOPSMonitor-src 打成与原版相同的 onedir 结构"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(HERE, 'dist', 'DCOPSMonitor')


def main():
    os.chdir(HERE)
    # 打包前确保 sounds/config 存在（spec 引用了它们）
    if not os.path.isdir('sounds'):
        print('!! 缺少 sounds 目录：请从现有 DCOPSMonitor 文件夹拷贝 sounds/ 到本目录')
        sys.exit(1)
    subprocess.check_call([sys.executable, '-m', 'PyInstaller',
                           'DCOPSMonitor.spec', '--noconfirm', '--clean'])
    # 校验产物
    exe = os.path.join(DIST, 'DCOPSMonitor.exe')
    internal = os.path.join(DIST, '_internal')
    assert os.path.exists(exe), 'exe 未生成'
    assert os.path.isdir(os.path.join(internal, 'playwright', 'driver')), \
        'playwright driver 未打包进去'
    # PyInstaller 6 把 datas 放进 _internal；运行时 BASE_DIR 取 exe 所在目录，
    # 与原版一致，把 sounds / config.json 再复制一份到顶层
    for name in ('sounds', 'config.json'):
        src = os.path.join(DIST, '_internal', name)
        dst = os.path.join(DIST, name)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copytree(src, dst) if os.path.isdir(src) else shutil.copy2(src, dst)
    assert os.path.isdir(os.path.join(DIST, 'sounds')), 'sounds 未打包'
    print('\n打包完成:', DIST)
    print('把整个 DCOPSMonitor 文件夹拷贝到目标机器运行即可（第一次运行会自动生成 config.json）')


if __name__ == '__main__':
    main()
