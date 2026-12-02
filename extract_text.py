"""Export player-facing fields from the shipped KOTC script and lookup tables."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from struct import unpack_from

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT.parents[1] / "Tools" / "localization"))
from workflow_resource_occurrences import export_occurrences, sha

DISPLAY_OPS = {
    11: {0: "message", 1: "choice"},
    12: {0: "message", 1: "choice", 2: "choice"},
    13: {0: "message", 1: "choice", 2: "choice", 3: "choice"},
    90: {1: "dialogue", **dict.fromkeys(range(2, 7), "choice")},
    95: {1: "journal"},
    100: {1: "dialogue", **dict.fromkeys(range(3, 8), "choice")},
}

KOTC_BUILD_4198045_SHA256 = "4789aa1a237e8190224577cd24bd064fabc80f46007c787f9aea6985c4c032a9"


def script_fields(data):
    count, = unpack_from("<I", data)
    offset = 4
    for instruction in range(count):
        opcode, argc = unpack_from("<II", data, offset)
        offset += 8
        for argument in range(argc):
            kind, value = unpack_from("<II", data, offset)
            offset += 8
            if kind in (2, 3, 5) or (kind == 1 and value == 0):
                continue
            if kind != 1:
                raise ValueError(f"Unknown argument type {kind} at {offset - 8:#x}")
            end = offset + value
            raw = data[offset:end]
            if len(raw) != value or not raw.endswith(b"\0") or b"\0" in raw[:-1]:
                raise ValueError(f"Invalid string at {offset:#x}")
            field = DISPLAY_OPS.get(opcode, {}).get(argument)
            if field and raw[:-1].strip():
                yield (
                    f"instruction={instruction}/arg={argument}",
                    raw[:-1],
                    dict(field=field, opcode=opcode, offset=offset, length_offset=offset - 4),
                )
            elif opcode != 35 and raw[:-1].strip():
                raise ValueError(f"Unclassified text in {opcode}:{argument} at {offset:#x}")
            offset = end
    if offset != len(data):
        raise ValueError(f"Script ended at {offset:#x}, expected {len(data):#x}")


def table_fields(data, stride, skip_first=False, party_prefix=False):
    party_size = 4 * 4676 if party_prefix else 0
    if len(data) < party_size or (len(data) - party_size) % stride:
        raise ValueError(f"File size does not match record layout: {len(data)}")
    records = [(i * 4676, 4676) for i in range(4)] if party_prefix else []
    records.extend((start, stride) for start in range(party_size, len(data), stride))
    for index, (record_start, width) in enumerate(records):
        if index == 0 and skip_first:
            continue
        for field, start, end in (("name", 0, 50), ("description", 50, width)):
            offset = record_start + start
            raw, terminator, _ = data[offset:record_start + end].partition(b"\0")
            if not terminator:
                raise ValueError(f"Unterminated {field} at {offset:#x}")
            if any(byte < 32 and byte not in (9, 10, 13) for byte in raw):
                raise ValueError(f"Unexpected control value in {field} at {offset:#x}")
            if raw.strip():
                yield f"record={index}/{field}", raw, dict(field=field, offset=offset)


def pe_offset_for_rva(data, target_rva, size=1):
    pe_offset, = unpack_from("<I", data, 0x3c)
    if data[pe_offset:pe_offset + 4] != b"PE\0\0":
        raise ValueError("Expected a PE image")
    sections, = unpack_from("<H", data, pe_offset + 6)
    optional_size, = unpack_from("<H", data, pe_offset + 20)
    section_table = pe_offset + 24 + optional_size
    for index in range(sections):
        section = section_table + index * 40
        rva, raw_size, raw_start = unpack_from("<III", data, section + 12)
        if rva <= target_rva and target_rva + size <= rva + raw_size:
            return raw_start + target_rva - rva
    raise ValueError(f"RVA does not map to file data: {target_rva:#x}")


def help_fields(data):
    table_rva = 0x1b00bc
    stride, count = 0x1604, 1007
    offset = pe_offset_for_rva(data, table_rva, stride * count)
    for record in range(count):
        start = offset + record * stride
        for field, begin, end in (("title", 0, 31), ("body", 31, stride)):
            field_offset = start + begin
            raw, terminator, _ = data[field_offset:start + end].partition(b"\0")
            if not raw or not terminator:
                raise ValueError(f"Invalid help {field} at {field_offset:#x}")
            if raw == b"\xa3TEXT\xa3":
                continue
            yield (
                f"help={record}/{field}", raw,
                dict(field=field, offset=field_offset, rva=table_rva + record * stride + begin),
            )


def native_fields(data):
    yield from help_fields(data)
    slots = json.loads((PROJECT / "native_display_slots.json").read_text(encoding="utf-8"))
    for item in slots:
        rva = item["rva"]
        offset = pe_offset_for_rva(data, rva)
        end = data.index(0, offset)
        raw = data[offset:end]
        if not raw or not item["uses"]:
            raise ValueError(f"Missing native display string or uses at RVA {rva:#x}")
        yield (
            f"literal={rva:#x}", raw,
            dict(field="ui", offset=offset, rva=rva, display_uses=item["uses"]),
        )


def extract(game, output):
    rows = []
    contexts = {}
    locations = []
    sources = {}
    totals = Counter()
    paths = sorted((game / "Scripts").rglob("*.mls"))
    if not paths:
        raise ValueError("No scripts found")
    paths += [game / "Item1.iml", game / "Spell1.sml"]
    for edition in ("DemoVersion", "FullVersion"):
        campaign = game / "SaveGame" / edition / "0"
        paths.extend([campaign / "SaveChar.cml", campaign / "SaveWeapon.wml"])
        paths.extend(sorted((campaign / "Maps").glob("Map*.dat")))
    paths.append(game / "KOTC.exe")
    for path in paths:
        resource = path.relative_to(game).as_posix()
        data = path.read_bytes()
        if path.suffix == ".mls":
            fields = script_fields(data)
            group = path.parent.name
        elif path.suffix == ".iml":
            fields = table_fields(data, stride=476, skip_first=True)
            group = "items"
        elif path.suffix == ".sml":
            fields = table_fields(data, stride=664)
            group = "spells"
        elif path.suffix == ".cml":
            fields = table_fields(data, stride=3776, party_prefix=True)
            group = f"{path.parent.parent.name} characters"
        elif path.suffix == ".wml":
            fields = table_fields(data, stride=752, skip_first=True)
            group = f"{path.parent.parent.name} campaign equipment"
        elif path.suffix == ".exe":
            if sha(path) != KOTC_BUILD_4198045_SHA256:
                raise ValueError("Unsupported KOTC executable revision")
            fields = native_fields(data)
            group = "executable"
        else:
            if len(data) != 115744:
                raise ValueError(f"Unexpected map structure: {path}")
            fields = table_fields(data, stride=115744)
            group = f"{path.parent.parent.parent.name} maps"
        sources[resource] = {"sha256": sha(path), "size": len(data)}
        for identity, raw, metadata in fields:
            key = f"{resource}#{identity}"
            source = raw.decode("cp1252")
            rows.append(dict(resource=key, source=source))
            entry_group = group
            if path.suffix == ".exe":
                entry_group = "native interface" if metadata["field"] == "ui" else "in-game help"
            note = f'{metadata["field"]} in {resource}'
            if metadata.get("display_uses"):
                uses = ", ".join(item["procedure"] for item in metadata["display_uses"])
                note += f"; referenced by UI rendering from {uses}"
            contexts[str(len(rows))] = dict(
                resource=key, group=entry_group, text_type=metadata["field"], note=note
            )
            locations.append(dict(byte_length=len(raw), **metadata))
            totals[entry_group] += 1

    mapping = output.with_suffix(".mapping.json")
    context = output.with_suffix(".context.json")
    if context.exists():
        raise FileExistsError(context)
    export_occurrences(rows, output, mapping)
    manifest = json.loads(mapping.read_text(encoding="utf-8"))
    manifest["files"] = sources
    for row, metadata in zip(manifest["records"], locations, strict=True):
        row["file_offset"] = metadata["offset"]
        row["byte_length"] = metadata["byte_length"]
        if "length_offset" in metadata:
            row["length_offset"] = metadata["length_offset"]
        if "rva" in metadata:
            row["rva"] = metadata["rva"]
        if "display_uses" in metadata:
            row["display_uses"] = metadata["display_uses"]
    mapping.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    context.write_text(json.dumps(contexts, indent=2) + "\n", encoding="utf-8")
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, default=PROJECT / "Game")
    parser.add_argument("--output", type=Path, default=PROJECT / f"{PROJECT.name}_text.csv")
    args = parser.parse_args()
    print(json.dumps(extract(args.game, args.output)))
