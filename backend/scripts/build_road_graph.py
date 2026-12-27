"""Build the offline road network used for routing and the offline map.

Needs internet once, then routing works without it:
    python backend/scripts/build_road_graph.py --bbox 28.55 77.14 28.70 77.30
Use --raw FILE to convert an already downloaded Overpass JSON file instead.

Data (c) OpenStreetMap contributors, licensed under the ODbL.
"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent.parent / "app" / "data" / "roads.json.gz"
CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary")


def download(bbox: list[float]) -> dict:
    query = (
        f'[out:json][timeout:90];way["highway"~"^({"|".join(CLASSES)})(_link)?$"]'
        f'({",".join(map(str, bbox))});out tags geom qt;'
    )
    r = requests.post(
        "https://overpass-api.de/api/interpreter",
        data={"data": query}, timeout=120, headers={"User-Agent": "offline-routing-demo/1.0"},
    )
    r.raise_for_status()
    return r.json()


def convert(raw: dict, bbox: list[float]) -> dict:
    """Split roads at junctions. Edge = [from, to, class, oneway, [lat, lng, lat, lng, ...]]."""
    ways = [w for w in raw["elements"] if w["type"] == "way" and w.get("geometry")]
    use: Counter = Counter()
    lines = []
    for w in ways:
        pts = [(round(p["lat"], 5), round(p["lon"], 5)) for p in w["geometry"] if p]
        pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
        if len(pts) < 2:
            continue
        tags = w.get("tags", {})
        oneway = tags.get("oneway", "yes" if tags.get("junction") == "roundabout" or tags["highway"].startswith("motorway") else "no")
        if oneway == "-1":
            pts.reverse()
        lines.append((pts, CLASSES.index(tags["highway"].removesuffix("_link")), int(oneway in ("yes", "1", "true", "-1"))))
        use.update(pts)
        use.update((pts[0], pts[-1]))   # ends always count as junctions
    nodes: dict[tuple, int] = {}
    edges = []
    for pts, cls, oneway in lines:
        start = 0
        for i in range(1, len(pts)):
            if use[pts[i]] > 1 or i == len(pts) - 1:
                seg = pts[start : i + 1]
                a = nodes.setdefault(seg[0], len(nodes))
                b = nodes.setdefault(seg[-1], len(nodes))
                edges.append([a, b, cls, oneway, [c for p in seg for c in p]])
                start = i
    return {
        "attribution": "(c) OpenStreetMap contributors, ODbL",
        "date": raw.get("osm3s", {}).get("timestamp_osm_base", ""),
        "bbox": bbox, "classes": CLASSES, "nodes": [list(n) for n in nodes], "edges": edges,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bbox", nargs=4, type=float, default=[28.55, 77.14, 28.70, 77.30],
                    metavar=("SOUTH", "WEST", "NORTH", "EAST"))
    ap.add_argument("--raw", type=Path)
    args = ap.parse_args()
    raw = json.loads(args.raw.read_text(encoding="utf-8")) if args.raw else download(args.bbox)
    graph = convert(raw, args.bbox)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(graph, separators=(",", ":")).encode()
    OUT.write_bytes(gzip.compress(data, 9, mtime=0))
    print(f"{OUT}: {len(graph['nodes'])} junctions, {len(graph['edges'])} road segments, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
