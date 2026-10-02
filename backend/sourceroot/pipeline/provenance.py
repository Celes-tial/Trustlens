"""Source-to-source provenance graph.

Two kinds of provenance stay separate:

* ``found_by`` on a node answers which indexes returned that document.
  OpenAlex is not a source, so it is never an edge endpoint.
* An edge answers how two documents are related.

Direction is always ``from_id --relation--> to_id``:

| relation | meaning |
|---|---|
| references | from contains a reference to to |
| cites | from cites to |
| links_to | from contains a link to to |
| quotes | from quotes material attributed to to |
| attributes_to | from attributes a claim or passage to to |
| syndicated_from | from appears to be syndicated from to |
| reposts | from reposts to |
| derived_from | from is derived from to |
| historical_copy_of | from is a historical copy of to |
| same_image_as | from was compared with to; the edge is stored in the direction it was recorded |
| contains_image | from (article or page) contains to (image) |
| transcript_of | from (transcript) is a transcript of to (video) |

Existing depth-1 links are observed facts. A later analysis may add an inferred
edge, and that basis stays on the observation. The graph does not decide which
node is the original source, and building it does not fetch any URL.

Identity is ``dedupe_with_index`` from ``pipeline.retrieve``. Provider name,
rank, and query text are not identities. A cycle may be stored; trail walks
stop rather than follow a node twice on the same path.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.contracts import RetrievalCandidate
from sourceroot.pipeline.expand import ProvenanceLink
from sourceroot.pipeline.federated import FederatedSearchResult
from sourceroot.pipeline.retrieve import dedupe_with_index
from sourceroot.pipeline.retrieve import _keys as identity_keys

RELATIONS: tuple[str, ...] = (
    "references",
    "cites",
    "links_to",
    "quotes",
    "attributes_to",
    "syndicated_from",
    "reposts",
    "derived_from",
    "historical_copy_of",
    "same_image_as",
    "contains_image",
    "transcript_of",
)

Basis = Literal["observed", "inferred"]

# Existing expansion labels that all mean "this page links to that document".
_LINK_RELATIONS = frozenset({"links_to", "direct_pdf", "source_link"})
_REFERENCE_RELATIONS = frozenset({"references", "structured_reference"})


class SourceNode(BaseModel):
    """One canonical source. ``found_by`` is index provenance, not an edge."""

    source_id: str
    canonical_key: str
    title: str | None = None
    url: str
    doi: str | None = None
    external_ids: list[str] = Field(default_factory=list)
    authors: list[str] = Field(default_factory=list)
    publication_year: int | None = None
    published_date: date | None = None
    source_name: str | None = None
    source_type: str = "unknown"
    found_by: list[str] = Field(default_factory=list)


class EdgeObservation(BaseModel):
    """One time a relationship was established. Identical observations collapse."""

    discovery_method: str
    basis: Basis = "observed"
    discovered_by: list[str] = Field(default_factory=list)
    supporting_url: str | None = None
    supporting_text: str | None = None
    original_relation: str | None = None


class ProvenanceEdge(BaseModel):
    """One logical relationship. Extra discoveries are further observations."""

    edge_id: str
    from_id: str
    to_id: str
    relation: str
    basis: Basis
    observations: list[EdgeObservation] = Field(default_factory=list)


def map_relation(raw: str) -> str:
    """Existing expansion labels → graph relation. Unknown labels are rejected."""
    if raw in _REFERENCE_RELATIONS:
        return "references"
    if raw == "cites":
        return "cites"
    if raw in _LINK_RELATIONS:
        return "links_to"
    if raw in RELATIONS:
        return raw
    raise ValueError(f"unknown provenance relation: {raw}")


def _edge_id(from_id: str, relation: str, to_id: str) -> str:
    return f"{from_id}|{relation}|{to_id}"


def _observation_key(item: EdgeObservation) -> tuple:
    return (
        item.discovery_method,
        item.basis,
        item.original_relation,
        item.supporting_url,
        item.supporting_text,
        tuple(item.discovered_by),
    )


def _basis_of(observations: list[EdgeObservation]) -> Basis:
    if any(item.basis == "observed" for item in observations):
        return "observed"
    return "inferred"


def _with_observations(edge: ProvenanceEdge, extra: list[EdgeObservation]) -> ProvenanceEdge:
    seen = {_observation_key(item) for item in edge.observations}
    observations = list(edge.observations)
    for item in extra:
        key = _observation_key(item)
        if key not in seen:
            seen.add(key)
            observations.append(item)
    return edge.model_copy(update={"observations": observations, "basis": _basis_of(observations)})


def _node_from(candidate: RetrievalCandidate) -> SourceNode:
    found = list(candidate.found_by) if candidate.found_by else [candidate.provider]
    external = [candidate.external_id] if candidate.external_id else []
    return SourceNode(
        source_id=candidate.document.canonical_key,
        canonical_key=candidate.document.canonical_key,
        title=candidate.document.title,
        url=candidate.document.url,
        doi=candidate.document.doi,
        external_ids=external,
        authors=list(candidate.authors),
        publication_year=candidate.publication_year,
        published_date=candidate.document.published_date,
        source_name=candidate.source_name,
        source_type=candidate.document.type,
        found_by=found,
    )


def _survivor_id(
    candidate: RetrievalCandidate, index: dict[str, int], merged: list[RetrievalCandidate]
) -> str | None:
    for key in identity_keys(candidate):
        if key in index:
            return merged[index[key]].document.canonical_key
    return None


class ProvenanceGraph:
    """Lightweight directed graph. Not assumed to be acyclic. No network I/O."""

    def __init__(self) -> None:
        self._candidates: list[RetrievalCandidate] = []
        self._index: dict[str, int] = {}
        self._by_id: dict[str, int] = {}
        self._aliases: dict[str, str] = {}
        self._edges: dict[str, ProvenanceEdge] = {}

    def add_node(self, candidate: RetrievalCandidate) -> str:
        """Merge ``candidate`` into the graph with the existing dedupe rules. Returns the survivor id."""
        pending = [*self._candidates, candidate]
        merged, index = dedupe_with_index(pending)
        for old in pending:
            survivor = _survivor_id(old, index, merged)
            if survivor:
                self._aliases[old.document.canonical_key] = survivor
        self._candidates = merged
        self._index = index
        self._by_id = {item.document.canonical_key: i for i, item in enumerate(merged)}
        for item in merged:
            self._aliases[item.document.canonical_key] = item.document.canonical_key
        self._rebuild_edges()
        resolved = self.resolve(candidate.document.canonical_key)
        if resolved is None:
            raise RuntimeError("candidate did not receive a canonical id")
        return resolved

    def resolve(self, key: str) -> str | None:
        seen: set[str] = set()
        current = key
        while current in self._aliases and current not in seen:
            nxt = self._aliases[current]
            seen.add(current)
            if nxt == current:
                break
            current = nxt
        if current in self._by_id:
            return current
        return None

    def get_node(self, source_id: str) -> SourceNode | None:
        resolved = self.resolve(source_id)
        if resolved is None:
            return None
        return _node_from(self._candidates[self._by_id[resolved]])

    @property
    def nodes(self) -> list[SourceNode]:
        return [_node_from(candidate) for candidate in self._candidates]

    @property
    def edges(self) -> list[ProvenanceEdge]:
        return [self._edges[key] for key in sorted(self._edges)]

    def add_edge(
        self,
        from_id: str,
        to_id: str,
        relation: str,
        *,
        basis: Basis = "observed",
        discovery_method: str,
        discovered_by: list[str] | None = None,
        supporting_url: str | None = None,
        supporting_text: str | None = None,
        original_relation: str | None = None,
    ) -> ProvenanceEdge:
        """Record one observation of ``from_id --relation--> to_id``. Endpoints must already be nodes."""
        relation = map_relation(relation)
        src = self.resolve(from_id)
        dst = self.resolve(to_id)
        if src is None or dst is None:
            raise ValueError("edge endpoints must already be nodes")
        if src == dst:
            raise ValueError("a source is not given an edge to itself")
        observation = EdgeObservation(
            discovery_method=discovery_method,
            basis=basis,
            discovered_by=list(discovered_by or []),
            supporting_url=supporting_url,
            supporting_text=supporting_text,
            original_relation=original_relation if original_relation is not None else relation,
        )
        edge_id = _edge_id(src, relation, dst)
        if edge_id in self._edges:
            edge = _with_observations(self._edges[edge_id], [observation])
        else:
            edge = ProvenanceEdge(
                edge_id=edge_id,
                from_id=src,
                to_id=dst,
                relation=relation,
                basis=basis,
                observations=[observation],
            )
        self._edges[edge_id] = edge
        return edge

    def add_link(self, link: ProvenanceLink) -> ProvenanceEdge | None:
        """Adapt one existing depth-1 link. Does not invent a node for a missing endpoint."""
        src = self.resolve(link.parent_key)
        dst = self.resolve(link.child_key)
        if src is None or dst is None or src == dst:
            return None
        parent = self.get_node(src)
        discovered_by = ["openalex"] if link.discovered_via == "openalex_referenced_works" else []
        return self.add_edge(
            src,
            dst,
            map_relation(link.relation),
            basis="observed",
            discovery_method=link.discovered_via,
            discovered_by=discovered_by,
            supporting_url=parent.url if parent is not None else None,
            supporting_text=link.evidence,
            original_relation=link.relation,
        )

    def outgoing_edges(self, source_id: str) -> list[ProvenanceEdge]:
        resolved = self.resolve(source_id)
        return [edge for edge in self.edges if edge.from_id == resolved]

    def incoming_edges(self, source_id: str) -> list[ProvenanceEdge]:
        resolved = self.resolve(source_id)
        return [edge for edge in self.edges if edge.to_id == resolved]

    def parents_of(self, source_id: str) -> list[SourceNode]:
        """Distinct sources with an edge into this node, ordered by source id."""
        nodes = []
        seen: set[str] = set()
        for edge in self.incoming_edges(source_id):
            if edge.from_id in seen:
                continue
            seen.add(edge.from_id)
            node = self.get_node(edge.from_id)
            if node is not None:
                nodes.append(node)
        return sorted(nodes, key=lambda node: node.source_id)

    def children_of(self, source_id: str) -> list[SourceNode]:
        nodes = []
        seen: set[str] = set()
        for edge in self.outgoing_edges(source_id):
            if edge.to_id in seen:
                continue
            seen.add(edge.to_id)
            node = self.get_node(edge.to_id)
            if node is not None:
                nodes.append(node)
        return sorted(nodes, key=lambda node: node.source_id)

    def distinct_parent_count(self, source_id: str) -> int:
        """Distinct source parents. Repeated observations of one edge do not add parents."""
        return len({edge.from_id for edge in self.incoming_edges(source_id)})

    def trails(self, start_id: str, *, max_depth: int = 3) -> list[list[ProvenanceEdge]]:
        """Outgoing trails of 1..max_depth edges. A node is not repeated on one trail.

        The graph may still contain a cycle. This walk stops instead of following it.
        Nothing here is labelled an original source.
        """
        start = self.resolve(start_id)
        if start is None or max_depth < 1:
            return []
        found: list[list[ProvenanceEdge]] = []

        def walk(node_id: str, seen: set[str], path: list[ProvenanceEdge]) -> None:
            if len(path) >= max_depth:
                return
            for edge in self.outgoing_edges(node_id):
                if edge.to_id in seen:
                    continue
                nxt = [*path, edge]
                found.append(nxt)
                walk(edge.to_id, seen | {edge.to_id}, nxt)

        walk(start, {start}, [])
        return found

    def to_dict(self) -> dict:
        """Stable JSON-ready view. Nodes and edges are sorted. No provider payloads."""
        nodes = sorted(self.nodes, key=lambda node: node.source_id)
        edges = self.edges
        return {
            "nodes": [node.model_dump(mode="json") for node in nodes],
            "edges": [edge.model_dump(mode="json") for edge in edges],
        }

    def _rebuild_edges(self) -> None:
        rebuilt: dict[str, ProvenanceEdge] = {}
        for edge in self._edges.values():
            src = self.resolve(edge.from_id)
            dst = self.resolve(edge.to_id)
            if src is None or dst is None or src == dst:
                continue
            edge_id = _edge_id(src, edge.relation, dst)
            moved = edge.model_copy(update={"edge_id": edge_id, "from_id": src, "to_id": dst})
            if edge_id in rebuilt:
                rebuilt[edge_id] = _with_observations(rebuilt[edge_id], moved.observations)
            else:
                rebuilt[edge_id] = moved
        self._edges = rebuilt


def build_provenance_graph(
    candidates: list[RetrievalCandidate],
    links: list[ProvenanceLink] | None = None,
) -> ProvenanceGraph:
    """Nodes from candidates, then observed edges from existing provenance links."""
    graph = ProvenanceGraph()
    for candidate in candidates:
        graph.add_node(candidate)
    for link in links or []:
        graph.add_link(link)
    return graph


def provenance_graph(result: FederatedSearchResult) -> ProvenanceGraph:
    """View of a finished federated result. Does not search, expand, or re-rank."""
    candidates = [
        *result.initial_candidates,
        *result.expanded_candidates,
        *result.final_candidates,
    ]
    return build_provenance_graph(candidates, result.provenance_links)
