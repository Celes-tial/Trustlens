"""Backward provenance for the sources that matter, bounded, after the stance is known.

The depth-1 expansion in ``federated_search`` looks one hop from the top-ranked sources before anything is read.
Once the evidence is classified, the sources that actually carried it (the ones with a supports / contradicts /
repeats stance) are the ones whose lineage matters, so only those are traced further back:

    decisive source -> what it references / links to (<= ``max_parents`` per level) -> the same for those -> ...

Each level reuses ``expand_candidates`` (structured references from OpenAlex, bounded HTML links), so URL safety, link
selection and the per-parent cap are the ones already in force. The trace stops, per chain, on the first of:

* ``likely_primary``   a recovered source whose objective signals say it presents its own measurement
                       (``source_role.PRIMARY_CLASS``)
* ``chain_unavailable`` nothing further could be recovered (no references, a paywall, an outage)
* ``depth_limit``      ``max_depth`` levels were examined (3 to 5; never unbounded)
* ``cycle``            the next level only revisits sources already seen

It adds nodes and edges to the provenance graph and nothing else: it does not fetch documents for reading, does not
change a stance, and cannot make a source "independent". There is no "confirmed original source": nothing in this
module can prove one, so the labels are the conservative three the report already uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sourceroot.contracts import ClaimTarget, RetrievalCandidate
from sourceroot.pipeline.expand import ExpansionResult, ReferenceProvider, expand_candidates
from sourceroot.pipeline.source_role import classify_source_role
from sourceroot.services.linkdiscovery import LinkDiscoverer

MAX_TRACE_DEPTH = 5
MAX_TRACE_PARENTS = 3

LIKELY_PRIMARY = "likely_primary"
CHAIN_UNAVAILABLE = "chain_unavailable"
DEPTH_LIMIT = "depth_limit"
CYCLE = "cycle"


@dataclass
class ChainTrace:
    start_key: str
    stop_reason: str = CHAIN_UNAVAILABLE
    depth: int = 0
    keys: list[str] = field(default_factory=list)       # sources recovered, in the order found
    likely_primary_key: str | None = None


@dataclass
class TraceBackResult:
    chains: list[ChainTrace] = field(default_factory=list)
    depth_used: int = 0
    nodes_added: int = 0
    edges_added: int = 0
    errors: list[str] = field(default_factory=list)


def origin_label(stop_reason: str, *, has_dated_source: bool = False) -> str:
    """Report wording for a traced chain. Never "confirmed original source": a trace cannot prove one."""
    if stop_reason == LIKELY_PRIMARY:
        return "Likely primary source"
    if has_dated_source:
        return "Earliest recovered source"
    return "Source not confirmed"


def trace_back(
    roots: list[RetrievalCandidate],
    target: ClaimTarget | None,
    graph,
    *,
    reference_provider: ReferenceProvider | None = None,
    link_discoverer: LinkDiscoverer | None = None,
    max_depth: int = 3,
    max_parents: int = 2,
) -> TraceBackResult:
    """Trace each root back at most ``max_depth`` levels, at most ``max_parents`` parents per source per level.

    ``graph`` is a ``ProvenanceGraph``; it is extended in place. Without a reference provider and a link
    discoverer nothing can be recovered and every chain is ``chain_unavailable``."""
    max_depth = max(0, min(int(max_depth), MAX_TRACE_DEPTH))
    max_parents = max(1, min(int(max_parents), MAX_TRACE_PARENTS))
    result = TraceBackResult()
    if reference_provider is None and link_discoverer is None:
        result.chains = [ChainTrace(start_key=r.document.canonical_key) for r in roots]
        return result

    for root in roots:
        chain = ChainTrace(start_key=root.document.canonical_key)
        result.chains.append(chain)
        seen: set[str] = {graph.resolve(root.document.canonical_key) or root.document.canonical_key}
        frontier = [root]
        for level in range(1, max_depth + 1):
            expansion: ExpansionResult = expand_candidates(
                frontier, target, reference_provider=reference_provider, link_discoverer=link_discoverer,
                max_parents=len(frontier), max_depth=1, max_children_per_parent=max_parents,
            )
            result.errors.extend(expansion.trace.errors)
            children = list(expansion.children)
            if not children:
                chain.stop_reason = CHAIN_UNAVAILABLE
                break
            new: list[RetrievalCandidate] = []
            for child in children:
                resolved = graph.resolve(child.document.canonical_key)
                if resolved is not None and resolved in seen:
                    continue
                before = len(graph.nodes)
                node_id = graph.add_node(child)
                result.nodes_added += max(0, len(graph.nodes) - before)
                if node_id in seen:
                    continue
                seen.add(node_id)
                chain.keys.append(node_id)
                new.append(child)
            for link in expansion.links:
                try:
                    edge = graph.add_link(link)
                except (KeyError, ValueError):
                    continue
                if edge is not None:
                    result.edges_added += 1
            chain.depth = level
            result.depth_used = max(result.depth_used, level)
            if not new:
                chain.stop_reason = CYCLE
                break
            # judged on the document alone: a node we have not traced yet has no outgoing edges only because we
            # have not looked, so the graph must not make it look like an end of the chain
            primary = next((c for c in new if classify_source_role(c).primary_class), None)
            if primary is not None:
                chain.stop_reason = LIKELY_PRIMARY
                chain.likely_primary_key = primary.document.canonical_key
                break
            frontier = new
            chain.stop_reason = DEPTH_LIMIT
    return result
