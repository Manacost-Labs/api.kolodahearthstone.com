#!/usr/bin/env python3
"""Export Assemble boundaries from a local HearthstoneJSON build (see HSREPLAY_ASSEMBLE.md)."""

import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path


def build(source: Path) -> str:
    release = None
    expected = None
    output = []
    for locale in ("enUS", "ruRU"):
        root = ET.parse(source / f"CardDefs.{locale}.xml").getroot()
        build_id = int(root.attrib["build"])
        if release is not None and release != build_id:
            raise ValueError("CardDefs builds differ")
        release = build_id
        cards = json.loads((source / locale / "cards.json").read_text(encoding="utf-8"))
        texts = {card["id"]: card.get("text", "") for card in cards}
        entries = {}
        marked = set()
        for entity in root.findall("Entity"):
            raw = entity.findtext(f"Tag[@name='CARDTEXT']/{locale}") or ""
            if "&" not in raw:
                continue
            card_id = entity.attrib["CardID"]
            text = texts[card_id]
            # cards.json strips proxy metadata and renders underscores as NBSP.
            raw = raw.partition("~GAMEPLAY_ASPROXY_")[0].replace("_", "\xa0")
            parts = re.split(r"(?<!\\)&", raw)
            if len(parts) == 1 and "\\&" in raw and "&" in text:
                # Only escaped ampersands in XML, e.g. ETC_386. JSON unescapes them.
                entries[card_id] = None
                continue
            if len(parts) != 2 or "".join(parts) != text:
                raise ValueError(
                    f"{locale} {card_id}: CARDTEXT and cards.json disagree"
                )
            marked.add(card_id)
            entries[card_id] = [
                len(parts[0]),
                hashlib.sha256(text.encode()).hexdigest(),
            ]
        if not marked or (expected is not None and marked != expected):
            raise ValueError(f"{locale}: missing or inconsistent Assemble markers")
        expected = marked
        # One card per line for reviewable diffs on the next release.
        rows = ",\n".join(
            f"    {json.dumps(key)}: {json.dumps(entries[key])}"
            for key in sorted(entries)
        )
        output.append(f'  "{locale[:2]}": {{\n{rows}\n  }}')
    return '{\n  "build": ' + str(release) + ",\n" + ",\n".join(output) + "\n}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", type=Path, help="Local HearthstoneJSON build directory"
    )
    print(build(parser.parse_args().source))
