"""Stage exact-card HearthstoneJSON originals; never connects to the catalog DB."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from PIL import Image, ImageChops

ORIG_BASE = "https://art.hearthstonejson.com/v1/orig/"
GROUPS = {"standard", "bg-card", "bg-hero", "bg-library"}
CARD_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_BYTES = 8 * 1024 * 1024
MIN_SHORT_SIDE = 512
MAX_PIXELS = 16_000_000
PNG_END = bytes.fromhex("0000000049454e44ae426082")
WHITE_CHANNEL = [0] * 247 + [255] * 9


def has_white_padding(image: Image.Image) -> bool:
    """Detect straight, opaque white margins without cropping artwork."""
    w, h = image.size
    thickness = max(3, min(w, h) // 200)
    if min(w, h) < thickness * 4:
        return False
    depth = min(w, h) // 4
    for box, turn in (
        ((0, 0, w, depth), None),
        ((0, h - depth, w, h), Image.Transpose.FLIP_TOP_BOTTOM),
        ((0, 0, depth, h), Image.Transpose.TRANSPOSE),
        ((w - depth, 0, w, h), Image.Transpose.ROTATE_90),
    ):
        edge = image.crop(box).convert("RGBA")
        if turn is not None:
            edge = edge.transpose(turn)
        red, green, blue, alpha = edge.split()
        mask = ImageChops.darker(
            ImageChops.darker(ImageChops.darker(red, green), blue), alpha
        ).point(WHITE_CHANNEL)
        width, height = mask.size
        i = 0
        while i < height and mask.crop((0, i, width, i + 1)).histogram()[255] >= width * 0.99:
            i += 1
        if i >= thickness and any(
            mask.crop((0, j, width, j + 1)).histogram()[255] < width * 0.8
            for j in range(i, min(i + 4, height))
        ):
            return True
    return False


class NoRedirect(HTTPRedirectHandler):
    """Keep provenance tied to the requested exact card and image kind."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_original(url: str) -> bytes | None:
    req = Request(url, headers={"User-Agent": "KolodaArtBackfill/1.0", "Accept": "image/png"})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=15) as response:
            if response.headers.get_content_type() != "image/png":
                return b""
            return response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def stage_one(group, card_id, directory, fetch=fetch_original):
    if group not in GROUPS or not CARD_ID.fullmatch(card_id):
        raise ValueError(f"Invalid artwork key: {group!r}/{card_id!r}")
    url = f"{ORIG_BASE}{card_id}.png"
    record = {"group": group, "card_id": card_id, "source_url": url}
    data = fetch(url)
    if data is None:
        return record | {"status": "upstream_404"}
    try:
        if len(data) > MAX_BYTES or not data.endswith(PNG_END):
            raise ValueError("size or missing PNG end")
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if im.format != "PNG" or min(w, h) < MIN_SHORT_SIDE or w * h > MAX_PIXELS:
                raise ValueError("format or dimensions")
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            if im.convert("RGBA").getchannel("A").getbbox() is None:
                raise ValueError("transparent")
            if has_white_padding(im):
                return record | {"status": "white_padding"}
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return record | {"status": "invalid_image"}

    sha256 = hashlib.sha256(data).hexdigest()
    filename = f"{card_id}-hq-{sha256[:16]}.png"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            temp.replace(directory / filename)
        finally:
            temp.unlink(missing_ok=True)
    return record | {
        "status": "ready", "width": w, "height": h, "bytes": len(data),
        "sha1": hashlib.sha1(data).hexdigest(), "sha256": sha256, "filename": filename,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path, help="Tab-separated group and exact card_id, no header")
    parser.add_argument("directory", type=Path, help="Private staging directory")
    args = parser.parse_args()
    pairs = list(dict.fromkeys(tuple(line.split("\t")) for line in args.rows.read_text().splitlines() if line))
    if any(len(pair) != 2 or pair[0] not in GROUPS or not CARD_ID.fullmatch(pair[1]) for pair in pairs):
        parser.error("input contains an invalid group or card_id")
    args.directory.mkdir(exist_ok=True, mode=0o700)
    for group, card_id in pairs:
        started = time.monotonic()
        print(json.dumps(stage_one(group, card_id, args.directory)), flush=True)
        time.sleep(max(0, 0.34 - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
