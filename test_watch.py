import json
import unittest
import urllib.error
from unittest import mock
from datetime import datetime, timedelta, timezone
import watch

JST = timezone(timedelta(hours=9))
T0 = datetime(2026, 12, 8, 15, 0, tzinfo=JST)
D = [{"id": "40_2260", "name": "つぐみ台", "ward": "川崎市多摩区", "min": 48, "max": 48},
     {"id": "20_3330", "name": "蒲田駅前ハイツ", "ward": "大田区", "min": 9, "max": 9}]


def room(i, typ="3LDK", rent="114,800円"):
    return {"id": i, "name": i + "号室", "type": typ, "floorspace": "78&#13217;", "floor": "5階",
            "rent": rent, "commonfee": "（5,600円）", "urlDetail": "/chintai/x_room.html?JKSS=" + i}


def fake(table, fail=()):
    calls = []

    def post(path, data):
        calls.append(data)
        did = data["id"]
        if did in fail:
            raise RuntimeError("boom")
        rows = table.get(did, [])
        if data["mode"] == "init":
            return rows[:10] if rows else None
        idx = [r["id"] for r in rows].index(data["last_id"]) + 1
        return rows[idx:idx + 10]
    post.calls = calls
    return post


class T(unittest.TestCase):
    def test_match_rule(self):
        for t, exp in [("3LDK", True), ("3LDK+S", True), ("4K", True), ("4DK", True), ("4LDK", True),
                       ("3DK", False), ("2LDK", False), ("1K", False), ("", False)]:
            self.assertEqual(watch.is_match({"type": t}), exp, t)

    def test_first_run_summary_and_zero(self):
        _, notes, _, st = watch.run_once(D, fake({}), {}, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("0件", notes[0])
        _, notes, _, st = watch.run_once(D, fake({"40_2260": [room("000040503")]}), {}, T0)
        self.assertIn("1件", notes[0])
        self.assertIn("114,800円", notes[0])
        self.assertIn("78㎡", notes[0])
        self.assertIn("共益費5,600円", notes[0])

    def test_only_new_matching_notified(self):
        s, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        # 変化なし -> 通知なし
        s2, notes, ev, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T0)
        self.assertEqual(notes, [])
        self.assertEqual(ev, [])
        # 3LDK追加 + 2LDK追加 -> 3LDKのみ通知、eventsは両方
        s3, notes, ev, st = watch.run_once(D, fake({"40_2260": [room("A"), room("B"), room("C", "2LDK")]}), s2, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("B号室", notes[0])
        self.assertNotIn("C号室", notes[0])
        self.assertEqual(len(ev), 2)
        self.assertEqual(st["new_match"], 1)

    def test_disappear_logged_not_notified(self):
        s, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        _, notes, ev, _ = watch.run_once(D, fake({}), s, T0)
        self.assertEqual(notes, [])
        self.assertEqual([e[1] for e in ev], ["disappear"])

    def test_readded_room_notified_again(self):
        s, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        s, _, _, _ = watch.run_once(D, fake({}), s, T0)
        _, notes, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T0)
        self.assertEqual(len(notes), 1)

    def test_failure_keeps_previous_and_no_false_new(self):
        D3 = D + [{"id": "40_1510", "name": "鶴見町", "ward": "横浜市鶴見区", "min": 11, "max": 11}]
        s, _, _, _ = watch.run_once(D3, fake({"40_2260": [room("A")]}), {}, T0)
        s2, notes, ev, st = watch.run_once(D3, fake({"40_2260": [room("A")]}, fail=("40_2260",)), s, T0)
        self.assertEqual(notes, [])
        self.assertEqual(ev, [])  # 失敗した団地の部屋は消えた扱いにしない
        self.assertIn("40_2260:A", s2["rooms"])
        self.assertEqual(st["failed"], 1)
        # 復旧後に同じ部屋が新着扱いにならない
        _, notes, _, _ = watch.run_once(D3, fake({"40_2260": [room("A")]}), s2, T0)
        self.assertEqual(notes, [])

    def test_alert_when_half_fail_and_rate_limited(self):
        s, _, _, _ = watch.run_once(D, fake({}), {}, T0)
        allfail = fake({}, fail=("40_2260", "20_3330"))
        s, notes, _, _ = watch.run_once(D, allfail, s, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("取得エラー", notes[0])
        s, notes, _, _ = watch.run_once(D, allfail, s, T0 + timedelta(minutes=30))
        self.assertEqual(notes, [])  # 6時間以内は再通知しない
        s, notes, _, _ = watch.run_once(D, allfail, s, T0 + timedelta(hours=7))
        self.assertEqual(len(notes), 1)
        s, notes, _, _ = watch.run_once(D, fake({}), s, T0 + timedelta(hours=8))
        self.assertNotIn("alert_ts", s)

    def test_paging_over_10_rooms(self):
        rows = [room("R%02d" % i) for i in range(25)]
        post = fake({"40_2260": rows})
        got = watch.fetch_rooms(post, "40_2260")
        self.assertEqual(len(got), 25)
        self.assertEqual(post.calls[0]["mode"], "init")
        self.assertEqual(post.calls[1]["mode"], "add")
        self.assertEqual(post.calls[1]["last_id"], "R09")

    def test_exactly_10_rooms_and_null(self):
        rows = [room("R%02d" % i) for i in range(10)]
        self.assertEqual(len(watch.fetch_rooms(fake({"40_2260": rows}), "40_2260")), 10)
        self.assertEqual(watch.fetch_rooms(fake({}), "40_2260"), [])

    def test_bad_response_raises(self):
        with self.assertRaises(ValueError):
            watch.fetch_rooms(lambda p, d: {"error": 1}, "40_2260")

    def test_prefecture_code(self):
        post = fake({})
        watch.fetch_rooms(post, "20_3330")
        watch.fetch_rooms(post, "40_2260")
        self.assertEqual([c["tdfk"] for c in post.calls], ["13", "14"])

    def test_many_rooms_single_note(self):
        rows = [room("R%03d" % i) for i in range(60)]
        _, notes, _, _ = watch.run_once(D, fake({"40_2260": rows}), {}, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("60件", notes[0].split("\n\n")[0])

    def test_send_issue_request(self):
        seen = {}

        class Resp:
            status = 201
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_open(req, timeout=0):
            seen["req"] = req
            return Resp()

        with mock.patch("urllib.request.urlopen", fake_open):
            watch.send_issue("u/r", "tok", "【T】1件\n\n**本文** [詳細](http://x)")
        req = seen["req"]
        self.assertEqual(req.full_url, "https://api.github.com/repos/u/r/issues")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["title"], "【T】1件")
        self.assertIn("本文", body["body"])

    def test_send_issue_title_only_and_truncation(self):
        seen = []

        class Resp:
            status = 201
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with mock.patch("urllib.request.urlopen", lambda req, timeout=0: (seen.append(req), Resp())[1]):
            watch.send_issue("u/r", "tok", "タイトルのみ")
            watch.send_issue("u/r", "tok", "T\n\n" + "あ" * 70000)
        self.assertEqual(json.loads(seen[0].data)["body"], "タイトルのみ")
        self.assertEqual(len(json.loads(seen[1].data)["body"]), watch.MAX_BODY)

    def test_send_issue_http_error_raises(self):
        err = urllib.error.HTTPError("u", 403, "Forbidden", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError):
                watch.send_issue("u/r", "tok", "T\n\nbody")

    def test_send_issue_unexpected_status_raises(self):
        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with mock.patch("urllib.request.urlopen", lambda req, timeout=0: Resp()):
            with self.assertRaises(RuntimeError):
                watch.send_issue("u/r", "tok", "T\n\nbody")

    def test_github_target_requires_both_env(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(watch.github_target())
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "t"}, clear=True):
            self.assertIsNone(watch.github_target())
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "u/r"}, clear=True):
            self.assertEqual(watch.github_target(), ("u/r", "t"))

    def test_room_without_id_skipped(self):
        got = watch.fetch_rooms(lambda p, d: [{"name": "x"}, room("A")], "40_2260")
        self.assertEqual([r["id"] for r in got], ["A"])


if __name__ == "__main__":
    unittest.main()
