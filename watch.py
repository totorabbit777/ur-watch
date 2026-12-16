#!/usr/bin/env python3
# UR賃貸 空室ウォッチャー: 床面積55㎡以上の新着・消滅をGitHub Issueで通知する
import argparse
import csv
import fcntl
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
API = "https://chintai.r6.ur-net.go.jp/chintai/api/"
SITE = "https://www.ur-net.go.jp"
JST = timezone(timedelta(hours=9))
PAGE = 10
MAX_ROOMS = 200
MIN_AREA = 55  # 監視対象: 床面積55㎡以上(間取りは問わない)
ALERT_INTERVAL = 6 * 3600
MAX_BODY = 60000  # Issue本文の上限は65536文字
SNAP_DIR = "snapshots"  # 新着空室の詳細ページのスナップショット置き場
PENDING = "pending_snapshots.json"  # ブラウザでの保存待ち一覧(コミットしない)


def p(name):
    return os.path.join(BASE, name)


def now_jst():
    return datetime.now(JST)


def post_form(path, data, timeout=20, retries=2):
    body = urllib.parse.urlencode(data).encode()
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(
                API + path, data=body,
                headers={"User-Agent": "ur-watch/1.0 (personal use)",
                         "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa
            last = e
            time.sleep(2 * (i + 1))
    raise last


def fetch_rooms(post, danchi_id):
    tdfk = "13" if danchi_id.startswith("20_") else "14"
    base = {"rent_low": "", "rent_high": "", "floorspace_low": "",
            "floorspace_high": "", "tdfk": tdfk}
    rooms, seen = [], set()
    data = post("room/list/", dict(base, mode="init", id=danchi_id))
    while True:
        if data is None:
            data = []
        if not isinstance(data, list):
            raise ValueError("unexpected response")
        new = [r for r in data if isinstance(r, dict) and r.get("id") and r["id"] not in seen]
        for r in new:
            seen.add(r["id"])
            rooms.append(r)
        if len(data) < PAGE or not new or len(rooms) >= MAX_ROOMS:
            break
        data = post("room/list/", dict(base, mode="add", id=danchi_id, last_id=data[-1]["id"]))
    return rooms


def room_info(r):
    fee = html.unescape(r.get("commonfee") or "").strip("（）() ")
    return {
        "id": r["id"],
        "name": r.get("name") or r["id"],
        "type": r.get("type") or "",
        "area": html.unescape(r.get("floorspace") or ""),
        "floor": r.get("floor") or "",
        "rent": r.get("rent") or "",
        "fee": fee,
        "url": SITE + (r.get("urlDetail") or ""),
    }


def area_of(info):
    m = re.match(r"\s*(\d+(?:\.\d+)?)", info["area"])
    return float(m.group(1)) if m else None


def is_match(info):
    a = area_of(info)
    return a is not None and a >= MIN_AREA


def label(d):
    """Issueのタイトル・本文用の団地ラベル: 「No.4 団地名」(No未設定なら団地名のみ)。"""
    return "No.{} {}".format(d["rank"], d["name"]) if d.get("rank") else d["name"]


def commute_items(d):
    """通勤の箇条書き行: 徒歩のみ、または徒歩+電車(danchi.jsonのcommuteを「｜電車 」で分割)。"""
    if not d.get("commute"):
        return []
    walk, _, train = d["commute"].partition("｜電車 ")
    items = ["- **通勤(徒歩)**: {}".format(walk.replace("徒歩 ", "", 1))]
    if train:
        items.append("- **通勤(電車)**: {}".format(train))
    return items


def head_lines(d, name, rtype, area, floor, rent, fee=None):
    mins = "{}分".format(d["min"]) if d["min"] == d["max"] else "{}〜{}分".format(d["min"], d["max"])
    rent_s = "{}（共益費 {}）".format(rent, fee) if fee else rent
    return (["### {}（{}）".format(label(d), d["ward"]),
             "- **部屋**: {} ｜ {} ｜ {} ｜ {}".format(name, rtype, area, floor),
             "- **家賃**: {}".format(rent_s),
             "- **川崎駅**: {}".format(mins)]
            + commute_items(d))


def fmt_room(d, r):
    lines = head_lines(d, r["name"], r["type"], r["area"], r["floor"], r["rent"], r["fee"])
    lines.append("- [詳細を見る]({})".format(r["url"]))
    return "\n".join(lines)


def fmt_duration(minutes):
    minutes = int(minutes)
    if minutes < 60:
        return "{}分".format(minutes)
    h, m = divmod(minutes, 60)
    if h < 24:
        return "{}時間{}分".format(h, m)
    d, h = divmod(h, 24)
    return "{}日{}時間".format(d, h)


def gone_minutes(v, now):
    return (now - datetime.fromisoformat(v["first_seen"])).total_seconds() / 60


def fmt_gone(d, v, now):
    dur = fmt_duration(gone_minutes(v, now))
    span = "{}以上（監視開始前から公開中）".format(dur) if v["baseline"] else "約{}".format(dur)
    first = v["first_seen"][5:16].replace("T", " ")
    lines = head_lines(d, v["name"], v["type"], v["area"], v["floor"], v["rent"])
    lines += ["- **公開期間**: {}".format(span),
              "- **発見**: {} ／ **消滅確認**: {}".format(first, now.strftime("%m-%d %H:%M"))]
    return "\n".join(lines)


def title_names(names, limit=3):
    """団地名を重複なし・出現順に並べ、limit超過分は「ほか」にする。"""
    uniq = list(dict.fromkeys(names))
    return "、".join(uniq[:limit]) + (" ほか" if len(uniq) > limit else "")


def build_note(title, lines):
    return title + "".join("\n\n" + ln for ln in lines)


def run_once(danchi, post, state, now):
    """戻り値: (新しいstate, 通知メッセージのリスト, events, stats, lifetimes)"""
    prev = state.get("rooms", {})
    first_run = "rooms" not in state
    scanned = set(state.get("scanned", []))
    cur, events = {}, []
    ok_ids, failed = [], []
    for d in danchi:
        did = d["id"]
        try:
            rooms = [room_info(r) for r in fetch_rooms(post, did)]
        except Exception as e:  # noqa
            failed.append((did, str(e)[:100]))
            for k, v in prev.items():
                if k.startswith(did + ":"):
                    cur[k] = v
            continue
        ok_ids.append(did)
        for r in rooms:
            key = did + ":" + r["id"]
            old = prev.get(key)
            r["first_seen"] = old["first_seen"] if old else now.isoformat(timespec="seconds")
            # 監視開始前(または団地を監視に追加する前)から公開されていた可能性がある部屋は基線扱い
            r["baseline"] = old["baseline"] if old else did not in scanned
            cur[key] = r
        time.sleep(post.delay if hasattr(post, "delay") else 0)
    by_id = {d["id"]: d for d in danchi}
    order = {d["id"]: i for i, d in enumerate(danchi)}  # 通知はdanchi.jsonの並び(No順)にする
    ok = set(ok_ids)
    appeared = [k for k in cur if k not in prev and k.split(":")[0] in ok]
    gone = [k for k in prev if k not in cur and k.split(":")[0] in ok]
    for k in appeared:
        events.append((now, "appear", k, by_id[k.split(":")[0]]["name"], cur[k]["type"], cur[k]["rent"], is_match(cur[k])))
    for k in gone:
        v = prev[k]
        did = k.split(":")[0]
        events.append((now, "disappear", k, by_id[did]["name"], v["type"], v["rent"], is_match(v)))
    matches_now = [k for k in cur if is_match(cur[k])]
    new_match = [k for k in appeared if is_match(cur[k])]
    gone_match = sorted((k for k in gone if is_match(prev[k])), key=lambda k: (order[k.split(":")[0]], k))
    lifetimes = [[now.isoformat(timespec="seconds"), by_id[k.split(":")[0]]["name"], k, prev[k]["type"],
                  prev[k]["area"], prev[k]["rent"], prev[k]["first_seen"],
                  int(gone_minutes(prev[k], now)), prev[k]["baseline"]] for k in gone_match]
    notes = []
    if first_run:
        lines = [fmt_room(by_id[k.split(":")[0]], cur[k]) for k in sorted(matches_now, key=lambda k: (order[k.split(":")[0]], k))]
        notes.append(build_note("🔵【UR空室ウォッチ】監視開始: 現在の空室 {}件".format(len(matches_now)), lines))
    elif new_match:
        lines = []
        for k in sorted(new_match, key=lambda k: (order[k.split(":")[0]], k)):
            lines.append(fmt_room(by_id[k.split(":")[0]], cur[k]))
        notes.append(build_note("🟢【新着】{}".format(
            title_names([label(by_id[k.split(":")[0]]) for k in sorted(new_match, key=lambda k: (order[k.split(":")[0]], k))])), lines))
    if gone_match:
        lines = [fmt_gone(by_id[k.split(":")[0]], prev[k], now) for k in gone_match]
        notes.append(build_note("🔴【消滅】{}".format(
            title_names([label(by_id[k.split(":")[0]]) for k in gone_match])), lines))
    new_state = dict(state)
    new_state["rooms"] = cur
    new_state["scanned"] = sorted(scanned | ok)
    need_alert = len(failed) * 2 >= len(danchi) and len(danchi) > 0
    if need_alert and now.timestamp() - state.get("alert_ts", 0) > ALERT_INTERVAL:
        notes.append("⚠️【UR空室ウォッチ】取得エラー: {}/{}団地で失敗。最初のエラー: {}".format(
            len(failed), len(danchi), failed[0][1]))
        new_state["alert_ts"] = now.timestamp()
    if not need_alert:
        new_state.pop("alert_ts", None)
    stats = {"ok": len(ok_ids), "failed": len(failed), "rooms": len(cur),
             "match": len(matches_now), "new_match": len(new_match), "gone_match": len(gone_match),
             "failed_list": failed}
    return new_state, notes, events, stats, lifetimes


def snapshot_dir(now, key):
    return "{}/{}/{}_{}".format(SNAP_DIR, now.strftime("%Y-%m-%d"), now.strftime("%H%M"), key.replace(":", "_"))


def new_match_targets(prev_state, new_state, now):
    """今回新しく現れた55㎡以上の部屋のスナップショット対象。初回(監視開始時)は対象外。"""
    if "rooms" not in prev_state:
        return []
    prev = prev_state["rooms"]
    out = []
    for k in sorted(new_state.get("rooms", {})):
        info = new_state["rooms"][k]
        if k not in prev and is_match(info):
            out.append({"key": k, "dir": snapshot_dir(now, k), "url": info["url"], "info": info})
    return out


def add_snapshot_links(notes, targets, repo, branch="main"):
    """新着Issue(🟢)の末尾にスナップショットへのリンクを足す。コミット後に表示される。"""
    if not targets:
        return notes
    lines = ["スナップショット（保存後に表示されます）:"]
    lines += ["- {}: https://github.com/{}/tree/{}/{}".format(t["info"]["name"], repo, branch, t["dir"])
              for t in targets]
    out = []
    for n in notes:
        out.append(n + "\n\n" + "\n".join(lines) if n.startswith("🟢") else n)
    return out


def write_snapshots(targets, now):
    """APIで得た部屋情報を保存し、ブラウザでの保存待ち一覧を書く。失敗しても監視は止めない。"""
    pending = []
    for t in targets:
        try:
            os.makedirs(p(t["dir"]), exist_ok=True)
            save_json(p(t["dir"] + "/info.json"),
                      {"captured_at": now.isoformat(timespec="seconds"), "key": t["key"],
                       "url": t["url"], "room": t["info"]})
            pending.append({"key": t["key"], "dir": t["dir"], "url": t["url"]})
        except Exception as e:  # noqa
            print("snapshot info failed:", t["key"], e)
    if pending:
        save_json(p(PENDING), pending)
    return pending


def send_issue(repo, token, note):
    """note の1行目をIssueタイトル、残りを本文にしてIssueを作成する。失敗時は例外。"""
    title, _, body = note.partition("\n\n")
    # リポジトリ所有者に割り当てる → GitHubモバイルの「已分配」プッシュが届く
    payload = json.dumps({"title": title[:250], "body": body[:MAX_BODY] or title,
                          "assignees": [repo.split("/")[0]]}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/repos/{}/issues".format(repo), data=payload,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "ur-watch/1.0",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        if r.status != 201:
            raise RuntimeError("github error: HTTP {}".format(r.status))


def append_csv(path, header, rows):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def github_target():
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    return (repo, token) if repo and token else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="GitHub Issueにテストメッセージを作成する")
    ap.add_argument("--dry-run", action="store_true", help="取得して表示するだけ(送信・保存なし)")
    a = ap.parse_args()
    if a.test:
        tgt = github_target()
        if not tgt:
            sys.exit("環境変数 GITHUB_REPOSITORY と GITHUB_TOKEN を設定してください")
        send_issue(*tgt, "【UR空室ウォッチ】テスト送信です")
        print("sent")
        return
    lock = open(p(".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("別のプロセスが実行中のため終了")
        return
    danchi = load_json(p("danchi.json"), [])
    state = load_json(p("state.json"), {})
    now = now_jst()
    post_form.delay = 1.0
    ns, notes, events, st, lifetimes = run_once(danchi, post_form, state, now)
    print(now.isoformat(timespec="seconds"), st)
    if a.dry_run:
        for m in notes:
            print("---\n" + m)
        for t in new_match_targets(state, ns, now):
            print("snapshot:", t["dir"], t["url"])
        return
    tgt = github_target()
    if notes and not tgt:
        sys.exit("GITHUB_REPOSITORY / GITHUB_TOKEN が未設定のため通知できません(stateは更新しません)")
    targets = new_match_targets(state, ns, now)
    if tgt:
        notes = add_snapshot_links(notes, targets, tgt[0], os.environ.get("GITHUB_REF_NAME", "main"))
    for m in notes:
        send_issue(*tgt, m)  # 失敗したら例外で終了 → stateを更新しないので次回再送される
    save_json(p("state.json"), ns)
    write_snapshots(targets, now)
    append_csv(p("log.csv"), ["time", "ok", "failed", "rooms", "match", "new_match"],
               [[now.isoformat(timespec="seconds"), st["ok"], st["failed"], st["rooms"], st["match"], st["new_match"]]])
    if lifetimes:
        append_csv(p("lifetimes.csv"),
                   ["gone_detected", "danchi", "key", "type", "area", "rent", "first_seen", "minutes_public", "baseline"],
                   lifetimes)
    if events:
        append_csv(p("events.csv"), ["time", "event", "key", "danchi", "type", "rent", "match"],
                   [[e[0].isoformat(timespec="seconds")] + list(e[1:]) for e in events])


if __name__ == "__main__":
    main()
