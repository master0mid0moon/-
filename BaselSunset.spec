# Build on Windows: python -m PyInstaller --clean --noconfirm BaselSunset.spec
from PyInstaller.utils.hooks import collect_data_files

a = Analysis(
    ['desktop_entry.py'], pathex=[], binaries=[],
    datas=collect_data_files('tzdata'), hiddenimports=[], hookspath=[],
    hooksconfig={}, runtime_hooks=[], excludes=[], noarchive=False,
)
pyz = PYZ(a.pure)
gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name='BaselSunset',
          debug=False, strip=False, upx=False, console=False)
worker = EXE(pyz, a.scripts, [], exclude_binaries=True, name='BaselSunsetWorker',
             debug=False, strip=False, upx=False, console=True)
coll = COLLECT(gui, worker, a.binaries, a.datas,
               strip=False, upx=False, name='BaselSunset')
