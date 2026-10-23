"""Publish only after both packages and packaged Windows checks are ready."""
import json
import os
from pathlib import Path
import subprocess

from package_release import ROOT, version


def gh(*arguments, check=True):
    return subprocess.run(['gh', *arguments], check=check, capture_output=True,
                          text=True, encoding='utf-8', errors='replace')


def main():
    tag = f'v{version()}'
    repository = os.environ['GITHUB_REPOSITORY']
    commit = os.environ['GITHUB_SHA']
    assets = [ROOT / 'release-assets' / name for name in (
        f'BaselSunset-{tag}-Python.zip', f'BaselSunset-{tag}-Windows-x64.zip',
        'SHA256SUMS.txt', 'build-info.json')]
    if not all(p.is_file() and p.stat().st_size > 0 for p in assets):
        raise RuntimeError('Both packages, checksums and build information are required')
    existing = gh('release', 'view', tag, '--repo', repository,
                  '--json', 'isDraft,targetCommitish', check=False)
    if existing.returncode == 0:
        state = json.loads(existing.stdout)
        if not state['isDraft'] or state['targetCommitish'] != commit:
            raise RuntimeError('Release already exists; increment release-version.txt instead of replacing it')
        gh('release', 'upload', tag, *map(str, assets), '--repo', repository, '--clobber')
    else:
        gh('release', 'create', tag, *map(str, assets), '--repo', repository,
           '--target', commit, '--draft', '--title', f'巴塞尔晚霞 {tag} · Windows 与 Python',
           '--notes-file', str(ROOT / 'RELEASE_NOTES.md'))
    # Draft remains private if uploading any asset failed.
    state = json.loads(gh('release', 'view', tag, '--repo', repository, '--json', 'assets').stdout)
    expected = {p.name: p.stat().st_size for p in assets}
    observed = {p['name']: p['size'] for p in state['assets']}
    if expected != observed:
        raise RuntimeError(f'Release assets do not match: {observed}')
    gh('release', 'edit', tag, '--repo', repository, '--draft=false', '--latest')
    print(f'https://github.com/{repository}/releases/tag/{tag}')


if __name__ == '__main__':
    main()
