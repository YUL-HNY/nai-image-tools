# -*- mode: python ; coding: utf-8 -*-
# 에셋 정리기 빌드 설정:  python -m PyInstaller --noconfirm asset_organizer.spec
a = Analysis(
    ['asset_organizer.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'pydoc', 'PySide6.QtNetwork', 'PySide6.QtQml', 'PySide6.QtQuick',
              'PySide6.QtPdf', 'PySide6.QtSvg', 'PySide6.QtOpenGL', 'numpy', 'PIL._avif',
              'PIL.ImageQt', 'PIL.ImageTk'],
    noarchive=False,
)
# 위젯 앱에는 필요 없는 큰 파일을 뺀다 (소프트웨어 OpenGL, 번역 파일)
a.binaries = [b for b in a.binaries if 'opengl32sw' not in b[0].lower()]
a.datas = [d for d in a.datas if 'translations' not in d[0].lower()]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AssetOrganizer',
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon='app.ico',
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='에셋 정리기')
