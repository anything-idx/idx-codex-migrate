from __future__ import annotations


def build_graph(session_uuid: str, nodes: list[dict]) -> dict:
    edges = [{"from": session_uuid, "to": ref} for node in nodes for ref in node["refs"]]
    targets = {edge["to"] for edge in edges}
    return {
        "nodes": nodes,
        "edges": edges,
        "missing": sorted(targets - {session_uuid}),
        "circular": session_uuid in targets,
    }
