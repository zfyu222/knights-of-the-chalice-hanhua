"""Extract help captions and confirmed native labels outside the main corpus."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
import re
from struct import unpack_from

from build_text_patch import LINK, column
from extract_text import KOTC_BUILD_4198045_SHA256, PROJECT, pe_offset_for_rva
from workflow_resource_occurrences import export_occurrences, sha


EXTRA_LABELS = (
    (0x17D1E8, 'Jump', 'First line of both help history buttons: Jump Back and Jump Forward; 0x42e320 to 0x40b770.'),
    (0x17D1F0, 'Back', 'Second line of the help screen Jump Back button; 0x42e320 to 0x40b770.'),
    (0x181F2C, 'Credits', 'Main menu button listing the production team; 0x469e00 to 0x40b770.'),
    (0x181F84, 'Demo', 'Main menu button starting the playable game demo; 0x469e00 to 0x40b770.'),
    (0x181FB4, 'Exit', 'Main menu button exiting the game; 0x469e00 to 0x40b770.'),
    (0x189250, 'Click to Start', 'Opening prompt; 0x4f3230 calls formatting wrapper 0x406570.'),
    (0x1820AC, 'First character', 'Creation screen heading for party member 1; drawn at 0x46c45c.'),
    (0x1820BC, 'Second character', 'Creation screen heading for party member 2; drawn at 0x46c45c.'),
    (0x1820D0, 'Third character', 'Creation screen heading for party member 3; drawn at 0x46c45c.'),
    (0x1820E0, 'Fourth character', 'Creation screen heading for party member 4; drawn at 0x46c45c.'),
    (0x18214C, 'Roll', 'Short button for rolling a character ability score; display code near 0x46ecf0.'),
    (0x1823B8, 'Pick a Feat', 'Character creation button for selecting a feat; 0x4740ea and 0x40b770.'),
    (0x1822AC, 'Male', 'Gender choice in character creation; 0x46fd2e and 0x40b770.'),
    (0x1822C0, 'Female', 'Gender choice in character creation; 0x46ff1b and 0x40b770.'),
    (0x1824E0, 'Help', 'Button opening help in character creation and other screens; 0x4751ca and 0x40b770.'),
    (0x182290, 'one.', 'Last line of a five-line hint, drawn at 0x46f7ca: You may / swap two / abilities / and reroll / one. Only translate the final fragment, referring to one of the ability scores.'),
    (0x17D40C, 'Paralysis', 'Status label drawn at 0x43204e and 0x453147. It denotes being paralyzed.'),
    (0x17EEF4, 'Bludgeoning', 'Damage type in the weapon panel; loaded at 0x456ce7. Piercing is a separate type.'),
    (0x181540, "Warning: don't forget to use the character's @MAGIC_WAND@.", 'Battle interface reminder displayed at 0x463013. Keep the help link key unchanged.'),
    (0x18A080, 'Cloak of Displacement', 'Equipment choice in the cloak menu, drawn at 0x4fde78 and 0x4fdf62; distinct from Cloak of Blur.'),
    (0x18A0C4, 'Cloak of the Spider', 'Equipment choice in the cloak menu, drawn at 0x4fdede and 0x4fe040.'),
    (0x17E914, 'Options', 'Character sheet button opening the title menu, including save and load.'),
    (0x189644, 'Save', 'Column heading over the five selectable slots in the save screen.'),
    (0x18964C, 'Load', 'Column heading over the selectable slots in the load screen.'),
    (0x189654, 'Delete', 'Column heading for deleting a save slot; separate from the Save heading.'),
    (0x18965C, 'Empty Slot', 'Clickable unsaved slot in the save screen.'),
    (0x17E400, 'Sex:', 'Character sheet label before the gender value. Keep short to fit beside the value.'),
    (0x17D30C, 'Modifiers: Attack Roll Bonus', 'Character sheet tooltip shown over the equipped weapon attack modifier.'),
    (0x17E644, '(Leader)', 'Character sheet status for the party leader. Keep the parentheses.'),
)


def extract(game, output):
    exe_path = game / 'KOTC.exe'
    if sha(exe_path) != KOTC_BUILD_4198045_SHA256:
        raise ValueError('Unsupported native help table')
    exe = exe_path.read_bytes()
    source = PROJECT / f'{PROJECT.name}_text.csv'
    originals = column(source)
    occurrences = json.loads(source.with_suffix('.mapping.json').read_text(encoding='utf-8'))['records']
    begin = pe_offset_for_rva(exe, 0x1a0870)
    end = pe_offset_for_rva(exe, 0x1b00b8)

    titles = {}
    uses = defaultdict(list)
    for row, text in zip(occurrences, originals, strict=True):
        match = re.fullmatch(r'KOTC\.exe#help=(\d+)/title', row['resource'])
        if match is not None:
            topic, = unpack_from('<I', exe, end + 0x1604 * int(match.group(1)))
            titles[topic] = (text, row['ordinal'])
        for token in set(LINK.findall(text)):
            uses[token.upper()].append(row['ordinal'])

    rows, locations, contexts = [], [], {}
    seen_keys = set()
    for offset in range(begin, end, 40):
        key = exe[offset:offset + 36].partition(b'\0')[0].decode('cp1252').upper()
        if key in seen_keys:
            continue
        seen_keys.add(key)
        topic, = unpack_from('<I', exe, offset + 36)
        if key not in uses or topic not in titles:
            continue
        source_title, title_ordinal = titles[topic]
        if source_title.strip().upper().replace(' ', '_') == key[1:-1]:
            continue
        caption = key[1:-1].replace('_', ' ')
        locator = f'KOTC.exe#helplink={offset:#x}'
        rows.append({'resource': locator, 'source': caption})
        locations.append({'key': key, 'topic_id': topic, 'topic_title_ordinal': title_ordinal,
                          'original_offsets': [offset], 'source_occurrences': uses[key]})
        examples = []
        for ordinal in uses[key][:3]:
            text = originals[ordinal - 1]
            position = text.upper().find(key)
            examples.append(text[max(0, position - 70):position + len(key) + 70])
        contexts[str(len(rows))] = {'resource': locator, 'group': 'help links', 'text_type': 'link caption',
                                    'note': f'Topic: {source_title}. In context: ' + ' / '.join(examples)}

    for rva, label, note in EXTRA_LABELS:
        raw = label.encode('cp1252') + b'\0'
        offset = pe_offset_for_rva(exe, rva, len(raw))
        if exe[offset:offset + len(raw)] != raw:
            raise ValueError(f'Native menu label differs at {rva:#x}')
        locator = f'KOTC.exe#literal={rva:#x}'
        rows.append({'resource': locator, 'source': label})
        locations.append({'rva': rva, 'file_offset': offset})
        contexts[str(len(rows))] = {'resource': locator, 'group': 'native interface', 'text_type': 'ui', 'note': note}

    mapping = output.with_suffix('.mapping.json')
    context = output.with_suffix('.context.json')
    if context.exists():
        raise FileExistsError(context)
    export_occurrences(rows, output, mapping)
    manifest = json.loads(mapping.read_text(encoding='utf-8'))
    manifest['binary_sha256'] = KOTC_BUILD_4198045_SHA256
    for row, details in zip(manifest['records'], locations, strict=True):
        row.update(details)
    mapping.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    context.write_text(json.dumps(contexts, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return len(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', type=Path, default=PROJECT / 'Game')
    parser.add_argument('--output', type=Path, default=PROJECT / f'{PROJECT.name}_help_links_text.csv')
    args = parser.parse_args()
    print(extract(args.game, args.output))
