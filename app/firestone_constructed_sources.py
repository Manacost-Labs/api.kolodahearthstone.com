from typing import Literal

FIRESTONE_CONSTRUCTED_FORMATS = {
    "firestone_standard": "standard",
    "firestone_wild": "wild",
}


# Firestone's own client loads these two public static snapshots together.
# Source: https://github.com/Zero-to-Heroes/firestone/blob/master/libs/constructed/common/src/lib/services/constructed-meta-decks-state-builder.service.ts
def constructed_overview_url(
    source_id: str, collection: Literal["decks", "archetypes"]
) -> str:
    game_format = FIRESTONE_CONSTRUCTED_FORMATS[source_id]
    return (
        f"https://static.zerotoheroes.com/api/constructed/stats/{collection}/"
        f"{game_format}/legend/last-patch/overview-from-hourly.gz.json"
    )


def constructed_authorization_flag(source_id: str) -> str:
    return f"HS_{source_id.upper()}_AUTHORIZED"
