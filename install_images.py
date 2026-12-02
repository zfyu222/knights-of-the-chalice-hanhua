"""Build and install the verified KOTC image patch, preserving original BMP layout."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path
from struct import unpack_from

from PIL import Image

from extract_text import KOTC_BUILD_4198045_SHA256

PROJECT = Path(__file__).resolve().parent
PATCH_ASSETS = frozenset(f"Graphics/{number}.dat" for number in (17, 50, 51, 52, 58))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def bmp_with_pixels(original, picture):
    if original[:2] != b"BM" or len(original) < 54:
        raise ValueError("Expected a Windows BMP")
    data_offset, dib_size, width, height, planes, depth, compression = unpack_from(
        "<IIiiHHI", original, 10
    )
    pitch = (width * 3 + 3) & ~3
    if (
        dib_size != 40 or planes != 1 or depth != 24 or compression != 0
        or data_offset < 54 or width <= 0 or height == 0
        or data_offset + pitch * abs(height) > len(original)
        or picture.size != (width, abs(height))
    ):
        raise ValueError("Unsupported BMP layout or changed texture dimensions")
    if picture.convert("RGBA").getchannel("A").getextrema() != (255, 255):
        raise ValueError("Expected an opaque texture with the original color key")
    pixels = picture.convert("RGB")
    if height > 0:
        pixels = pixels.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    rows = pixels.tobytes("raw", "BGR")
    line_bytes = width * 3
    output = bytearray(original)
    for row in range(abs(height)):
        start = data_offset + row * pitch
        output[start:start + line_bytes] = rows[row * line_bytes:(row + 1) * line_bytes]
    return bytes(output)


def write_atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tempfile_path = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            os.replace(tempfile_path, path)
        finally:
            tempfile_path.unlink(missing_ok=True)


def install(game, manifest_path, backup):
    if digest((game / "KOTC.exe").read_bytes()) != KOTC_BUILD_4198045_SHA256:
        raise ValueError("Unsupported game build")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest["assets"]
    if manifest["visual_review"] != "passed" or {row["target"] for row in entries} != PATCH_ASSETS:
        raise ValueError("Verified image manifest must cover all five textures")
    if len(entries) != len(PATCH_ASSETS):
        raise ValueError("Duplicate texture destinations")

    staged = []
    for entry in entries:
        target = game / entry["target"]
        saved = backup / entry["target"]
        current = target.read_bytes()
        original = saved.read_bytes() if saved.exists() else current
        if digest(original) != entry["original_sha256"]:
            raise ValueError(f"Original texture differs: {target}")
        picture = (manifest_path.parent / entry["image"]).resolve()
        if not picture.is_relative_to(manifest_path.parent):
            raise ValueError(f"Image path leaves the verified patch: {picture}")
        if digest(picture.read_bytes()) != entry["image_sha256"]:
            raise ValueError(f"Verified texture changed: {picture}")
        with Image.open(picture) as image:
            output = bmp_with_pixels(original, image)
        if current != original and current != output:
            raise ValueError(f"Installed texture differs: {target}")
        staged.append((target, saved, current, original, output))

    for _, saved, _, original, _ in staged:
        saved.parent.mkdir(parents=True, exist_ok=True)
        if not saved.exists():
            with saved.open("xb") as handle:
                handle.write(original)
        if saved.read_bytes() != original:
            raise ValueError(f"Backup verification failed: {saved}")

    updated = []
    try:
        for target, _, current, _, output in staged:
            if target.read_bytes() != current:
                raise ValueError(f"Installed texture changed during preflight: {target}")
            if output != current:
                write_atomic(target, output)
                updated.append((target, current))
        for target, _, _, _, output in staged:
            if target.read_bytes() != output:
                raise ValueError(f"Installed texture verification failed: {target}")
    except Exception:
        for path, previous in reversed(updated):
            write_atomic(path, previous)
        raise
    return {path.relative_to(game).as_posix(): digest(output) for path, _, _, _, output in staged}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, default=PROJECT / "Game")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--backup", type=Path, default=PROJECT / "ImagePatch" / "original")
    args = parser.parse_args()
    print(json.dumps(install(args.game.resolve(), args.manifest.resolve(), args.backup.resolve()), indent=2))
