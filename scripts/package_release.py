"""Create allowlisted source and Windows archives, without user/weather data."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_FILES = (
    'launch_gui.py', 'basel_sunset.py', 'ensemble_forecast.py', 'weekly_forecast.py',
    'twilight_timing.py', 'history_store.py', 'scoring_profiles.py',
    'model_explanations.py', 'formula_reference.py', 'app_runtime.py',
    'desktop_entry.py', 'release_smoke.py',
)
DOCUMENTS = ('README.md', 'MODEL_FORMULAS_中文.md', 'SOURCES.txt', 'WINDOWS_使用说明.txt')
BUILD_FILES = (
    'requirements.txt', 'requirements-build.txt', 'start_windows.bat',
    'BaselSunset.spec', 'release-version.txt', 'RELEASE_NOTES.md', 'BUILDING.md',
    '.github/workflows/release.yml', 'scripts/package_release.py',
    'scripts/publish_release.py',
)


def version():
    value = (ROOT / 'release-version.txt').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError('Use a numeric major.minor.patch release version')
    return value


def archive(path, entries, prefix):
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for source, relative in entries:
            output.write(source, f'{prefix}/{relative}')
    with zipfile.ZipFile(path) as check:
        if check.testzip() is not None:
            raise RuntimeError(f'Invalid ZIP: {path}')


def source_archive(destination):
    names = [*RUNTIME_FILES, *DOCUMENTS, *BUILD_FILES, '.gitignore']
    names += [str(p.relative_to(ROOT)).replace('\\', '/')
              for p in sorted((ROOT / 'tests').glob('test_*.py'))]
    target = destination / f'BaselSunset-v{version()}-Python.zip'
    archive(target, [(ROOT / name, name) for name in names], 'BaselSunset-Python')
    return target


def third_party_licenses(bundle):
    destination = bundle / 'ThirdPartyLicenses'
    destination.mkdir(exist_ok=True)
    for package in ('tzdata', 'pyinstaller'):
        distribution = importlib.metadata.distribution(package)
        for item in distribution.files or ():
            if any(word in item.name.lower() for word in ('license', 'copying')):
                source = Path(distribution.locate_file(item))
                if source.is_file():
                    target = destination / package / Path(str(item)).name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
    candidates = [Path(sys.base_prefix) / 'LICENSE.txt', Path(sys.base_prefix) / 'LICENSE']
    python_license = next((p for p in candidates if p.is_file()), None)
    if python_license is None:
        raise FileNotFoundError('Python license was not found in the build environment')
    shutil.copy2(python_license, destination / 'Python-LICENSE.txt')
    for component in ('tcl8.6', 'tk8.6'):
        license_path = Path(sys.base_prefix) / 'tcl' / component / 'license.terms'
        if license_path.is_file():
            shutil.copy2(license_path, destination / f'{component}-license.txt')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-only', action='store_true')
    args = parser.parse_args()
    destination = ROOT / 'release-assets'
    destination.mkdir(exist_ok=True)
    files = [source_archive(destination)]
    if not args.source_only:
        if sys.platform != 'win32':
            raise RuntimeError('Build the Windows executable on Windows')
        smoke = json.loads((ROOT / 'release-smoke.json').read_text(encoding='utf-8'))
        if smoke.get('ok') is not True:
            raise RuntimeError('Packaged application smoke test did not pass')
        bundle = ROOT / 'dist' / 'BaselSunset'
        for required in ('BaselSunset.exe', 'BaselSunsetWorker.exe', '_internal'):
            if not (bundle / required).exists():
                raise FileNotFoundError(required)
        for name in DOCUMENTS:
            shutil.copy2(ROOT / name, bundle / name)
        third_party_licenses(bundle)
        windows_zip = destination / f'BaselSunset-v{version()}-Windows-x64.zip'
        archive(windows_zip, [(p, p.relative_to(bundle).as_posix())
                             for p in sorted(bundle.rglob('*')) if p.is_file()], 'BaselSunset')
        files.append(windows_zip)
        info = {
            'version': version(), 'commit': os.environ.get('GITHUB_SHA', ''),
            'python': platform.python_version(), 'platform': platform.platform(),
            'architecture': platform.machine(),
            'pyinstaller': importlib.metadata.version('pyinstaller'),
            'tzdata': importlib.metadata.version('tzdata'),
            'source_tests': 'Passed before building', 'packaged_application': smoke,
            'note': 'Offline software checks; not a validation of live forecast accuracy.',
        }
        info_path = destination / 'build-info.json'
        info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
        files.append(info_path)
    sums = '\n'.join(f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}' for path in files)
    (destination / 'SHA256SUMS.txt').write_text(sums + '\n', encoding='utf-8')
    for path in files:
        print(f'{path.name}: {path.stat().st_size:,} bytes')


if __name__ == '__main__':
    main()
