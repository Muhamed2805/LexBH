"""Which laws apply in which part of Bosnia and Herzegovina."""

from lexbh.ingestion.models import Jurisdiction


def applicable_jurisdictions(place: Jurisdiction | None) -> tuple[Jurisdiction, ...] | None:
    """Return the jurisdictions whose laws apply in a place, or None for all laws.

    State laws apply everywhere. The laws of an entity or of the Brcko District apply only there.
    """
    if place is None:
        return None
    return tuple(dict.fromkeys((Jurisdiction.BIH, place)))
