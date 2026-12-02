"""Generate the x86 WinMM forwarders from this game's recorded system ABI."""

import argparse
import json
from pathlib import Path
import re


def generate(output):
    entries = json.loads(Path(__file__).with_name('winmm_exports.json').read_text(encoding='utf-8'))['exports']
    ordinals = [entry['ordinal'] for entry in entries]
    if len(ordinals) != len(set(ordinals)):
        raise ValueError('Duplicate WinMM export ordinal')
    names, definitions, stubs = [], ['LIBRARY winmm', 'EXPORTS'], []
    clock = None
    for index, entry in enumerate(entries):
        name, ordinal = entry['name'], entry['ordinal']
        if name is not None and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
            raise ValueError('Invalid WinMM export name')
        names.append(json.dumps(name) if name else 'nullptr')
        symbol = f'Forward{index}'
        if name == 'timeGetTime':
            clock = index
            definitions.append(f'    {name}=_ProxyClock@0 @{ordinal}')
            continue
        export = f'{name}={symbol} @{ordinal}' if name else f'{symbol} @{ordinal} NONAME'
        definitions.append('    ' + export)
        stubs.append(f'''extern "C" __declspec(naked) void {symbol}() {{
    __asm {{
        pushfd
        pushad
        push {index}
        call ResolveForward
        add esp, 4
        popad
        popfd
        jmp dword ptr [g_forwards+{4 * index}]
    }}
}}
''')
    if clock is None:
        raise ValueError('Missing timeGetTime in WinMM ABI')
    header = ['#pragma once', '#include <windows.h>', f'#define AVZH_FORWARD_COUNT {len(entries)}',
              f'#define AVZH_CLOCK_INDEX {clock}',
              'static const char* const avzh_forward_names[] = {' + ','.join(names) + '};',
              'static const WORD avzh_forward_ordinals[] = {' + ','.join(map(str, ordinals)) + '};']
    output.mkdir(parents=True, exist_ok=True)
    (output / 'forward_metadata.hpp').write_text('\n'.join(header) + '\n', encoding='ascii')
    (output / 'forward_stubs.inc').write_text('\n'.join(stubs), encoding='ascii')
    (output / 'winmm.def').write_text('\n'.join(definitions) + '\n', encoding='ascii')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    generate(parser.parse_args().output)
