from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import brain, login
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.studio import Studio

from fake_server import FakeMuse


class ParseEmailsTest(unittest.TestCase):
    def test_lines_labels_and_secrets_dropped(self) -> None:
        text = ("a@x.com | Kênh bán hàng | matkhau123\n"
                "b@y.com\tpass\n"
                "   \n"
                "không phải email\n"
                "A@X.com\n"
                "c@z.com, Shop 2")
        self.assertEqual(login.parse_emails(text),
                         [("a@x.com", "Kênh bán hàng"), ("b@y.com", ""), ("c@z.com", "Shop 2")])
        self.assertEqual(login.parse_emails("e@x.com | Hunter2!"), [("e@x.com", "")])   # looks like a password

    def test_password_never_becomes_a_long_label(self) -> None:
        self.assertEqual(login.parse_emails("d@x.com | " + "p" * 60), [("d@x.com", "")])


class SkillTest(unittest.TestCase):
    def test_skill_carries_rules_and_lessons_and_prompt_wraps_it(self) -> None:
        skill = brain.muse_skill("BÀI HỌC TỪ CÁC VIDEO ĐÃ DỰNG:\n- Không cảnh hôn.")
        self.assertTrue(skill.startswith("---\nname: xuong-phim\n"))
        self.assertIn("Không hỏi lại", skill)
        self.assertIn("## Bài học từ các video đã dựng\n\n- Không cảnh hôn.", skill)
        self.assertNotIn("## Bài học", brain.muse_skill(""))
        prompt = brain.teach_prompt(skill)
        self.assertIn(brain.SKILL_PATH, prompt)
        self.assertTrue(prompt.endswith(skill + "===="))


class StudioLoginTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = FakeMuse().__enter__()
        self.studio = Studio(Settings(server=self.fake.url, api_key="k", output_dir=root / "out",
                                      db_path=root / "out" / "f.db"))

    def tearDown(self) -> None:
        self.fake.__exit__()
        self.tmp.cleanup()

    def test_one_window_per_email_and_cap(self) -> None:
        started = []
        with mock.patch.object(login.Login, "start", lambda self: started.append(self.email)), \
                mock.patch("muse_factory.studio.time.sleep"):
            view = self.studio.start_login({"emails": "a@x.com\nb@x.com | Kênh B"})
            self.assertEqual(started, ["a@x.com", "b@x.com"])
            self.assertEqual([j["label"] for j in view["logins"]], ["a@x.com", "Kênh B"])
            with mock.patch.object(login.Login, "is_alive", lambda self: True):
                with self.assertRaises(FactoryError):
                    self.studio.start_login({"emails": "\n".join(f"u{i}@x.com" for i in range(5))})

    def test_saver_adds_new_or_refreshes_same_label(self) -> None:
        client = self.studio.client
        with mock.patch.object(client, "accounts", return_value={"accounts": [{"id": "A1", "label": "Shop"}]}), \
                mock.patch.object(client, "update_cookies") as update, \
                mock.patch.object(client, "import_cookies", return_value={"added": [{"label": "Mới"}]}) as add:
            save = self.studio._login_saver("")
            self.assertIn("đăng nhập lại", save({"hatch_sess": "s"}, {}, "Shop"))
            update.assert_called_once_with("A1", {"hatch_sess": "s"}, {})
            self.assertIn("Đã thêm", save({"hatch_sess": "t"}, {"hatch_sess": 9}, "Mới"))
            add.assert_called_once_with({"hatch_sess": "t"}, {"hatch_sess": 9}, "Mới")

    def test_teach_needs_an_account(self) -> None:
        with mock.patch.object(self.studio.client, "accounts", return_value={"accounts": []}):
            with self.assertRaises(FactoryError):
                self.studio.teach_muse()

    def test_teach_marks_each_account(self) -> None:
        accounts = {"accounts": [{"id": "A1", "label": "Một"}, {"id": "A2", "enabled": False}]}
        with mock.patch.object(self.studio.client, "accounts", return_value=accounts), \
                mock.patch.object(self.studio.slow, "chat_on", return_value="ĐÃ LƯU") as chat:
            self.studio.teach_muse()
            self.studio.chores["teach"].join(5)
        chat.assert_called_once()
        self.assertEqual(chat.call_args.args[0], "A1")
        self.assertEqual(self.studio.teaching["A1"]["state"], "xong")


if __name__ == "__main__":
    unittest.main()


class ProxyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = FakeMuse().__enter__()
        self.studio = Studio(Settings(server=self.fake.url, api_key="k", output_dir=root / "out",
                                      db_path=root / "out" / "f.db"))

    def tearDown(self) -> None:
        self.fake.__exit__()
        self.tmp.cleanup()

    def test_proxy_is_tested_before_saving_and_reopens_video(self) -> None:
        slow = self.studio.slow
        with mock.patch.object(slow, "test_proxy", return_value={"proxy_reachable": True, "session_ok": True,
                                                                 "exit_ip": "1.2.3.4"}) as test, \
                mock.patch.object(slow, "set_proxy") as save, mock.patch.object(slow, "video_ok") as ok:
            r = self.studio.set_proxy("A1", {"server": "socks5://u:p@host:1080"})
        test.assert_called_once_with("A1", "socks5://u:p@host:1080")
        save.assert_called_once_with("A1", "socks5://u:p@host:1080")
        ok.assert_called_once_with("A1")
        self.assertIn("1.2.3.4", r["message"])

    def test_dead_proxy_is_not_saved_and_bad_text_refused(self) -> None:
        slow = self.studio.slow
        with mock.patch.object(slow, "test_proxy", return_value={"proxy_reachable": False}), \
                mock.patch.object(slow, "set_proxy") as save:
            with self.assertRaises(FactoryError):
                self.studio.set_proxy("A1", {"server": "http://host:8080"})
            with self.assertRaises(FactoryError):
                self.studio.set_proxy("A1", {"server": "host:8080"})
        save.assert_not_called()

    def test_no_video_account_gets_its_own_health(self) -> None:
        data = {"accounts": [{"id": "A1", "label": "Một", "enabled": True, "ok": True},
                             {"id": "A2", "label": "Hai", "enabled": True, "ok": True, "proxy": {"server": "http://p:1"}}]}
        with mock.patch.object(self.studio.client, "accounts", return_value=data), \
                mock.patch.object(self.studio.status, "accounts", return_value=data), \
                mock.patch.object(self.studio.status, "no_video", return_value={"A1"}):
            view = {a["id"]: a for a in self.studio.accounts()["accounts"]}
            alerts = self.studio.account_alerts()
        self.assertTrue(view["A1"]["no_video"])
        self.assertEqual(view["A1"]["health"]["label"], "Không tạo được video ở khu vực này")
        self.assertEqual(view["A2"]["proxy"], "http://p:1")
        self.assertEqual([a["id"] for a in alerts], ["A1"])
