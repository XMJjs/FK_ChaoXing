# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['solo.py'],
    pathex=[],
    binaries=[],
    datas=[('resource', 'resource'), ('solo_config_template.ini', '.'), ('VERSION', '.'), ('BUILD_NUMBER', '.')],
    hiddenimports=['tkinter', 'homework_cli', 'api.homework', 'api.ocs_matcher', 'api.ocs_match',
                   'ulearning.service',
                   'ulearning.core.apis', 'ulearning.core.logic', 'ulearning.core.schema', 'ulearning.core.utils',
                   'Crypto.Cipher.DES', 'Crypto.Util.Padding', 'machineid', 'yaml', 'questionary'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['flask', 'webapp', 'matplotlib', 'numpy', 'scipy', 'pandas'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='ChaoxingSolo',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
