"""`resolve_client` and `resolve_institution` (SPEC-13): names in emails and documents matched
to known clients and recognised institutions, by exact name first and hybrid search second.

    resolver = EntityResolver(qdrant, dense=embeddings, sparse=Bm25QueryEncoder())
    resolution = await resolver.resolve_client("talentbridge", "Northbank Finance")
    resolution.status       # matched, ambiguous or not_found; never a guess
"""

from lanyard_resolvers.names import normalise_name
from lanyard_resolvers.reference import load_universities, match_university
from lanyard_resolvers.resolve import (
    ClientDirectory,
    EntityCandidate,
    EntityResolver,
    MatchMethod,
    Resolution,
    ResolutionStatus,
    ResolverSettings,
)

__all__ = [
    "ClientDirectory",
    "EntityCandidate",
    "EntityResolver",
    "MatchMethod",
    "Resolution",
    "ResolutionStatus",
    "ResolverSettings",
    "load_universities",
    "match_university",
    "normalise_name",
]
