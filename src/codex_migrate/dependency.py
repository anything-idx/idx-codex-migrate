"""Dependency graph for multi-rollout, fork, and history_base sessions.

MVP records the graph and refuses apply when inherited history cannot be
proven safe. See openai/codex issue #69055.
"""

from __future__ import annotations

import json
from pathlib import Path

from .errors import IntegrityError


def _refs_from_file(path: Path) -> dict:
    history_base = None
    forked_from = None
    session_id = None
    with path.open("r", encoding="utf-8") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            item = json.loads(raw)
            if item.get("type") != "session_meta":
                continue
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            session_id = payload.get("id") or session_id
            history_base = payload.get("history_base") or history_base
            forked_from = payload.get("forked_from_id") or forked_from
            break
    refs: list[str] = []
    if isinstance(history_base, str) and history_base:
        refs.append(history_base)
    elif isinstance(history_base, dict):
        for key in ("thread_id", "session_id", "rollout_id", "id"):
            value = history_base.get(key)
            if isinstance(value, str) and value:
                refs.append(value)
    if isinstance(forked_from, str) and forked_from:
        refs.append(forked_from)
    return {"session_id": session_id, "refs": refs, "path": str(path)}


def build_graph(rollouts: list[Path], known_ids: set[str]) -> dict:
    nodes = []
    missing: list[str] = []
    edges: list[tuple[str, str]] = []
    for path in rollouts:
        node = _refs_from_file(path)
        nodes.append(node)
        source = str(node["session_id"] or path.name)
        for ref in node["refs"]:
            edges.append((source, ref))
            if ref.lower() not in {item.lower() for item in known_ids}:
                missing.append(ref)
    cycle = _has_cycle(edges)
    return {
        "nodes": [{"session_id": item["session_id"], "path": item["path"], "refs": item["refs"]} for item in nodes],
        "edges": [{"from": left, "to": right} for left, right in edges],
        "missing": sorted(set(missing)),
        "circular": cycle,
    }


def _has_cycle(edges: list[tuple[str, str]]) -> bool:
    graph: dict[str, list[str]] = {}
    for left, right in edges:
        graph.setdefault(left, []).append(right)
        graph.setdefault(right, [])
    visiting: set[str] = set()
    seen: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in seen:
            return False
        visiting.add(node)
        for nxt in graph.get(node, []):
            if visit(nxt):
                return True
        visiting.remove(node)
        seen.add(node)
        return False

    return any(visit(node) for node in list(graph))


def require_acyclic(graph: dict) -> None:
    if graph.get("circular"):
        raise IntegrityError("circular session dependency")
