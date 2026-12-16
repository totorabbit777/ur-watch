import json
import unittest
import urllib.error
from unittest import mock
from datetime import datetime, timedelta, timezone
import watch

JST = timezone(timedelta(hours=9))
T0 = datetime(2026, 12, 8, 15, 0, tzinfo=JST)
D = [{"id": "40_2260", "name": "つぐみ台", "ward": "川崎市多摩区", "min": 48, "max": 48, "rank": 1,
      "commute": "徒歩 9.0km / 120分｜電車 徒歩5分→A駅→川崎→徒歩8分(計48分)"},
     {"id": "20_3330", "name": "蒲田駅前ハイツ", "ward": "大田区", "min": 9, "max": 9}]


def room(i, typ="3LDK", rent="114,800円", area="78"):
    return {"id": i, "name": i + "号室", "type": typ, "floorspace": area + "&#13217;", "floor": "5階",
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
    def test_match_rule_by_area(self):
        for a, exp in [("55㎡", True), ("54.9㎡", False), ("60㎡", True), ("59.9㎡", True), ("76㎡", True), ("55.5㎡", True), ("45㎡", False),
                       ("", False), ("㎡", False), (" 61㎡", True)]:
            self.assertEqual(watch.is_match({"area": a}), exp, a)

    def test_layout_is_ignored(self):
        self.assertTrue(watch.is_match({"area": "65㎡", "type": "2LDK"}))
        self.assertTrue(watch.is_match({"area": "65㎡", "type": "3DK"}))
        self.assertFalse(watch.is_match({"area": "50㎡", "type": "4LDK"}))

    def test_first_run_summary_and_zero(self):
        _, notes, _, st, _ = watch.run_once(D, fake({}), {}, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("0件", notes[0])
        _, notes, _, st, _ = watch.run_once(D, fake({"40_2260": [room("000040503")]}), {}, T0)
        self.assertIn("1件", notes[0])
        self.assertIn("114,800円", notes[0])
        self.assertIn("78㎡", notes[0])
        self.assertIn("共益費 5,600円", notes[0])

    def test_only_new_matching_notified(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        # 変化なし -> 通知なし
        s2, notes, ev, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T0)
        self.assertEqual(notes, [])
        self.assertEqual(ev, [])
        # 3LDK追加 + 2LDK追加 -> 3LDKのみ通知、eventsは両方
        s3, notes, ev, st, _ = watch.run_once(D, fake({"40_2260": [room("A"), room("B"), room("C", "2LDK", area="45")]}), s2, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("B号室", notes[0])
        self.assertNotIn("C号室", notes[0])
        self.assertEqual(len(ev), 2)
        self.assertEqual(st["new_match"], 1)

    def test_disappear_of_small_room_logged_not_notified(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A", area="45")]}), {}, T0)
        _, notes, ev, _, lt = watch.run_once(D, fake({}), s, T0 + timedelta(hours=1))
        self.assertEqual(notes, [])
        self.assertEqual(lt, [])
        self.assertEqual([e[1] for e in ev], ["disappear"])

    def test_readded_room_notified_again(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        s, _, _, _, _ = watch.run_once(D, fake({}), s, T0)
        _, notes, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T0)
        self.assertEqual(len(notes), 1)

    def test_failure_keeps_previous_and_no_false_new(self):
        D3 = D + [{"id": "40_1510", "name": "鶴見町", "ward": "横浜市鶴見区", "min": 11, "max": 11}]
        s, _, _, _, _ = watch.run_once(D3, fake({"40_2260": [room("A")]}), {}, T0)
        s2, notes, ev, st, _ = watch.run_once(D3, fake({"40_2260": [room("A")]}, fail=("40_2260",)), s, T0)
        self.assertEqual(notes, [])
        self.assertEqual(ev, [])  # 失敗した団地の部屋は消えた扱いにしない
        self.assertIn("40_2260:A", s2["rooms"])
        self.assertEqual(st["failed"], 1)
        # 復旧後に同じ部屋が新着扱いにならない
        _, notes, _, _, _ = watch.run_once(D3, fake({"40_2260": [room("A")]}), s2, T0)
        self.assertEqual(notes, [])

    def test_alert_when_half_fail_and_rate_limited(self):
        s, _, _, _, _ = watch.run_once(D, fake({}), {}, T0)
        allfail = fake({}, fail=("40_2260", "20_3330"))
        s, notes, _, _, _ = watch.run_once(D, allfail, s, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("取得エラー", notes[0])
        s, notes, _, _, _ = watch.run_once(D, allfail, s, T0 + timedelta(minutes=30))
        self.assertEqual(notes, [])  # 6時間以内は再通知しない
        s, notes, _, _, _ = watch.run_once(D, allfail, s, T0 + timedelta(hours=7))
        self.assertEqual(len(notes), 1)
        s, notes, _, _, _ = watch.run_once(D, fake({}), s, T0 + timedelta(hours=8))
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
        _, notes, _, _, _ = watch.run_once(D, fake({"40_2260": rows}), {}, T0)
        self.assertEqual(len(notes), 1)
        self.assertIn("60件", notes[0].split("\n\n")[0])

    def test_title_names(self):
        self.assertEqual(watch.title_names(["A"]), "A")
        self.assertEqual(watch.title_names(["A", "B", "C"]), "A、B、C")
        self.assertEqual(watch.title_names(["A", "A"]), "A")
        self.assertEqual(watch.title_names(["A", "B", "C", "D"]), "A、B、C ほか")
        self.assertEqual(watch.title_names(["A", "B", "A", "C", "B"]), "A、B、C")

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
        self.assertEqual(body["assignees"], ["u"])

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

    def test_first_run_intro_and_everything_baseline(self):
        s, notes, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A"), room("B", area="45")]}), {}, T0)
        self.assertNotIn("お知らせします", notes[0])
        self.assertTrue(notes[0].split("\n\n", 1)[1].startswith("### "))  # 説明文なし、1行目から空室情報
        self.assertTrue(all(r["baseline"] for r in s["rooms"].values()))
        self.assertEqual(s["scanned"], sorted(d["id"] for d in D))

    def test_gone_baseline_room_creates_issue_and_lifetime(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        T1 = T0 + timedelta(hours=3, minutes=30)
        s2, notes, ev, _, lt = watch.run_once(D, fake({}), s, T1)
        self.assertEqual(len(notes), 1)
        self.assertIn("消滅", notes[0].split("\n\n")[0])
        self.assertIn("3時間30分以上（監視開始前から公開中）", notes[0])
        self.assertNotIn("判別できません", notes[0])
        self.assertEqual(len(lt), 1)
        self.assertEqual(lt[0][1:], ["つぐみ台", "40_2260:A", "3LDK", "78㎡", "114,800円",
                                     T0.isoformat(timespec="seconds"), 210, True])
        self.assertNotIn("40_2260:A", s2["rooms"])

    def test_gone_room_seen_after_start_is_not_baseline(self):
        s, _, _, _, _ = watch.run_once(D, fake({}), {}, T0)
        s, notes, _, _, _ = watch.run_once(D, fake({"40_2260": [room("B")]}), s, T0 + timedelta(hours=1))
        self.assertFalse(s["rooms"]["40_2260:B"]["baseline"])
        self.assertEqual(len(notes), 1)
        self.assertNotIn("監視に追加する前", notes[0])
        _, notes, _, _, lt = watch.run_once(D, fake({}), s, T0 + timedelta(hours=1, minutes=45))
        self.assertIn("**公開期間**: 約45分", notes[0])
        self.assertEqual((lt[0][7], lt[0][8]), (45, False))

    def test_rooms_of_newly_watched_danchi_are_baseline(self):
        s, _, _, _, _ = watch.run_once(D[:1], fake({}), {}, T0)
        s2, notes, _, _, _ = watch.run_once(D, fake({"20_3330": [room("X")]}), s, T0 + timedelta(hours=1))
        self.assertTrue(s2["rooms"]["20_3330:X"]["baseline"])
        self.assertEqual(len(notes), 1)
        self.assertNotIn("監視に追加する前", notes[0])

    def test_reappeared_room_is_not_baseline_and_restarts_clock(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        s, _, _, _, _ = watch.run_once(D, fake({}), s, T0 + timedelta(hours=1))
        T2 = T0 + timedelta(hours=2)
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T2)
        r = s["rooms"]["40_2260:A"]
        self.assertFalse(r["baseline"])
        self.assertEqual(r["first_seen"], T2.isoformat(timespec="seconds"))

    def test_failed_danchi_never_counts_as_gone(self):
        D3 = D + [{"id": "40_1510", "name": "鶴見町", "ward": "横浜市鶴見区", "min": 11, "max": 11}]
        s, _, _, _, _ = watch.run_once(D3, fake({"40_2260": [room("A")]}), {}, T0)
        _, notes, ev, _, lt = watch.run_once(D3, fake({}, fail=("40_2260",)), s, T0 + timedelta(hours=1))
        self.assertEqual((notes, ev, lt), ([], [], []))

    def test_danchi_removed_from_watchlist_is_not_a_disappearance(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        s2, notes, ev, _, lt = watch.run_once(D[1:], fake({}), s, T0 + timedelta(hours=1))
        self.assertEqual((notes, ev, lt), ([], [], []))
        self.assertNotIn("40_2260:A", s2["rooms"])

    def test_new_and_gone_in_same_run_make_two_issues_new_first(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        _, notes, _, st, lt = watch.run_once(D, fake({"40_2260": [room("B")]}), s, T0 + timedelta(hours=2))
        self.assertEqual(len(notes), 2)
        self.assertIn("新着", notes[0].split("\n\n")[0])
        self.assertIn("消滅", notes[1].split("\n\n")[0])
        self.assertEqual(notes[0].split("\n\n")[0], "🟢【新着】No.1 つぐみ台")
        self.assertEqual(notes[1].split("\n\n")[0], "🔴【消滅】No.1 つぐみ台")
        self.assertEqual((st["new_match"], st["gone_match"], len(lt)), (1, 1, 1))

    def test_issue_titles_have_marker_symbols(self):
        s, first, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        self.assertTrue(first[0].startswith("🔵"))
        s, added, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A"), room("B")]}), s, T0 + timedelta(hours=1))
        self.assertTrue(added[0].startswith("🟢"))
        s, gone, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T0 + timedelta(hours=2))
        self.assertTrue(gone[0].startswith("🔴"))
        _, alert, _, _, _ = watch.run_once(D, fake({}, fail=("40_2260", "20_3330")), s, T0 + timedelta(hours=3))
        self.assertTrue(alert[0].startswith("⚠️"))

    def test_no_label_in_title_and_commute_in_body(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        _, notes, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A"), room("B")]}), s, T0 + timedelta(hours=1))
        title, body = notes[0].split("\n\n", 1)
        self.assertEqual(title, "🟢【新着】No.1 つぐみ台")
        self.assertNotIn("通勤", title)
        self.assertIn("### No.1 つぐみ台（川崎市多摩区）", body)
        self.assertIn("- **通勤(徒歩)**: 9.0km / 120分", body)
        self.assertIn("- **通勤(電車)**: 徒歩5分→A駅→川崎→徒歩8分(計48分)", body)

    def test_walk_only_commute_has_no_train_line(self):
        items = watch.commute_items({"commute": "徒歩 0.2km / 2分"})
        self.assertEqual(items, ["- **通勤(徒歩)**: 0.2km / 2分"])

    def test_label_without_rank_falls_back_to_name(self):
        self.assertEqual(watch.label({"name": "X"}), "X")
        self.assertEqual(watch.commute_items({"name": "X"}), [])

    def test_title_order_follows_danchi_order(self):
        D2 = [dict(D[1], rank=1), dict(D[0], rank=2)]  # 蒲田が先
        s, _, _, _, _ = watch.run_once(D2, fake({}), {}, T0)
        _, notes, _, _, _ = watch.run_once(D2, fake({"40_2260": [room("A")], "20_3330": [room("A")]}), s, T0 + timedelta(hours=1))
        self.assertEqual(notes[0].split("\n\n")[0], "🟢【新着】No.1 蒲田駅前ハイツ、No.2 つぐみ台")

    def test_fmt_duration(self):
        for m, exp in [(0, "0分"), (5, "5分"), (59, "59分"), (60, "1時間0分"), (150, "2時間30分"),
                       (1380, "23時間0分"), (1440, "1日0時間"), (1500, "1日1時間")]:
            self.assertEqual(watch.fmt_duration(m), exp, m)

    def test_room_with_unreadable_area_is_ignored(self):
        _, notes, _, st, _ = watch.run_once(D, fake({"40_2260": [room("A", area="")]}), {"rooms": {}}, T0)
        self.assertEqual((notes, st["match"]), ([], 0))

    def test_room_without_id_skipped(self):
        got = watch.fetch_rooms(lambda p, d: [{"name": "x"}, room("A")], "40_2260")
        self.assertEqual([r["id"] for r in got], ["A"])

    # ---- スナップショット ----
    def test_snapshot_targets_only_new_matching(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        t1 = T0 + timedelta(hours=1)
        s2, _, _, _, _ = watch.run_once(
            D, fake({"40_2260": [room("A"), room("B"), room("C", area="50")]}), s, t1)
        got = watch.new_match_targets(s, s2, t1)
        self.assertEqual([g["key"] for g in got], ["40_2260:B"])
        self.assertEqual(got[0]["dir"], "snapshots/2026-12-08/1600_40_2260_B")
        self.assertTrue(got[0]["url"].startswith("https://www.ur-net.go.jp/"))

    def test_snapshot_none_on_first_run_or_no_change(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        self.assertEqual(watch.new_match_targets({}, s, T0), [])
        s2, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), s, T0 + timedelta(hours=1))
        self.assertEqual(watch.new_match_targets(s, s2, T0), [])

    def test_snapshot_none_when_danchi_fetch_fails(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        s2, _, _, _, _ = watch.run_once(D, fake({}, fail=("40_2260",)), s, T0 + timedelta(hours=1))
        self.assertEqual(watch.new_match_targets(s, s2, T0), [])

    def test_snapshot_links_only_on_new_issue(self):
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        t1 = T0 + timedelta(hours=1)
        s2, notes, _, _, _ = watch.run_once(D, fake({"40_2260": [room("B")]}), s, t1)
        targets = watch.new_match_targets(s, s2, t1)
        out = watch.add_snapshot_links(notes, targets, "me/ur-watch", "main")
        self.assertIn("https://github.com/me/ur-watch/tree/main/snapshots/2026-12-08/1600_40_2260_B", out[0])
        self.assertNotIn("スナップショット", out[1])  # 消滅Issueには付けない
        self.assertEqual(watch.add_snapshot_links(notes, [], "me/ur-watch"), notes)

    def test_write_snapshots_creates_info_and_pending(self):
        import os
        import tempfile
        s, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A")]}), {}, T0)
        t1 = T0 + timedelta(hours=1)
        s2, _, _, _, _ = watch.run_once(D, fake({"40_2260": [room("A"), room("B")]}), s, t1)
        targets = watch.new_match_targets(s, s2, t1)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(watch, "BASE", tmp):
            pend = watch.write_snapshots(targets, t1)
            info = json.load(open(os.path.join(tmp, targets[0]["dir"], "info.json"), encoding="utf-8"))
            self.assertEqual(info["room"]["id"], "B")
            self.assertEqual(info["captured_at"], t1.isoformat(timespec="seconds"))
            self.assertEqual(json.load(open(os.path.join(tmp, "pending_snapshots.json")))[0]["key"], "40_2260:B")
            self.assertEqual(len(pend), 1)

    def test_write_snapshots_empty_writes_nothing(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(watch, "BASE", tmp):
            self.assertEqual(watch.write_snapshots([], T0), [])
            self.assertFalse(os.path.exists(os.path.join(tmp, "pending_snapshots.json")))


if __name__ == "__main__":
    unittest.main()
