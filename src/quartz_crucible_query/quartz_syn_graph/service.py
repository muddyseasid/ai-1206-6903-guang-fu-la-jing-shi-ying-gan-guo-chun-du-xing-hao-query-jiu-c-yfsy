"""Tarjan SCC cycle elimination, length-normalized constrained beam search, and config-hash cache."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from quartz_crucible_query.quartz_syn_graph.contracts import (
    CondensedDagResult,
    RewriteCandidatePath,
    RewriteGraphReport,
    SynonymEdge,
)
from quartz_crucible_query.wal_ledger import CyclicAliasError, WalLedger, canonical_sha256

CODE_VERSION = "quartz_syn_graph-1.0.0"

_GRADE_RANKS: dict[str, int] = {
    "SYN-ULOH": 5,
    "SYN-LOH": 4,
    "SYN-STD": 3,
    "NAT-HP": 2,
    "NAT-STD": 1,
}

_CANONICAL_TERMINALS = frozenset({"SYN-ULOH", "SYN-LOH", "SYN-STD", "NAT-HP", "NAT-STD"})


class QuartzSynGraphService:
    """Maintain acyclic quartz synonym graph and run downgrade-safe beam search rewrites."""

    def __init__(
        self,
        ledger: WalLedger | None = None,
        beam_width: int = 4,
        max_depth: int = 4,
        length_penalty_alpha: float = 0.7,
    ) -> None:
        self.ledger = ledger
        self.beam_width = beam_width
        self.max_depth = max_depth
        self.length_penalty_alpha = length_penalty_alpha
        self._active_config_hash = ""
        self._active_dict_version = 0
        self._cache: dict[tuple[str, str, str, str], RewriteGraphReport] = {}
        self.invalidation_events: list[tuple[str, int]] = []
        if self.ledger is not None:
            snap = self.ledger.get_active_snapshot()
            self._active_config_hash = snap.config_hash
            self._active_dict_version = snap.version_id

    @property
    def active_config_hash(self) -> str:
        """Return currently bound configuration hash."""
        return self._active_config_hash

    @property
    def cache_size(self) -> int:
        """Return current number of cached rewrite reports."""
        return len(self._cache)

    def invalidate_for_config(self, new_config_hash: str, dict_version: int) -> int:
        """Flush rewrite cache upon dictionary rollout or rollback and update active epoch."""
        cleared = len(self._cache)
        self._cache.clear()
        self._active_config_hash = new_config_hash
        self._active_dict_version = dict_version
        self.invalidation_events.append((new_config_hash, dict_version))
        if self.ledger is not None:
            self.ledger.record_module_epoch("quartz_syn_graph", new_config_hash, dict_version)
        return cleared

    def _sync_with_ledger(self) -> tuple[str, int, list[SynonymEdge]]:
        if self.ledger is None:
            return self._active_config_hash or "local-static", self._active_dict_version or 1, []
        snap = self.ledger.get_active_snapshot()
        if snap.config_hash != self._active_config_hash:
            self._cache.clear()
            self._active_config_hash = snap.config_hash
            self._active_dict_version = snap.version_id
        edges = [self._dict_to_edge(raw) for raw in snap.synonym_edges]
        return snap.config_hash, snap.version_id, edges

    @staticmethod
    def _dict_to_edge(raw: dict[str, Any]) -> SynonymEdge:
        return SynonymEdge(
            src=str(raw["src"]),
            dst=str(raw["dst"]),
            weight=float(raw.get("weight", -0.1)),
            src_grade=str(raw.get("src_grade", "SYN-STD")),
            dst_grade=str(raw.get("dst_grade", "SYN-STD")),
            src_inch=int(raw["src_inch"]) if raw.get("src_inch") is not None else None,
            dst_inch=int(raw["dst_inch"]) if raw.get("dst_inch") is not None else None,
        )

    def find_sccs(self, edges: list[SynonymEdge]) -> list[list[str]]:
        """Run Tarjan's strongly connected components algorithm on directed synonym edges."""
        adj: dict[str, list[str]] = defaultdict(list)
        nodes: set[str] = set()
        for edge in edges:
            adj[edge.src].append(edge.dst)
            nodes.add(edge.src)
            nodes.add(edge.dst)

        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        sccs: list[list[str]] = []

        def strongconnect(node: str) -> None:
            nonlocal index_counter
            indices[node] = index_counter
            lowlink[node] = index_counter
            index_counter += 1
            stack.append(node)
            on_stack.add(node)

            for neighbor in sorted(adj.get(node, ())):
                if neighbor not in indices:
                    strongconnect(neighbor)
                    if lowlink[neighbor] < lowlink[node]:
                        lowlink[node] = lowlink[neighbor]
                elif neighbor in on_stack:
                    if indices[neighbor] < lowlink[node]:
                        lowlink[node] = indices[neighbor]

            if lowlink[node] == indices[node]:
                component: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    component.append(w)
                    if w == node:
                        break
                sccs.append(sorted(component))

        for n in sorted(nodes):
            if n not in indices:
                strongconnect(n)
        return sccs

    def analyze_and_condense_graph(
        self,
        edges: list[SynonymEdge],
        strict_cycle_error: bool = False,
    ) -> CondensedDagResult:
        """Detect cycles via Tarjan SCC and condense cyclic components into deterministic DAG."""
        sccs = self.find_sccs(edges)
        self_loops = {e.src for e in edges if e.src == e.dst}
        node_grade_hint: dict[str, int] = {}
        for edge in edges:
            node_grade_hint[edge.src] = max(node_grade_hint.get(edge.src, 0), _GRADE_RANKS.get(edge.src_grade, 0))
            node_grade_hint[edge.dst] = max(node_grade_hint.get(edge.dst, 0), _GRADE_RANKS.get(edge.dst_grade, 0))

        cycles: list[tuple[str, ...]] = []
        rep_map: dict[str, str] = {}

        for comp in sccs:
            is_cyclic = len(comp) > 1 or (len(comp) == 1 and comp[0] in self_loops)
            if is_cyclic:
                cycles.append(tuple(comp))
            rep = sorted(
                comp,
                key=lambda item: (
                    0 if item in _CANONICAL_TERMINALS else 1,
                    -node_grade_hint.get(item, 0),
                    item,
                ),
            )[0]
            for member in comp:
                rep_map[member] = rep

        if strict_cycle_error and cycles:
            raise CyclicAliasError([list(c) for c in cycles])

        dedup_edges: dict[tuple[str, str], SynonymEdge] = {}
        for edge in edges:
            u = rep_map.get(edge.src, edge.src)
            v = rep_map.get(edge.dst, edge.dst)
            if u == v:
                continue
            key = (u, v)
            candidate = SynonymEdge(
                src=u,
                dst=v,
                weight=edge.weight,
                src_grade=edge.src_grade,
                dst_grade=edge.dst_grade,
                src_inch=edge.src_inch,
                dst_inch=edge.dst_inch,
            )
            if key not in dedup_edges or candidate.weight > dedup_edges[key].weight:
                dedup_edges[key] = candidate

        dag_edges = tuple(sorted(dedup_edges.values(), key=lambda e: (e.src, e.dst)))
        return CondensedDagResult(
            is_acyclic_input=len(cycles) == 0,
            detected_cycles=tuple(cycles),
            scc_representatives=rep_map,
            dag_edges=dag_edges,
        )

    def rewrite_terms(
        self,
        seed_terms: list[str] | tuple[str, ...],
        min_purity_rank: int = 1,
        requested_inch: int | None = None,
        override_edges: list[SynonymEdge] | None = None,
        config_hash_override: str | None = None,
        strict_cycle_error: bool = False,
    ) -> RewriteGraphReport:
        """Execute constrained length-normalized beam search on condensed synonym DAG."""
        ledger_hash, ledger_version, ledger_edges = self._sync_with_ledger()
        active_hash = config_hash_override or ledger_hash
        active_edges = override_edges if override_edges is not None else ledger_edges
        upstream_digest = canonical_sha256([e.to_dict() for e in active_edges])[:16]
        cache_key_payload = canonical_sha256(
            {
                "seeds": list(seed_terms),
                "min_purity_rank": min_purity_rank,
                "requested_inch": requested_inch,
                "strict": strict_cycle_error,
            }
        )
        full_cache_key = (CODE_VERSION, active_hash, upstream_digest, cache_key_payload)
        if full_cache_key in self._cache:
            cached = self._cache[full_cache_key]
            return RewriteGraphReport(
                config_hash=cached.config_hash,
                dict_version=cached.dict_version,
                cache_hit=True,
                detected_cycles=cached.detected_cycles,
                candidates=cached.candidates,
                pruned_downgrades=cached.pruned_downgrades,
                canonical_grades=cached.canonical_grades,
                status_code=cached.status_code,
                warnings=cached.warnings,
            )

        condensed = self.analyze_and_condense_graph(active_edges, strict_cycle_error=strict_cycle_error)
        adj: dict[str, list[SynonymEdge]] = defaultdict(list)
        for edge in condensed.dag_edges:
            adj[edge.src].append(edge)

        pruned_downgrades: list[dict[str, Any]] = []
        completed: list[RewriteCandidatePath] = []
        beam: list[tuple[tuple[str, ...], str, float]] = []

        for seed in seed_terms:
            start_node = condensed.scc_representatives.get(seed, seed)
            start_grade = start_node if start_node in _CANONICAL_TERMINALS else "SYN-STD"
            beam.append(((start_node,), start_grade, 0.0))

        for _depth in range(self.max_depth):
            next_beam: list[tuple[tuple[str, ...], str, float]] = []
            for path_nodes, cur_grade, cur_raw_score in beam:
                tail = path_nodes[-1]
                outgoing = adj.get(tail, [])
                if not outgoing:
                    norm = self._length_normalize(cur_raw_score, max(1, len(path_nodes) - 1))
                    completed.append(
                        RewriteCandidatePath(
                            nodes=path_nodes,
                            terminal_node=tail,
                            terminal_grade=cur_grade,
                            raw_score=cur_raw_score,
                            normalized_score=norm,
                            hop_count=len(path_nodes) - 1,
                        )
                    )
                    continue

                expanded_any = False
                for edge in outgoing:
                    if edge.dst in path_nodes:
                        continue
                    dst_rank = _GRADE_RANKS.get(edge.dst_grade, 0)
                    if dst_rank < min_purity_rank:
                        pruned_downgrades.append(
                            {
                                "src": edge.src,
                                "dst": edge.dst,
                                "dst_grade": edge.dst_grade,
                                "reason": "DOWNGRADE_PURITY_BLOCKED",
                            }
                        )
                        continue
                    if (
                        requested_inch is not None
                        and edge.dst_inch is not None
                        and edge.dst_inch < requested_inch
                    ):
                        pruned_downgrades.append(
                            {
                                "src": edge.src,
                                "dst": edge.dst,
                                "dst_inch": edge.dst_inch,
                                "reason": "DOWNGRADE_DIAMETER_BLOCKED",
                            }
                        )
                        continue
                    expanded_any = True
                    next_nodes = path_nodes + (edge.dst,)
                    next_raw = cur_raw_score + edge.weight
                    next_grade = edge.dst if edge.dst in _CANONICAL_TERMINALS else edge.dst_grade
                    next_beam.append((next_nodes, next_grade, next_raw))

                if not expanded_any:
                    norm = self._length_normalize(cur_raw_score, max(1, len(path_nodes) - 1))
                    completed.append(
                        RewriteCandidatePath(
                            nodes=path_nodes,
                            terminal_node=tail,
                            terminal_grade=cur_grade,
                            raw_score=cur_raw_score,
                            normalized_score=norm,
                            hop_count=len(path_nodes) - 1,
                        )
                    )

            if not next_beam:
                break
            next_beam.sort(
                key=lambda item: (-self._length_normalize(item[2], max(1, len(item[0]) - 1)), item[0])
            )
            beam = next_beam[: self.beam_width]

        for path_nodes, cur_grade, cur_raw_score in beam:
            norm = self._length_normalize(cur_raw_score, max(1, len(path_nodes) - 1))
            completed.append(
                RewriteCandidatePath(
                    nodes=path_nodes,
                    terminal_node=path_nodes[-1],
                    terminal_grade=cur_grade,
                    raw_score=cur_raw_score,
                    normalized_score=norm,
                    hop_count=len(path_nodes) - 1,
                )
            )

        dedup_completed: dict[tuple[str, ...], RewriteCandidatePath] = {}
        for cand in completed:
            if cand.nodes not in dedup_completed or cand.normalized_score > dedup_completed[cand.nodes].normalized_score:
                dedup_completed[cand.nodes] = cand

        ranked = tuple(
            sorted(
                dedup_completed.values(),
                key=lambda c: (-c.normalized_score, -_GRADE_RANKS.get(c.terminal_grade, 0), c.nodes),
            )[: self.beam_width]
        )
        canonical_grades = tuple(dict.fromkeys(c.terminal_grade for c in ranked if c.terminal_grade in _CANONICAL_TERMINALS))

        warnings: list[str] = []
        if condensed.detected_cycles:
            warnings.append(f"Contracted {len(condensed.detected_cycles)} synonym cycle(s) via Tarjan SCC.")
        if pruned_downgrades:
            warnings.append(f"Pruned {len(pruned_downgrades)} downgrade edge(s) during constrained beam search.")

        status_code = "OK"
        if not ranked and pruned_downgrades:
            status_code = "DOWNGRADE_PURITY_BLOCKED"

        report = RewriteGraphReport(
            config_hash=active_hash,
            dict_version=ledger_version,
            cache_hit=False,
            detected_cycles=condensed.detected_cycles,
            candidates=ranked,
            pruned_downgrades=tuple(pruned_downgrades),
            canonical_grades=canonical_grades,
            status_code=status_code,
            warnings=tuple(warnings),
        )
        self._cache[full_cache_key] = report
        return report

    def _length_normalize(self, raw_score: float, hop_count: int) -> float:
        denom = max(1, hop_count) ** self.length_penalty_alpha
        return raw_score / denom
