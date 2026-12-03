"""Stage aligned KOTC translations, an offline glyph atlas, and lookup data."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from struct import pack, unpack_from

from extract_text import PROJECT, pe_offset_for_rva, script_fields
from workflow_resource_occurrences import column, sha, text_sha


LEADS = tuple(n for n in range(0x80, 0xC0) if n != 0xA3)
TRAILS = range(0xC0, 0x100)
CELL = 32
LINK = re.compile(r'@[^@\r\n]{1,100}@')
ALLOWED_CONTROL = '\t\n\r'
# This supplemental label was already independently reviewed in the main corpus.
# Keep the main translation for its shared display address.
MAIN_NATIVE_OVERLAP = 'KOTC.exe#literal=0x181540'
NAME_TEMPLATE = 0xFFFFFFFE


def game_literal(char):
    return char == '£' or ' ' <= char <= '~' or char in ALLOWED_CONTROL


def make_codes(texts):
    alphabet = sorted({char for text in texts for char in text if not game_literal(char)})
    if any(ord(char) < 32 or 0x7F <= ord(char) < 0xA0 for char in alphabet):
        raise ValueError('Unsupported control character in translation')
    codes = [bytes((lead, trail)) for lead in LEADS for trail in TRAILS]
    if len(alphabet) > len(codes):
        raise ValueError(f'{len(alphabet)} distinct glyphs exceed the {len(codes)} supported slots')
    return dict(zip(alphabet, codes[:len(alphabet)], strict=True))


def encode(text, codes):
    return b''.join(c.encode('cp1252') if game_literal(c) else codes[c] for c in text)


def checked_path(root, name):
    relative = PurePosixPath(name)
    if relative.is_absolute() or not relative.parts or '..' in relative.parts or ':' in name or '\\' in name:
        raise ValueError(f'Unsafe resource path: {name}')
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f'Resource redirects outside its root: {name}')
    return path


def rewrite_script(data, updates):
    updated = bytearray(data)
    for record, encoded in reversed(sorted(updates, key=lambda item: item[0]['file_offset'])):
        offset, length = record['file_offset'], record['byte_length']
        length_offset = record['length_offset']
        if length_offset != offset - 4 or unpack_from('<I', data, length_offset)[0] != length + 1:
            raise ValueError(f'Mismatched script string length at {offset:#x}')
        updated[length_offset:offset + length + 1] = pack('<I', len(encoded) + 1) + encoded + b'\0'
    readback = {locator: raw for locator, raw, _ in script_fields(updated)}
    for record, encoded in updates:
        locator = record['resource'].partition('#')[2]
        if readback.get(locator) != encoded:
            raise ValueError(f'Script readback mismatch: {record["resource"]}')
    return updated


def write_atlas(path, codes, font_path):
    if not codes:
        return
    from PIL import Image, ImageDraw, ImageFont

    # Power-of-two dimensions prevent D3DX's default loader from rescaling the cells.
    rows = (len(codes) + len(TRAILS) - 1) // len(TRAILS)
    image = Image.new('RGBA', (len(TRAILS) * CELL, (1 << (rows - 1).bit_length()) * CELL))
    font = ImageFont.truetype(str(font_path), 27)
    try:
        axes = font.get_variation_axes()
    except OSError:
        axes = []
    if axes:
        font.set_variation_by_axes([min(axes[0]['maximum'], 700)] + [axis['default'] for axis in axes[1:]])
    draw = ImageDraw.Draw(image)
    for index, char in enumerate(codes):
        left, top, right, bottom = font.getbbox(char)
        x, y = (index % len(TRAILS)) * CELL, (index // len(TRAILS)) * CELL
        draw.text((x + (CELL - right + left) // 2 - left, y + (CELL - bottom + top) // 2 - top),
                  char, fill=(255, 255, 255, 255), font=font, stroke_width=1, stroke_fill=(0, 0, 0, 255))
    image.save(path)


def help_link_labels(exe, rows, originals, translations, codes, captions):
    """Compile source-bound captions and reuse titles where the English labels match."""
    begin, end = 0x1A0870, 0x1B00B8
    offset = pe_offset_for_rva(exe, begin, end - begin)
    help_ids = pe_offset_for_rva(exe, end)
    titles = {}
    for record in rows:
        match = re.fullmatch(r'KOTC\.exe#help=(\d+)/title', record['resource'])
        if match is None:
            continue
        n = record['ordinal'] - 1
        original, target = originals[n], translations[n]
        if original == target or '@' in target or '\r' in target or '\n' in target:
            continue
        identifier, = unpack_from('<I', exe, help_ids + 0x1604 * int(match.group(1)))
        titles[identifier] = (original, target)
    candidates = defaultdict(dict)
    seen_keys = set()
    for slot in range(offset, offset + end - begin, 40):
        original = exe[slot:slot + 36].partition(b'\0')[0].upper()
        if not re.fullmatch(rb'@[\x21-\x3f\x41-\x7e]+@', original):
            continue
        identifier, = unpack_from('<I', exe, slot + 36)
        if original in seen_keys:
            continue
        seen_keys.add(original)
        translated_caption = captions.get(slot)
        if translated_caption is not None:
            key, topic, target = translated_caption
            if key.encode('ascii') != original or topic != identifier:
                raise ValueError(f'Help link mapping differs from binary at {slot:#x}')
        elif identifier in titles:
            title, target = titles[identifier]
            if title.strip().upper().replace(' ', '_') != original[1:-1].decode('ascii'):
                continue
        else:
            continue
        encoded = encode(target.strip().replace(' ', '_'), codes)
        if (2 <= len(encoded) <= 36 and any(o >= 0x80 for o in encoded)
                and all((o >= 0x80 and o != 0xa3) or (0x21 <= o < 0x7f and o not in b'@|') for o in encoded)):
            candidates[b'@' + encoded + b'@'][original] = identifier
    localized = []
    occupied = set(candidates)
    for target, keys in candidates.items():
        by_topic = defaultdict(list)
        for key, topic in keys.items():
            by_topic[topic].append(key)
        # Native text rendering skips underscores. When a caption is shared by
        # multiple topics, reserve distinct keys without changing the wording.
        alias = target
        for index, topic_keys in enumerate(by_topic.values()):
            if index:
                while alias in occupied:
                    alias = alias[:-1] + b'_@'
                occupied.add(alias)
            localized.extend({'resource': 'help-link-display', 'rva': 0xFFFFFFFF,
                              'source_hex': key.hex(), 'target_hex': alias.hex()} for key in topic_keys)
    return localized


def supplemental_captions(translated):
    if translated is None:
        return {}, []
    source = PROJECT / f'{PROJECT.name}_help_links_text.csv'
    mapping = json.loads(source.with_suffix('.mapping.json').read_text(encoding='utf-8'))
    originals, targets = column(source), column(translated)
    if mapping['source_sha256'] != sha(source) or len(originals) != len(targets) or len(originals) != len(mapping['records']):
        raise ValueError('Help caption translation and source mapping do not align')
    captions, labels = {}, []
    for ordinal, (record, original, target) in enumerate(zip(mapping['records'], originals, targets, strict=True), 1):
        if (record['ordinal'] != ordinal or record['source_sha256'] != text_sha(original) or not target.strip()
                or sorted(LINK.findall(target)) != sorted(LINK.findall(original))
                or target.count('£') != original.count('£')):
            raise ValueError(f'Invalid caption occurrence {ordinal}')
        if 'rva' in record:
            labels.append((record, original, target))
            continue
        for offset in record['original_offsets']:
            if offset in captions:
                raise ValueError(f'Duplicate caption offset {offset:#x}')
            captions[offset] = (record['key'], record['topic_id'], target)
    return captions, labels


DESCRIPTION_RESOURCE = re.compile(
    r'(Item1\.iml|SaveGame/(?:Demo|Full)Version/0/(?:SaveChar\.cml|SaveWeapon\.wml))'
    r'#record=\d+/description'
)


def unify_descriptions(rows):
    """Reuse a single rendering for identical descriptions in the same resource family."""
    by_source = defaultdict(list)
    for row in rows:
        by_source[row['source_hex']].append(row)
    resolved = []
    for matches in by_source.values():
        if len({row['target_hex'] for row in matches}) < 2:
            continue
        resources = [DESCRIPTION_RESOURCE.fullmatch(row['resource']) for row in matches]
        if any(resource is None for resource in resources):
            continue
        if len({resource[1].rsplit('/', 1)[-1] for resource in resources}) != 1:
            continue
        chosen = matches[0]
        resolved.append({'resource': chosen['resource'], 'occurrences': len(matches)})
        for row in matches:
            row['target_hex'] = chosen['target_hex']
    return resolved


def build(game, source, translated, mapping, output, font, help_translated=None):
    game, output = game.resolve(), output.resolve()
    if output == game or output.is_relative_to(game) or output.exists():
        raise ValueError('Use a new staging directory outside the game installation')
    originals, translations = column(source), column(translated)
    manifest = json.loads(mapping.read_text(encoding='utf-8'))
    records = manifest['records']
    if manifest['source_sha256'] != sha(source) or len(originals) != len(translations) or len(records) != len(originals):
        raise ValueError('Source, occurrence mapping and translations do not align')
    captions, labels = supplemental_captions(help_translated)
    feedback = json.loads((PROJECT / 'feedback-display.json').read_text(encoding='utf-8'))
    codes = make_codes([*translations, *(item[2] for item in captions.values()),
                        *(item[2] for item in labels), *(row['target'] for row in feedback)])
    resources = defaultdict(list)
    for n, (record, original, target) in enumerate(zip(records, originals, translations, strict=True), 1):
        if record['ordinal'] != n or record['source_sha256'] != text_sha(original):
            raise ValueError(f'Source occurrence {n} changed')
        if not target.strip() or sorted(LINK.findall(target)) != sorted(LINK.findall(original)) or target.count('£') != original.count('£'):
            raise ValueError(f'Translation changes protected syntax or is empty at occurrence {n}')
        path, separator, locator = record['resource'].partition('#')
        if not separator or not locator:
            raise ValueError(f'Missing resource locator at occurrence {n}')
        resources[path].append((record, original, encode(target, codes)))

    if resources.keys() - manifest['files'].keys():
        raise ValueError('Occurrence refers to an unmapped source file')
    staged_scripts, runtime_rows = {}, []
    native_sources = {}
    localized_links = []
    for name, reference in manifest['files'].items():
        rows = resources.get(name, [])
        data = checked_path(game, name).read_bytes()
        if len(data) != reference['size'] or hashlib.sha256(data).hexdigest() != reference['sha256']:
            raise ValueError(f'{name} differs from the extracted Steam build')
        for record, original, encoded in rows:
            offset, length = record['file_offset'], record['byte_length']
            raw = original.encode('cp1252')
            if offset < 0 or len(raw) != length or data[offset:offset + length + 1] != raw + b'\0':
                raise ValueError(f'Source byte mismatch: {record["resource"]}')
            if not name.endswith('.mls') and encoded != raw:
                runtime_rows.append({'resource': record['resource'], 'rva': record.get('rva'),
                                     'source_hex': raw.hex(), 'target_hex': encoded.hex()})
            if name == 'KOTC.exe' and record.get('rva'):
                native_sources[record['rva']] = (record['resource'], raw)
        if name.endswith('.mls'):
            updates = [(record, encoded) for record, original, encoded in rows if encoded != original.encode('cp1252')]
            if updates:
                staged_scripts[name] = rewrite_script(data, updates)
        elif name == 'KOTC.exe':
            exe = data
            localized_links = help_link_labels(data, records, originals, translations, codes, captions)
            for record, original, target in labels:
                raw = original.encode('cp1252')
                offset = pe_offset_for_rva(data, record['rva'], len(raw) + 1)
                if offset != record['file_offset'] or data[offset:offset + len(raw) + 1] != raw + b'\0':
                    raise ValueError(f'Supplemental native label differs: {record["resource"]}')
                if record['rva'] in native_sources:
                    if (record['resource'] == MAIN_NATIVE_OVERLAP
                            and native_sources[record['rva']] == (MAIN_NATIVE_OVERLAP, raw)):
                        continue
                    raise ValueError(f'Unresolved supplemental native label overlap: {record["resource"]}')
                if target != original:
                    runtime_rows.append({'resource': record['resource'], 'rva': record['rva'],
                                         'source_hex': raw.hex(), 'target_hex': encode(target, codes).hex()})

    native_addresses = {row['rva'] for row in runtime_rows if row['rva']}
    for row in feedback:
        raw = row['source'].encode('cp1252')
        rva = row.get('rva', 0)
        kind = row['kind']
        if rva:
            offset = pe_offset_for_rva(exe, rva, len(raw) + 1)
            if exe[offset:offset + len(raw) + 1] != raw + b'\0' or rva in native_addresses:
                raise ValueError(f'Feedback text has a changed or occupied RVA: {rva:#x}')
            native_addresses.add(rva)
        target = encode(row['target'], codes)
        runtime_rows.append({'resource': f'feedback-display:{rva:#x}:{kind}',
                             'rva': NAME_TEMPLATE if kind == 'name_template' else rva,
                             'source_hex': raw.hex(), 'target_hex': target.hex()})
    unified = unify_descriptions(runtime_rows)
    output.mkdir(parents=True)
    for name, data in staged_scripts.items():
        path = checked_path(output, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    resources_dir = output / 'KOTCChinese'
    resources_dir.mkdir()
    write_atlas(resources_dir / 'glyphs.png', codes, font)
    write_lookup(resources_dir / 'display_lookup.bin', len(codes), runtime_rows + localized_links)
    (resources_dir / 'display_lookup.json').write_text(json.dumps(runtime_rows + localized_links, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    assets = [{'target': name, 'sha256': sha(output / name), 'original_sha256': manifest['files'][name]['sha256']}
              for name in staged_scripts]
    for name in ('KOTCChinese/glyphs.png', 'KOTCChinese/display_lookup.bin'):
        if (output / name).is_file():
            assets.append({'target': name, 'sha256': sha(output / name), 'original_sha256': None})
    report = {'status': 'staged_for_renderer', 'source_sha256': sha(source), 'translation_sha256': sha(translated),
              'font_sha256': sha(font), 'record_count': len(records), 'source_files_checked': len(manifest['files']),
              'scripts': len(staged_scripts), 'lookup_records': len(runtime_rows), 'help_links': len(localized_links),
              'glyph_count': len(codes), 'unified_descriptions': len(unified), 'assets': assets}
    if unified:
        report['unified_description_sources'] = unified
    if help_translated is not None:
        emitted = {bytes.fromhex(row['source_hex']).decode('ascii') for row in localized_links}
        supplemental_keys = {key for key, _, _ in captions.values()}
        report['supplemental'] = {
            'source_sha256': sha(PROJECT / f'{PROJECT.name}_help_links_text.csv'),
            'translation_sha256': sha(help_translated),
            'help_links': len(supplemental_keys & emitted),
            'help_links_without_translated_caption': sorted(supplemental_keys - emitted),
            'native_labels': sum(original != target and record['rva'] not in native_sources
                                 for record, original, target in labels),
        }
    (output / 'build_report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def write_lookup(path, glyph_count, rows):
    """Enforce the same table limits and uniqueness rules as the native loader."""
    if glyph_count > 4032 or len(rows) > 20000:
        raise ValueError('Lookup exceeds renderer capacity')
    native_addresses, help_keys = set(), set()
    with path.open('wb') as table:
        table.write(pack('<4sII', b'KTL1', glyph_count, len(rows)))
        for row in rows:
            address = row['rva'] or 0
            source = bytes.fromhex(row['source_hex'])
            target = bytes.fromhex(row['target_hex'])
            if not (0 < len(source) <= 10000 and 0 < len(target) <= 20000) or b'\0' in source or b'\0' in target:
                raise ValueError(f'Invalid lookup text: {row["resource"]}')
            if address == NAME_TEMPLATE:
                if any(value.count(b'%s') != 1 for value in (source, target)):
                    raise ValueError('Name templates must preserve one %s placeholder')
            elif address == 0xFFFFFFFF:
                if source in help_keys or any(not (s.startswith(b'@') and s.endswith(b'@'))
                                              for s in (source, target)):
                    raise ValueError(f'Invalid or duplicate help key: {source!r}')
                help_keys.add(source)
            elif address:
                if address in native_addresses:
                    raise ValueError(f'Duplicate native lookup address: {address:#x}')
                native_addresses.add(address)
            table.write(pack('<III', address, len(source), len(target)))
            table.write(source)
            table.write(target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', type=Path, default=PROJECT / 'Game')
    parser.add_argument('--translation', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--font', type=Path, default=PROJECT.parents[1] / 'Tools/Fonts/NotoSC/NotoSansSC-variable.ttf')
    parser.add_argument('--help-link-translation', type=Path)
    args = parser.parse_args()
    source = PROJECT / f'{PROJECT.name}_text.csv'
    result = build(args.game, source, args.translation, source.with_suffix('.mapping.json'), args.output, args.font,
                   args.help_link_translation)
    print(json.dumps({key: value for key, value in result.items()
                      if key not in ('assets', 'unified_description_sources')}))
