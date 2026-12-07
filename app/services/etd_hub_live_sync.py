"""Copy an ETD-Hub snapshot onto the live collections the read endpoints use."""
from __future__ import annotations

import logging
from typing import Dict, List

from .etd_hub_collections import etd_collection_names

logger = logging.getLogger(__name__)


async def copy_snapshot_onto_live(db, source_names: Dict[str, str]) -> List[str]:
    """Replace each live collection with the matching snapshot.

    Source names that are already the live names are left in place.
    An empty snapshot collection still replaces the live one, so the live
    forum matches that import exactly.
    """
    live = etd_collection_names(None)
    copied: List[str] = []
    for key, live_name in live.items():
        source_name = (source_names or {}).get(key) or live_name
        if source_name == live_name:
            continue
        docs = await db[source_name].find({}).to_list(length=None)
        await db[live_name].delete_many({})
        if docs:
            await db[live_name].insert_many(docs)
        copied.append(live_name)
        logger.info(
            "Promoted ETD-Hub collection %s (%s documents) onto %s",
            source_name,
            len(docs),
            live_name,
        )
    return copied
