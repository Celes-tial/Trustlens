"""Source independence and origin clusters. Not a verdict and not a quality score.

Input is an existing provenance graph plus evidence stances. Nothing here
searches, fetches, or adds edges.

``found_by`` says which indexes returned a document. It is not how many
independent sources exist.

Independence:

* ``dependent`` — a strong or claim-specific provenance link derives this
  source's evidence from another source in the set. Repeating a known report
  is dependence.
* ``possibly_dependent`` — a repeats stance with no identified parent, or a
  citation whose claim-level role is unclear.
* ``independent`` — the passage itself states the measurement (supports or
  contradicts, without attribution wording) and no dependence edge derives it
  from another source in the set.
* ``unknown`` — there is not enough provenance. A missing edge is not
  independence.

``links_to`` does not create dependence. ``references`` and ``cites`` create
it when the source's stance is repeats, and they only cluster a contextual
source without calling that source independent. A study that supports the
claim and also cites another paper stays ``possibly_dependent`` and is not
merged into that paper's origin.

``primary_evidence`` means the source appears to present the measurement for
this claim. It is not a confirmed original source.

Cluster ids are ``origin:{root}`` when one upstream root is known, otherwise a
hash of the sorted member ids. Cycles stay finite because traversal is bounded
by the member set.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.stance import EvidenceStance, StanceAnalysisResult

IndependenceStatus = Literal["independent", "dependent", "possibly_dependent", "unknown"]
EvidenceRole = Literal["primary_evidence", "secondary_reporting", "aggregator", "repost", "unknown"]
RootStatus = Literal["known", "likely", "unknown"]

_STRONG = frozenset({"syndicated_from", "reposts", "derived_from", "historical_copy_of"})
_LIKELY = frozenset({"attributes_to", "quotes"})
_REPOST_RELATIONS = frozenset({"reposts", "syndicated_from", "historical_copy_of"})
_CITE = frozenset({"references", "cites"})
_ATTRIBUTION = re.compile(
    r"\b(according to|reported by|citing|researchers said|officials said|a study found)\b",
    re.IGNORECASE,
)

# Edge effect on the *from* source. None means the edge is ignored for dependence.
_EdgeEffect = Literal["depend", "cluster", "uncertain_cite"]


class SourceIntelligence(BaseModel):
    """One source's relationship to the other sources examined for this claim."""

    source_id: str
    origin_cluster_id: str
    independence_status: IndependenceStatus
    upstream_sources: list[str] = Field(default_factory=list)
    downstream_sources: list[str] = Field(default_factory=list)
    repeated_from: list[str] = Field(default_factory=list)
    evidence_role: EvidenceRole = "unknown"
    stances: list[str] = Field(default_factory=list)
    found_by: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class OriginCluster(BaseModel):
    """One evidence lineage. Members are not independent confirmations of each other."""

    cluster_id: str
    member_ids: list[str]
    root_id: str | None = None
    root_status: RootStatus = "unknown"


class SourceIntelligenceSummary(BaseModel):
    """Counts a later report can read. None of these fields is a truth verdict."""

    total_sources: int = 0
    classified_sources: int = 0
    independent_sources: int = 0
    dependent_sources: int = 0
    possibly_dependent_sources: int = 0
    unknown_sources: int = 0
    origin_cluster_count: int = 0
    evidence_origin_count: int = 0
    supporting_passage_count: int = 0
    independent_support_origins: int = 0
    contradicting_passage_count: int = 0
    independent_contradict_origins: int = 0
    repeating_sources: int = 0
    clusters: list[OriginCluster] = Field(default_factory=list)
    sources: list[SourceIntelligence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class _UnionFind:
    def __init__(self, ids: list[str]) -> None:
        self._parent = {item: item for item in ids}

    def find(self, item: str) -> str:
        seen: list[str] = []
        current = item
        while self._parent[current] != current:
            seen.append(current)
            current = self._parent[current]
        for step in seen:
            self._parent[step] = current
        return current

    def union(self, left: str, right: str) -> None:
        a, b = self.find(left), self.find(right)
        if a == b:
            return
        # Lower id wins so the parent does not depend on insertion order.
        if a < b:
            self._parent[b] = a
        else:
            self._parent[a] = b

    def groups(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = defaultdict(list)
        for item in sorted(self._parent):
            grouped[self.find(item)].append(item)
        return grouped


def _classifications(
    stances: StanceAnalysisResult | list[EvidenceStance] | None,
) -> list[EvidenceStance]:
    if stances is None:
        return []
    if isinstance(stances, StanceAnalysisResult):
        return list(stances.classifications)
    return list(stances)


def _edge_effect(relation: str, labels: set[str]) -> _EdgeEffect | None:
    """How ``from --relation--> to`` bears on whether *from* depends on *to* for this claim."""
    if relation in _STRONG or relation in _LIKELY:
        return "depend"
    if relation in _CITE and "repeats" in labels:
        return "depend"
    if relation in _CITE and "contextual" in labels:
        return "cluster"
    if relation in _CITE and labels.intersection({"supports", "contradicts"}):
        return "uncertain_cite"
    return None


def _attributes(texts: list[str]) -> bool:
    return any(_ATTRIBUTION.search(text) for text in texts)


def _cluster_key(members: list[str], root_id: str | None, root_status: RootStatus) -> str:
    if root_status == "known" and root_id:
        return f"origin:{root_id}"
    digest = hashlib.sha256("\n".join(members).encode("utf-8")).hexdigest()[:16]
    return f"cluster:{digest}"


def _lineage_origin(members: list[str], root_status: RootStatus, statuses: dict[str, IndependenceStatus],
                    labels: dict[str, set[str]]) -> bool:
    """A shared lineage, or one source that independently states the measurement."""
    if root_status == "known" and len(members) > 1:
        return True
    return any(
        statuses[member] == "independent" and labels.get(member, set()).intersection({"supports", "contradicts"})
        for member in members
    )


def analyze_source_independence(
    graph: ProvenanceGraph,
    stances: StanceAnalysisResult | list[EvidenceStance] | None = None,
) -> SourceIntelligenceSummary:
    """Group sources by claim-level dependence. Does not modify ``graph`` or the network."""
    classifications = _classifications(stances)
    labels: dict[str, set[str]] = defaultdict(set)
    texts: dict[str, list[str]] = defaultdict(list)
    for item in classifications:
        labels[item.source_id].add(item.stance)
        texts[item.source_id].append(item.passage_text)

    nodes = {node.source_id: node for node in graph.nodes}
    source_ids = sorted(set(nodes) | set(labels))
    warnings: list[str] = []
    for source_id in source_ids:
        if source_id not in nodes:
            warnings.append(f"{source_id} has a stance but is not a graph node")

    upstreams: dict[str, list[tuple[str, str]]] = defaultdict(list)
    uncertain: dict[str, list[str]] = defaultdict(list)
    for edge in graph.edges:
        if edge.from_id not in set(source_ids) or edge.to_id not in set(source_ids):
            continue
        if edge.from_id == edge.to_id:
            continue
        effect = _edge_effect(edge.relation, labels.get(edge.from_id, set()))
        if effect == "uncertain_cite":
            uncertain[edge.from_id].append(edge.to_id)
        elif effect in ("depend", "cluster"):
            upstreams[edge.from_id].append((edge.to_id, edge.relation))

    families = _UnionFind(source_ids)
    for source_id in source_ids:
        targets = sorted({target for target, _relation in upstreams.get(source_id, [])})
        if len(targets) == 1:
            families.union(source_id, targets[0])

    draft: dict[str, dict] = {}
    for source_id in source_ids:
        own_labels = labels.get(source_id, set())
        own_texts = texts.get(source_id, [])
        targets = sorted({target for target, _relation in upstreams.get(source_id, [])})
        relations = {relation for _target, relation in upstreams.get(source_id, [])}
        reasons: list[str] = []
        source_warnings: list[str] = []
        attributed = _attributes(own_texts)
        states_measurement = bool(own_labels.intersection({"supports", "contradicts"})) and not attributed

        if len(targets) >= 2:
            status: IndependenceStatus = "dependent"
            reasons.append("depends on more than one source in this set")
        elif targets and (relations & (_STRONG | _LIKELY) or "repeats" in own_labels):
            status = "dependent"
            reasons.append("provenance derives this evidence from another source in the set")
        elif targets:
            status = "possibly_dependent"
            reasons.append("connected to another source, but the claim-level dependence is not settled")
        elif "repeats" in own_labels:
            status = "possibly_dependent"
            reasons.append("repeats another assertion, but the parent source was not identified")
            source_warnings.append("repeats stance has no resolved parent")
        elif uncertain.get(source_id):
            status = "possibly_dependent"
            reasons.append("cites another examined source; that citation may be background rather than the claim")
        elif states_measurement:
            status = "independent"
            reasons.append("the passage states the measurement and no dependence edge derives it from another examined source")
        else:
            status = "unknown"
            reasons.append("no provenance establishes independence or dependence")

        if len(targets) >= 2:
            role: EvidenceRole = "aggregator"
        elif relations & _REPOST_RELATIONS:
            role = "repost"
        elif status in ("dependent", "possibly_dependent") and (
            "repeats" in own_labels or attributed or relations & (_LIKELY | _CITE | _STRONG)
        ):
            role = "secondary_reporting"
        elif states_measurement and status == "independent":
            role = "primary_evidence"
            source_warnings.append("likely primary evidence for this claim, not a confirmed original source")
        else:
            role = "unknown"

        repeated = targets if "repeats" in own_labels or relations & (_STRONG | _LIKELY) else []
        draft[source_id] = {
            "status": status,
            "role": role,
            "targets": targets,
            "repeated": sorted(set(repeated)),
            "stances": sorted(own_labels),
            "reasons": sorted(reasons),
            "warnings": source_warnings,
            "found_by": list(nodes[source_id].found_by) if source_id in nodes else [],
        }

    downstream: dict[str, list[str]] = defaultdict(list)
    for source_id, row in draft.items():
        for target in row["targets"]:
            downstream[target].append(source_id)

    groups = families.groups()
    statuses = {source_id: row["status"] for source_id, row in draft.items()}
    cluster_of: dict[str, OriginCluster] = {}
    clusters: list[OriginCluster] = []
    for members in groups.values():
        ordered = sorted(members)
        in_cluster = set(ordered)
        roots = [member for member in ordered if not [item for item in draft[member]["targets"] if item in in_cluster]]
        if len(roots) == 1 and len(ordered) > 1:
            root_id: str | None = roots[0]
            root_status: RootStatus = "known"
        elif len(roots) == 1 and statuses[roots[0]] == "independent":
            root_id = roots[0]
            root_status = "known"
        else:
            root_id = None
            root_status = "unknown"
        cluster = OriginCluster(
            cluster_id=_cluster_key(ordered, root_id, root_status),
            member_ids=ordered,
            root_id=root_id,
            root_status=root_status,
        )
        clusters.append(cluster)
        for member in ordered:
            cluster_of[member] = cluster
    clusters.sort(key=lambda item: item.cluster_id)

    sources: list[SourceIntelligence] = []
    for source_id in source_ids:
        row = draft[source_id]
        sources.append(SourceIntelligence(
            source_id=source_id,
            origin_cluster_id=cluster_of[source_id].cluster_id,
            independence_status=row["status"],
            upstream_sources=row["targets"],
            downstream_sources=sorted(downstream.get(source_id, [])),
            repeated_from=row["repeated"],
            evidence_role=row["role"],
            stances=row["stances"],
            found_by=row["found_by"],
            reasons=row["reasons"],
            warnings=row["warnings"],
        ))

    def _origins(label: str) -> int:
        seen: set[str] = set()
        for source in sources:
            if source.independence_status == "independent" and label in source.stances:
                seen.add(source.origin_cluster_id)
        return len(seen)

    evidence_origins = {
        cluster.cluster_id
        for cluster in clusters
        if _lineage_origin(cluster.member_ids, cluster.root_status, statuses, labels)
    }
    if any(source.evidence_role == "primary_evidence" for source in sources):
        warnings.append("primary_evidence is likely primary evidence for this claim, not a confirmed original source")

    return SourceIntelligenceSummary(
        total_sources=len(sources),
        classified_sources=sum(1 for source in sources if source.stances),
        independent_sources=sum(1 for source in sources if source.independence_status == "independent"),
        dependent_sources=sum(1 for source in sources if source.independence_status == "dependent"),
        possibly_dependent_sources=sum(1 for source in sources if source.independence_status == "possibly_dependent"),
        unknown_sources=sum(1 for source in sources if source.independence_status == "unknown"),
        origin_cluster_count=len(clusters),
        evidence_origin_count=len(evidence_origins),
        supporting_passage_count=sum(1 for item in classifications if item.stance == "supports"),
        independent_support_origins=_origins("supports"),
        contradicting_passage_count=sum(1 for item in classifications if item.stance == "contradicts"),
        independent_contradict_origins=_origins("contradicts"),
        repeating_sources=sum(1 for source in sources if "repeats" in source.stances),
        clusters=clusters,
        sources=sources,
        warnings=sorted(warnings),
    )
