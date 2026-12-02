from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.graph import Cache, Graph, GraphError, Ref, Registry


def make_registry(calls: dict[str, int]) -> Registry:
    """Three node types shaped like the film pipeline: spec -> clip -> post."""

    def count(name: str) -> None:
        calls[name] = calls.get(name, 0) + 1

    reg = Registry()

    def script(ctx, params, inputs):
        count("script")
        return {"scenes": int(params.get("n", 2)), "file": "draft.mp4"}

    def clip(ctx, params, inputs):
        count("clip")
        return {"file": f"tap-{params.get('take', 1)}-{inputs['scenes']}.mp4"}

    def post(ctx, params, inputs):
        count("post")
        return {"file": inputs["clip"].replace(".mp4", "-" + str(params.get("grade", "warm")) + ".mp4")}

    reg.add("script", script, cost=1)
    reg.add("clip", clip, cost=10, validate=lambda out: bool(out.get("file")))
    reg.add("post", post, cost=2)
    return reg


def build(reg: Registry, cache: Cache | None = None) -> Graph:
    g = Graph(reg, cache)
    g.add("s", "script", {"n": 2})
    g.add("c", "clip", {"take": 1}, {"scenes": Ref("s", "scenes")})
    g.add("p", "post", {"grade": "warm"}, {"clip": Ref("c", "file")})
    return g


class RunTest(unittest.TestCase):
    def test_lazy_only_ancestors_run(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        out = g.run(["c"])
        self.assertEqual(sorted(out), ["c", "s"])          # post is not an ancestor of clip
        self.assertEqual(calls, {"script": 1, "clip": 1})

    def test_second_run_is_cached(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        g.run(["p"])
        second = g.run(["p"])
        self.assertEqual(calls, {"script": 1, "clip": 1, "post": 1})
        self.assertTrue(all(r.status == "cached" for r in second.values()))

    def test_param_change_reruns_only_downstream(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        g.run(["p"])
        g.set_params("p", grade="cool")                    # post-production tweak
        out = g.run(["p"])
        self.assertEqual(calls, {"script": 1, "clip": 1, "post": 2})
        self.assertEqual(out["s"].status, "cached")
        self.assertEqual(out["c"].status, "cached")
        self.assertEqual(out["p"].status, "done")
        self.assertTrue(out["p"].outputs["file"].endswith("-cool.mp4"))

    def test_upstream_change_invalidates_downstream(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        g.run(["p"])
        g.set_params("c", take=2)                          # re-render the clip
        out = g.run(["p"])
        self.assertEqual(calls, {"script": 1, "clip": 2, "post": 2})
        self.assertEqual(out["s"].status, "cached")
        self.assertEqual(out["c"].status, "done")
        self.assertEqual(out["p"].status, "done")

    def test_force_reruns_the_node_but_reuses_unchanged_downstream(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        g.run(["p"])
        out = g.run(["p"], force=["c"])
        # the clip really ran again, but it produced the same result, so post stays cached
        self.assertEqual(calls, {"script": 1, "clip": 2, "post": 1})
        self.assertEqual(out["c"].status, "done")
        self.assertEqual(out["p"].status, "cached")

    def test_failure_blocks_descendants_only(self) -> None:
        reg = make_registry({})
        calls: dict[str, int] = {}

        def boom(ctx, params, inputs):
            calls["boom"] = calls.get("boom", 0) + 1
            raise RuntimeError("Muse từ chối")

        def sibling(ctx, params, inputs):
            calls["sibling"] = calls.get("sibling", 0) + 1
            return {"ok": True}

        reg.add("boom", boom)
        reg.add("sibling", sibling)
        g = Graph(reg)
        g.add("a", "script", {})
        g.add("b", "boom", {}, {"in": Ref("a", "scenes")})
        g.add("c", "post", {}, {"clip": Ref("b", "x")})
        g.add("d", "sibling", {}, {"in": Ref("a", "scenes")})
        out = g.run(["c", "d"])
        self.assertEqual(out["a"].status, "done")
        self.assertEqual(out["b"].status, "failed")
        self.assertIn("Muse", out["b"].error)
        self.assertEqual(out["c"].status, "blocked")     # descendant stops
        self.assertEqual(out["d"].status, "done")        # unrelated branch still runs
        self.assertEqual(calls["sibling"], 1)

    def test_bypass_passes_input_through(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        g.bypass("c")
        out = g.run(["p"])
        self.assertEqual(calls, {"script": 1, "post": 1})
        self.assertIn(":bypass", out["c"].key)
        self.assertTrue(out["p"].outputs["file"].endswith("-warm.mp4"))

    def test_unknown_type_and_missing_ref_are_reported_before_running(self) -> None:
        calls: dict[str, int] = {}
        g = build(make_registry(calls))
        g.add("bad", "nope", {})
        problems = g.validate(["p", "bad"])
        self.assertTrue(any("unknown node type" in p for p in problems))
        with self.assertRaises(GraphError):
            g.run(["bad"])
        self.assertEqual(calls, {})                        # nothing spent

    def test_cycle_is_rejected(self) -> None:
        reg = make_registry({})
        g = Graph(reg)
        g.add("a", "script", {}, {"in": Ref("b")})
        g.add("b", "post", {}, {"clip": Ref("a")})
        with self.assertRaises(GraphError):
            g.run(["a"])

    def test_cache_survives_a_new_graph_on_disk(self) -> None:
        calls: dict[str, int] = {}
        with tempfile.TemporaryDirectory() as tmp:
            g = build(make_registry(calls), Cache(Path(tmp)))
            g.run(["p"])
            again = build(make_registry({}), Cache(Path(tmp)))
            out = again.run(["p"])
            self.assertTrue(all(r.status == "cached" for r in out.values()))

    def test_stale_output_files_are_recomputed(self) -> None:
        calls: dict[str, int] = {}
        with tempfile.TemporaryDirectory() as tmp:
            reg = make_registry(calls)
            reg.add("existing", lambda c, p, i: {"file": "gone.mp4"}, validate=lambda out: Path(out["file"]).is_file())
            g = Graph(reg, Cache(Path(tmp)))
            g.add("x", "existing", {})
            self.assertEqual(g.run(["x"])["x"].status, "done")
            self.assertEqual(g.run(["x"])["x"].status, "done")   # file missing -> miss, runs again
            self.assertEqual(calls, {})


if __name__ == "__main__":
    unittest.main()