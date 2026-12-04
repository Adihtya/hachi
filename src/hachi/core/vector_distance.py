"""Convert the distances a ChromaDB collection returns to cosine distance.

A collection measures distance in the space it was created with, and Hachi's memory
collections use ChromaDB's default, squared L2. Recall thresholds and recency decay
are written for cosine distance (0 for the same direction, 1 for unrelated, 2 for
opposite), so the vault converts before it compares (BB-136).
"""

from __future__ import annotations


def collection_space(collection: object) -> str | None:
    """Return the distance space a ChromaDB collection uses, or None if it doesn't say.

    Args:
        collection: A ChromaDB collection.

    Returns:
        ``"l2"``, ``"cosine"``, or ``"ip"``, or None when the collection reports no
        configuration.
    """
    config = getattr(collection, "configuration_json", None)
    if isinstance(config, dict):
        hnsw = config.get("hnsw")
        if isinstance(hnsw, dict) and isinstance(hnsw.get("space"), str):
            return str(hnsw["space"])
    metadata = getattr(collection, "metadata", None)
    if isinstance(metadata, dict) and isinstance(metadata.get("hnsw:space"), str):
        return str(metadata["hnsw:space"])
    return None


def cosine_distance(distance: float, space: str | None) -> float:
    """Convert a distance from a collection's space to cosine distance.

    The default embedding model returns unit-length vectors. For those, squared L2
    distance is twice the cosine distance, and ChromaDB's inner-product distance
    (one minus the dot product) already equals it.

    Args:
        distance: The distance the collection returned.
        space: The collection's space, from :func:`collection_space`.

    Returns:
        The cosine distance. A distance in an unknown space is returned unchanged.
    """
    if space == "l2":
        return distance / 2
    return distance
