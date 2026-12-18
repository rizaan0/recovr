"""Call graph for the reference fixture.

Edges are runtime calls. Compose startup order is not part of this graph.
"""

from __future__ import annotations

SERVICE_PEERS: dict[str, tuple[str, ...]] = {
    "gateway": ("alpha", "gamma"),
    "alpha": ("beta",),
    "beta": ("postgres",),
    "gamma": ("postgres",),
}

BUSINESS_SERVICES: tuple[str, ...] = ("gateway", "alpha", "beta", "gamma")
DB_CLIENTS: tuple[str, ...] = tuple(
    name for name, peers in SERVICE_PEERS.items() if "postgres" in peers
)
RANKABLE_NODES: frozenset[str] = frozenset((*BUSINESS_SERVICES, "postgres"))
HARNESS_NODES: frozenset[str] = frozenset({"loadgen"})


def reaches(src: str, dst: str) -> bool:
    """Return whether a call path exists from src to dst, including src == dst."""
    if src == dst:
        return True
    seen: set[str] = set()
    stack = list(SERVICE_PEERS.get(src, ()))
    while stack:
        current = stack.pop()
        if current == dst:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(SERVICE_PEERS.get(current, ()))
    return False


def upstream(node: str) -> set[str]:
    """Services that can reach node by following call edges, excluding node itself."""
    return {name for name in SERVICE_PEERS if name != node and reaches(name, node)}
