"""Install staged text assets and the verified WinMM proxy in a closed KOTC game."""

import argparse
import json
from pathlib import Path, PurePosixPath
import subprocess

from build_text_patch import PROJECT, checked_path, sha
from extract_text import KOTC_BUILD_4198045_SHA256
from install_images import digest, write_atomic


ADDED_ASSETS = {'KOTCChinese/glyphs.png', 'KOTCChinese/display_lookup.bin'}


def read_optional(path):
    return path.read_bytes() if path.is_file() else None


def game_closed():
    result = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq KOTC.exe', '/FO', 'CSV', '/NH'],
                            capture_output=True, check=True)
    if b'"kotc.exe"' in result.stdout.lower():
        raise ValueError('Close Knights of the Chalice before updating its resources')


def install(game, package, runtime, backup):
    game, package, backup = game.resolve(), package.resolve(), backup.resolve()
    if backup == game or backup.is_relative_to(game) or package == game or package.is_relative_to(game):
        raise ValueError('Stage files and backups outside the game installation')
    if sha(checked_path(game, 'KOTC.exe')) != KOTC_BUILD_4198045_SHA256:
        raise ValueError('Unsupported game build')
    game_closed()
    manifest = json.loads((package / 'build_report.json').read_text(encoding='utf-8'))
    entries = manifest['assets']
    targets = {entry['target'] for entry in entries}
    if (manifest['status'] != 'staged_for_renderer' or len(targets) != len(entries)
            or not ADDED_ASSETS <= targets or len(targets - ADDED_ASSETS) != manifest['scripts']):
        raise ValueError('Invalid staged asset manifest')
    if runtime.name.casefold() != 'winmm.dll':
        raise ValueError('Expected the built winmm.dll')
    local_binary = runtime.read_bytes()
    receipt_path = backup / 'installed.json'
    prior = json.loads(receipt_path.read_text(encoding='utf-8')) if receipt_path.exists() else {'assets': {}}
    if prior.get('game', str(game)) != str(game) or prior['assets'].keys() - (targets | {'winmm.dll'}):
        raise ValueError('The backup belongs to a different installation or patch scope')

    staged = []
    entries = [*entries, {'target': 'winmm.dll', 'sha256': digest(local_binary), 'original_sha256': None}]
    for entry in entries:
        name = entry['target']
        location = PurePosixPath(name)
        original_hash = entry['original_sha256']
        if name not in ADDED_ASSETS | {'winmm.dll'}:
            if location.parts[0] != 'Scripts' or location.suffix != '.mls' or not original_hash:
                raise ValueError(f'Unsupported patch destination: {name}')
        elif original_hash is not None:
            raise ValueError(f'Declared new runtime asset has an original: {name}')
        target, saved = checked_path(game, name), checked_path(backup, name)
        current = read_optional(target)
        output = local_binary if name == 'winmm.dll' else checked_path(package, name).read_bytes()
        if digest(output) != entry['sha256']:
            raise ValueError(f'Staged asset checksum mismatch: {name}')
        original = read_optional(saved)
        if original_hash is not None:
            original = original if original is not None else current
            if original is None or digest(original) != original_hash:
                raise ValueError(f'Original resource mismatch: {name}')
        elif original is not None:
            raise ValueError(f'Unexpected original backup for added asset: {name}')
        if current not in (original, output) and (current is None or digest(current) != prior['assets'].get(name)):
            raise ValueError(f'Unexpected existing asset: {name}')
        staged.append((name, target, saved, current, original, output))

    for _, _, saved, _, original, _ in staged:
        if original is None:
            continue
        saved.parent.mkdir(parents=True, exist_ok=True)
        if not saved.exists():
            with saved.open('xb') as handle:
                handle.write(original)
        if saved.read_bytes() != original:
            raise ValueError(f'Backup verification failed: {saved}')

    written = []
    try:
        game_closed()
        for _, target, _, current, _, output in staged:
            if read_optional(target) != current:
                raise ValueError(f'Asset changed during install: {target}')
            if output != current:
                target.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(target, output)
                written.append((target, current))
        installed = {name: sha(target) for name, target, _, _, _, _ in staged}
        if any(installed[entry['target']] != entry['sha256'] for entry in entries):
            raise ValueError('Installed text patch checksum verification failed')
        backup.mkdir(parents=True, exist_ok=True)
        receipt = {'game': str(game), 'translation_sha256': manifest['translation_sha256'], 'assets': installed}
        if 'supplemental' in manifest:
            receipt['supplemental_translation_sha256'] = manifest['supplemental']['translation_sha256']
        write_atomic(receipt_path, (json.dumps(receipt, indent=2) + '\n').encode('utf-8'))
    except Exception:
        for target, current in reversed(written):
            if current is None:
                target.unlink()
            else:
                write_atomic(target, current)
        raise
    return {'installed_files': len(installed), 'receipt': str(receipt_path)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', type=Path, default=PROJECT / 'Game')
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--backup', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(install(args.game, args.package, args.runtime, args.backup)))
