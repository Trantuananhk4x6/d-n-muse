from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory import characters as ch
from muse_factory import faces, films
from muse_factory.config import Settings
from muse_factory.library import Library
from muse_factory.writer import clean_episode

from test_characters import fake_muse_images

ME, FRIEND, STRANGER = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
NEAR_ME = [0.9, 0.3, 0.0]          # same person, other photo (cosine ~0.95)


def face(feat: list[float], box: tuple[float, float, float, float] = (400, 300, 200, 240), frontal: float = 0.9,
         sharp: float = 200) -> dict:
    return {"box": list(box), "size": int(min(box[2], box[3])), "feat": feat, "frontal": frontal,
            "sharp": sharp, "conf": 0.9}


class FakeQC:
    """faceqc stand-in: detect() by file name, score() by a table of image name -> score."""

    def __init__(self, detected: dict[str, list[dict]], scores: dict[str, list[float]] | None = None,
                 up: bool = True) -> None:
        self.detected, self.scores, self.up = detected, scores or {}, up
        self.crops: list[tuple[str, tuple]] = []

    def available(self) -> bool:
        return self.up

    def detect(self, images: list[Path], min_face: int = 40) -> list[dict]:
        return [{"w": 1200, "h": 1600, "faces": self.detected.get(Path(p).name, [])} for p in images]

    def crop(self, image: Path, rects: list[tuple]) -> list[bytes]:
        self.crops.extend((Path(image).name, tuple(r)) for r in rects)
        return [b"\xff\xd8jpg" for _ in rects]

    def score(self, people: dict, frames: list[Path]) -> dict:
        name = Path(frames[0]).name.split("-thu")[0] if "-thu" in Path(frames[0]).name else Path(frames[0]).name
        queue = self.scores.get(name) or self.scores.get(Path(frames[0]).stem.split("-thu")[0]) or []
        if not queue:
            return {"faces": []}
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        person = next(iter(people))
        return {"faces": [{"frame": 0, "size": 200, "best": person, "score": value, "scores": {person: value}}]}


class PickSubjectTest(unittest.TestCase):
    def test_the_face_that_recurs_across_photos_wins(self) -> None:
        images = [{"faces": [face(FRIEND, (0, 0, 300, 300)), face(ME)]},        # friend is bigger here
                  {"faces": [face(NEAR_ME)]},
                  {"faces": [face(STRANGER, (0, 0, 90, 90)), face(ME)]}]
        anchor, per, ambiguous = faces.pick_subject(images)
        self.assertEqual(anchor, (0, 1))
        self.assertEqual([p[0] for p in per], [1, 0, 1])
        self.assertFalse(ambiguous)

    def test_user_choice_and_ambiguous_single_photo(self) -> None:
        two = [{"faces": [face(ME, (0, 0, 300, 300)), face(FRIEND)]}]
        anchor, _per, ambiguous = faces.pick_subject(two)
        self.assertEqual((anchor, ambiguous), ((0, 0), True))           # largest, but flagged
        anchor, per, ambiguous = faces.pick_subject(two, chosen=(0, 1))
        self.assertEqual((anchor, per[0][0], ambiguous), ((0, 1), 1, False))
        self.assertEqual(faces.pick_subject([{"faces": []}])[0], None)   # a cat: nothing to pick
        tiny = [{"faces": [face(ME, (0, 0, 30, 30))]}]
        self.assertIsNone(faces.pick_subject(tiny)[0])                  # too small to be a reference

    def test_crops_stay_inside_and_keep_other_faces_out(self) -> None:
        me, friend = [500.0, 400.0, 200.0, 240.0], [740.0, 420.0, 200.0, 240.0]
        x, y, w, h, ow, oh = faces.face_rect(me, 1200, 1600, [friend])
        self.assertEqual((ow, oh), (faces.FACE_OUT, faces.FACE_OUT))
        self.assertAlmostEqual(w, h)
        self.assertTrue(0 <= x and 0 <= y and x + w <= 1200 and y + h <= 1600)
        self.assertFalse(faces._intrudes((x, y, w, h), [friend]))
        self.assertLessEqual(x, me[0])
        self.assertGreaterEqual(x + w, me[0] + me[2])                   # the face itself is whole
        alone = faces.face_rect(me, 1200, 1600)
        self.assertGreater(alone[2], w)                                 # no neighbour: roomier
        bx, by, bw, bh, *_ = faces.bust_rect([10, 10, 400, 400], 600, 800)
        self.assertTrue(bx >= 0 and by >= 0 and bx + bw <= 600 and by + bh <= 800)
        self.assertAlmostEqual(bh / bw, 4 / 3)


class AnalyzeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.char = ch.new_character(self.lib, "Lan", "", [(b"a", ".jpg"), (b"b", ".jpg"), (b"c", ".jpg")])
        self.cid = self.char["id"]
        self.folder = self.lib.char_dir(self.cid)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def qc(self, **kw: object) -> FakeQC:
        return FakeQC({"photo1.jpg": [face(FRIEND, (0, 0, 300, 300)), face(ME, (600, 300, 250, 300))],
                       "photo2.jpg": [face(NEAR_ME, (300, 300, 300, 360), sharp=400)],
                       "photo3.jpg": [face(STRANGER)]}, **kw)  # type: ignore[arg-type]

    def test_analysis_crops_the_right_face_and_feeds_face_refs(self) -> None:
        qc = self.qc()
        char = ch.analyze_character(self.lib, qc, self.cid)
        a = char["analysis"]
        self.assertEqual((a["status"], a["human"], a["subject"]), ("done", True, [1, 0]))
        self.assertEqual([r["size"] > 0 for r in a["photos"]], [True, True, False])   # photo3: someone else
        self.assertEqual([c["file"] for c in a["crops"]], ["mat-2.jpg", "vai-2.jpg", "mat-1.jpg", "vai-1.jpg"])
        self.assertTrue(all((self.folder / c["file"]).is_file() for c in a["crops"]))
        self.assertTrue(a["candidates"])                         # photo1 holds two people
        self.assertTrue(any("không thấy rõ mặt" in w for w in a["warnings"]))
        refs = [Path(p).name for p in ch.face_refs(self.lib, char, 6)]
        self.assertEqual(refs, ["mat-2.jpg", "mat-1.jpg", "vai-2.jpg", "vai-1.jpg", "photo2.jpg"])  # two real faces first,
        # then only the raw photo that holds the character alone (photo1 has a friend, photo3 a stranger)

    def test_user_pick_sticks_and_offline_keeps_crops(self) -> None:
        ch.analyze_character(self.lib, self.qc(), self.cid, chosen=(0, 0))      # "the friend is Lan"
        a = self.lib.character(self.cid)["analysis"]
        self.assertEqual((a["subject"], a["picked"]), ([0, 0], True))
        again = ch.analyze_character(self.lib, self.qc(), self.cid)["analysis"]
        self.assertEqual(again["subject"], [0, 0])                             # re-analysis keeps the pick
        off = ch.analyze_character(self.lib, self.qc(up=False), self.cid)["analysis"]
        self.assertEqual((off["status"], off["human"]), ("offline", True))
        self.assertTrue((self.folder / off["crops"][0]["file"]).is_file())     # nothing deleted

    def test_animals_and_objects_are_left_alone(self) -> None:
        qc = FakeQC({})
        char = ch.analyze_character(self.lib, qc, self.cid)
        self.assertEqual((char["analysis"]["status"], char["analysis"]["human"]), ("no-face", False))
        self.assertEqual([Path(p).name for p in ch.face_refs(self.lib, char, 2)], ["photo1.jpg", "photo2.jpg"])
        ch.make_angles(self.lib, fake_muse_images(), self.cid, ["chinh-dien"], poll=lambda _s: None, qc=qc)
        self.assertNotIn("score", self.lib.character(self.cid)["angles"][0])

    def test_angles_are_redrawn_until_they_look_like_the_person(self) -> None:
        qc = self.qc(scores={"goc-chinh-dien": [0.2, 0.31, 0.25], "goc-cuoi": [0.5], "goc-ngang-trai": []})
        ch.analyze_character(self.lib, qc, self.cid)
        client = fake_muse_images()
        out = ch.make_angles(self.lib, client, self.cid, ["chinh-dien", "cuoi", "ngang-trai"],
                             poll=lambda _s: None, qc=qc)
        by = {a["view"]: a for a in out["angles"]}
        self.assertEqual(client.create_image.call_count, 3 + 1 + 1)    # front: 3 tries, others: first try
        self.assertEqual(by["chinh-dien"]["score"], 0.31)               # best of the three kept
        self.assertEqual(by["cuoi"]["score"], 0.5)
        self.assertNotIn("score", by["ngang-trai"])                     # profile: no face to judge, kept
        self.assertEqual(sorted(p.name for p in self.folder.glob("goc-*")),
                         ["goc-chinh-dien.webp", "goc-cuoi.webp", "goc-ngang-trai.webp"])
        first = client.create_image.call_args_list[0].args[1]
        self.assertEqual(len(first), 3)                                 # 2 face crops + 1 bust, not raw photos
        # a weak front view is not used to steer the other angles, and drifted angles never ride along
        self.assertIn("[图1][图2][图3]", client.create_image.call_args_list[3].args[0])
        ch.analyze_character(self.lib, self.qc(scores={"goc-cuoi": [0.1]}), self.cid)
        names = [Path(p).name for p in ch.face_refs(self.lib, self.lib.character(self.cid), 8)]
        self.assertNotIn("goc-cuoi.webp", names)


class KeyframeLikenessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        lan = ch.new_character(self.lib, "Lan", "", [(b"a", ".jpg")])
        film = films.new_film(self.lib, {"title": "Hẹn", "cast": [lan["id"]], "episodes": 1, "scenes": 1})
        eps = [clean_episode({"title": "Một", "scenes": [{"shot": "Lan cười", "characters": ["Lan"]}]}, {"lan": "Lan"}, 1)]
        self.film = self.lib.update_film(film["id"], episodes=eps, script_status="ready")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_drifted_keyframe_is_redrawn_and_best_kept(self) -> None:
        values = iter([0.2, 0.4])
        client = fake_muse_images()
        out = films.make_keyframes(self.lib, client, self.film["id"], poll=lambda _s: None,
                                   score=lambda _f, _s, _p: next(values))
        scene = out["episodes"][0]["scenes"][0]
        self.assertEqual(client.create_image.call_count, 2)
        self.assertEqual(scene["keyframe_score"], 0.4)
        kdir = self.lib.film_dir(self.film["id"]) / "keyframes"
        self.assertEqual([p.name for p in kdir.iterdir()], [scene["keyframe"]])
        nobody = films.make_keyframes(self.lib, fake_muse_images(), self.film["id"], [scene["id"]],
                                      poll=lambda _s: None, score=lambda *_a: None)
        self.assertNotIn("keyframe_score", nobody["episodes"][0]["scenes"][0])


class ReanalyseWhileRenderingTest(unittest.TestCase):
    setUp, tearDown, qc = AnalyzeTest.setUp, AnalyzeTest.tearDown, AnalyzeTest.qc

    def test_old_crops_stay_until_the_new_ones_are_written(self) -> None:
        """A render queued while the photos are re-analysed must still find mat-1.jpg (it used to
        be deleted before the slow face detection and the job failed as "file not found")."""
        ch.analyze_character(self.lib, self.qc(), self.cid)
        seen: list[bool] = []
        qc = self.qc()
        detect = qc.detect
        qc.detect = lambda images, min_face=40: (seen.append((self.folder / "mat-2.jpg").is_file()), detect(images))[1]
        ch.analyze_character(self.lib, qc, self.cid)
        self.assertEqual(seen, [True])
        (self.folder / "mat-9.jpg").write_bytes(b"old")            # a crop the new analysis no longer makes
        ch.analyze_character(self.lib, self.qc(), self.cid)
        self.assertFalse((self.folder / "mat-9.jpg").exists())
        self.assertFalse(list(self.folder.glob("*.tmp")))


class PhotoKeyframeTest(unittest.TestCase):
    """"Ảnh thật làm khung": the scene opens on the character's own photo, cut to the film frame."""
    setUp, tearDown, qc = AnalyzeTest.setUp, AnalyzeTest.tearDown, AnalyzeTest.qc

    def test_frame_rect_fits_the_aspect_and_keeps_other_faces_out(self) -> None:
        x, y, w, h, ow, oh = faces.frame_rect([600, 300, 250, 300], 1200, 1600, "9:16", [[0, 0, 300, 300]])
        self.assertEqual((ow, oh), (720, 1280))
        self.assertAlmostEqual(h / w, 16 / 9, places=3)
        self.assertTrue(x >= 0 and y >= 0 and x + w <= 1200 and y + h <= 1600)
        self.assertTrue(x <= 600 and x + w >= 850 and y <= 300 and y + h >= 600)   # whole face inside
        self.assertFalse(faces._intrudes((x, y, w, h), [[0, 0, 300, 300]]))         # the friend stays out
        self.assertEqual(faces.frame_rect([500, 400, 200, 200], 1600, 1200, "16:9")[4:], (1280, 720))

    def test_scene_opens_on_the_best_solo_photo(self) -> None:
        qc = self.qc()
        with self.assertRaises(films.FactoryError):              # not analysed yet: say so
            films.photo_keyframe(self.lib, qc, self.film()["id"], self.sid)
        ch.analyze_character(self.lib, qc, self.cid)
        out = films.photo_keyframe(self.lib, qc, self.film()["id"], self.sid)
        scene = out["episodes"][0]["scenes"][0]
        self.assertTrue(scene["keyframe"].startswith(f"{self.sid}-anh-that-"))
        self.assertTrue((self.lib.film_dir(out["id"]) / "keyframes" / scene["keyframe"]).is_file())
        self.assertEqual(qc.crops[-1][0], "photo2.jpg")           # alone in the picture beats the group photo
        self.assertEqual(qc.crops[-1][1][4:], (720, 1280))

    def film(self) -> dict:
        if not hasattr(self, "_film"):
            film = films.new_film(self.lib, {"title": "Hẹn", "cast": [self.cid], "episodes": 1, "scenes": 1})
            eps = [clean_episode({"title": "Một", "scenes": [{"shot": "Lan cười", "characters": ["Lan"]}]},
                                 {"lan": "Lan"}, 1)]
            self._film = self.lib.update_film(film["id"], episodes=eps, script_status="ready")
            self.sid = eps[0]["scenes"][0]["id"]
        return self._film


if __name__ == "__main__":
    unittest.main()
