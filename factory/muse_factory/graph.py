"""ComfyUI-style execution graph: typed nodes, content-addressed cache, lazy run, error isolation.

The point is not a node editor — it is the *execution model*:

* every step is a node with named inputs, params and outputs;
* a node's cache key is the hash of (engine version, node type, node version, params,
  keys of the nodes feeding it) — so an unchanged upstream is never computed twice;
* only the ancestors of the requested outputs run (lazy);
* one failing node blocks its descendants, not the rest of the graph;
* the graph is validated *before* anything runs, so a broken film never spends a Muse turn;
* `bypass` passes the primary input straight through (mute a step without deleting it).

Nothing here knows about Muse, ffmpeg or films: it is the engine the pipeline can be rebuilt on.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

ENGINE_VERSION = 1

Outputs = dict[str, Any]
NodeFn = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Outputs]


class GraphError(ValueError):
    """The graph cannot run as written (unknown node, missing input, cycle, bad arity)."""


@dataclass(frozen=True)
class Ref:
    """An output of another node."""

    node: str
    out: str = "out"

    def __post_init__(self) -> None:
        if not self.node:
            raise GraphError("Ref needs a node id")


@dataclass
class Node:
    id: str
    type: str
    params: dict[str, Any] = field(default_factory=dict)
    inputs: dict[str, Ref] = field(default_factory=dict)
    bypass: bool = False

    def deps(self) -> list[str]:
        return [r.node for r in self.inputs.values()]


@dataclass
class Result:
    id: str
    status: str            # done | cached | blocked | failed
    outputs: Outputs = field(default_factory=dict)
    key: str = ""
    seconds: float = 0.0
    cost: float = 0.0
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("done", "cached")


@dataclass
class _Spec:
    fn: NodeFn
    version: int = 1
    cost: float = 0.0
    validate: Callable[[Outputs], bool] | None = None


class Registry:
    """Node types. `cost` is a nominal price per run (a Muse turn, a second of GPU, ...)."""

    def __init__(self) -> None:
        self._specs: dict[str, _Spec] = {}

    def add(self, type_: str, fn: NodeFn, *, version: int = 1, cost: float = 0.0,
            validate: Callable[[Outputs], bool] | None = None) -> None:
        if type_ in self._specs:
            raise GraphError(f"node type already registered: {type_}")
        self._specs[type_] = _Spec(fn=fn, version=version, cost=cost, validate=validate)

    def get(self, type_: str) -> _Spec:
        try:
            return self._specs[type_]
        except KeyError:
            raise GraphError(f"unknown node type: {type_}") from None

    def __contains__(self, type_: str) -> bool:
        return type_ in self._specs

    def types(self) -> list[str]:
        return sorted(self._specs)


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


class Cache:
    """Key -> outputs, in memory and on disk (`<cache_dir>/<key[:2]>/<key>.json`)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._mem: dict[str, Outputs] = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: str, validate: Callable[[Outputs], bool] | None = None) -> Outputs | None:
        if key in self._mem:
            out = self._mem[key]
        elif self.path is not None:
            f = self._file(key)
            if not f.is_file():
                return None
            try:
                out = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        else:
            return None
        if validate is not None:
            try:
                if not validate(out):
                    return None
            except (KeyError, TypeError, ValueError):
                return None
        self._mem[key] = out
        return out

    def put(self, key: str, outputs: Outputs) -> None:
        self._mem[key] = outputs
        if self.path is None:
            return
        f = self._file(key)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(outputs, ensure_ascii=False, default=str), encoding="utf-8")

    def _file(self, key: str) -> Path:
        assert self.path is not None
        return self.path / key[:2] / f"{key}.json"


class Graph:
    def __init__(self, registry: Registry, cache: Cache | None = None) -> None:
        self.registry = registry
        self.cache = cache or Cache()
        self.nodes: dict[str, Node] = {}

    # ---- build ------------------------------------------------------------------
    def add(self, node_id: str, type_: str, params: Mapping[str, Any] | None = None,
            inputs: Mapping[str, Ref | str] | None = None, *, bypass: bool = False) -> Node:
        if node_id in self.nodes:
            raise GraphError(f"duplicate node id: {node_id}")
        refs = {k: (v if isinstance(v, Ref) else Ref(v)) for k, v in (inputs or {}).items()}
        node = Node(id=node_id, type=type_, params=dict(params or {}), inputs=refs, bypass=bypass)
        self.nodes[node_id] = node
        return node

    def set_params(self, node_id: str, **params: Any) -> None:
        self._node(node_id).params.update(params)

    def bypass(self, node_id: str, on: bool = True) -> None:
        self._node(node_id).bypass = on

    def _node(self, node_id: str) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError:
            raise GraphError(f"unknown node: {node_id}") from None

    # ---- validate ----------------------------------------------------------------
    def validate(self, targets: Iterable[str] | None = None) -> list[str]:
        """Problems that would waste a render: unknown types/refs, missing inputs, cycles.
        Returns a list of messages; raises GraphError only for a cycle (nothing can run)."""
        problems: list[str] = []
        pending = list(self.nodes)
        for nid in pending:
            node = self.nodes[nid]
            if node.type not in self.registry:
                problems.append(f"{nid}: unknown node type {node.type}")
            for name, ref in node.inputs.items():
                if ref.node not in self.nodes:
                    problems.append(f"{nid}.{name}: missing node {ref.node}")
        for target in (targets or list(self.nodes)):
            if target not in self.nodes:
                problems.append(f"missing output node {target}")
        self._topo(targets or list(self.nodes))   # raises GraphError on a cycle
        return problems

    # ---- run ---------------------------------------------------------------------
    def run(self, targets: Iterable[str] | None = None, ctx: Mapping[str, Any] | None = None,
            *, force: Iterable[str] = (), use_cache: bool = True) -> dict[str, Result]:
        """Execute only what `targets` need. `force` re-runs those nodes (and thus everything
        downstream of them). Cached nodes are reported as `cached` and cost nothing."""
        wanted = list(targets or list(self.nodes))
        problems = [p for p in self.validate(wanted)]
        if problems:
            raise GraphError("; ".join(problems))
        context = dict(ctx or {})
        forced = set(force)
        done: dict[str, Result] = {}

        for node in self._topo(wanted):
            if node.id in done:                       # reachable through several paths
                continue
            spec = self.registry.get(node.type)

            if node.bypass:
                src = next(iter(node.inputs.values()), None)
                if src is None:
                    done[node.id] = Result(node.id, "blocked", error="bypass without input")
                    continue
                parent = done.get(src.node)
                if parent is None or not parent.ok:
                    done[node.id] = Result(node.id, "blocked", error="upstream blocked")
                    continue
                done[node.id] = Result(node.id, parent.status, {**parent.outputs},
                                       key=parent.key + ":bypass", cost=0.0)
                continue

            blocked = [d for d in node.deps() if d not in done or not done[d].ok]
            if blocked:
                done[node.id] = Result(node.id, "blocked", error=f"upstream: {', '.join(blocked)}")
                continue

            key = self._key(node, done)
            if use_cache and node.id not in forced:
                hit = self.cache.get(key, spec.validate)
                if hit is not None:
                    self.cache.hits += 1
                    done[node.id] = Result(node.id, "cached", hit, key=key)
                    continue

            start = time.monotonic()
            try:
                inputs = {name: done[ref.node].outputs[ref.out] for name, ref in node.inputs.items()}
            except KeyError as exc:                  # a link names an output that does not exist
                done[node.id] = Result(node.id, "failed", key=key, error=f"missing output {exc}")
                continue
            try:
                outputs = spec.fn(context, dict(node.params), inputs)
            except Exception as exc:                  # isolate: only descendants suffer
                done[node.id] = Result(node.id, "failed", key=key,
                                       seconds=time.monotonic() - start, error=str(exc) or type(exc).__name__)
                continue
            if not isinstance(outputs, dict):
                done[node.id] = Result(node.id, "failed", key=key, error="node must return a dict")
                continue
            self.cache.misses += 1
            if use_cache:
                self.cache.put(key, outputs)
            done[node.id] = Result(node.id, "done", outputs, key=key,
                                   seconds=time.monotonic() - start, cost=spec.cost)
        return done

    # ---- internals ---------------------------------------------------------------
    def _topo(self, targets: Iterable[str]) -> list[Node]:
        order: list[Node] = []
        state: dict[str, int] = {}                    # 1 = visiting, 2 = done

        def visit(nid: str) -> None:
            mark = state.get(nid, 0)
            if mark == 2:
                return
            if mark == 1:
                raise GraphError(f"cycle through {nid}")
            if nid not in self.nodes:
                raise GraphError(f"unknown node: {nid}")
            state[nid] = 1
            for dep in self.nodes[nid].deps():
                visit(dep)
            state[nid] = 2
            order.append(self.nodes[nid])

        for target in targets:
            visit(target)
        return order

    def _key(self, node: Node, done: Mapping[str, Result]) -> str:
        spec = self.registry.get(node.type)
        parts: dict[str, Any] = {
            "engine": ENGINE_VERSION,
            "type": node.type,
            "version": spec.version,
            "params": node.params,
            "inputs": {name: done[ref.node].key for name, ref in node.inputs.items()},
        }
        return hashlib.sha256(_dump(parts).encode()).hexdigest()

    def stats(self) -> dict[str, Any]:
        return {"hits": self.cache.hits, "misses": self.cache.misses}