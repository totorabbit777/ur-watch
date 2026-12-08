#!/usr/bin/env python3
# UR賃貸 空室ウォッチャー: 3LDK以上の新着空室をGitHub Issueで通知する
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
TARGET_RE = re.compile(r"^(3LDK|[4-9])")  # 3LDK以上: 3LDK, 4K, 4DK, 4LDK...(3DKは対象外)
ALERT_INTERVAL = 6 * 3600
MAX_BODY = 60000  # Issue本文の上限は65536文字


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


def is_match(info):
    return bool(TARGET_RE.match(info["type"]))


def fmt_room(d, r):
    mins = "{}分".format(d["min"]) if d["min"] == d["max"] else "{}〜{}分".format(d["min"], d["max"])
    return ("**{n}**（{w}・川崎駅まで{m}）\n{rn} {t} {ar} {fl} 家賃{rent}（共益費{fee}）[詳細]({u})"
            .format(n=d["name"], w=d["ward"], m=mins, rn=r["name"], t=r["type"],
                    ar=r["area"], fl=r["floor"], rent=r["rent"], fee=r["fee"], u=r["url"]))


def build_note(title, lines):
    return title + "".join("\n\n" + ln for ln in lines)


def run_once(danchi, post, state, now):
    """戻り値: (新しいstate, 通知メッセージのリスト, events, stats)"""
    prev = state.get("rooms", {})
    first_run = "rooms" not in state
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
            cur[key] = r
        time.sleep(post.delay if hasattr(post, "delay") else 0)
    by_id = {d["id"]: d for d in danchi}
    ok = set(ok_ids)
    appeared = [k for k in cur if k not in prev and k.split(":")[0] in ok]
    gone = [k for k in prev if k not in cur]
    for k in appeared:
        events.append((now, "appear", k, by_id[k.split(":")[0]]["name"], cur[k]["type"], cur[k]["rent"], is_match(cur[k])))
    for k in gone:
        v = prev[k]
        did = k.split(":")[0]
        events.append((now, "disappear", k, by_id.get(did, {}).get("name", did), v["type"], v["rent"], is_match(v)))
    matches_now = [k for k in cur if is_match(cur[k])]
    new_match = [k for k in appeared if is_match(cur[k])]
    notes = []
    if first_run:
        lines = [fmt_room(by_id[k.split(":")[0]], cur[k]) for k in sorted(matches_now)]
        title = "【UR空室ウォッチ】監視開始: 現在の3LDK以上の空室 {}件".format(len(lines))
        notes.append(build_note(title, lines))
    elif new_match:
        lines = [fmt_room(by_id[k.split(":")[0]], cur[k]) for k in sorted(new_match)]
        notes.append(build_note("【UR新着空室】3LDK以上 {}件".format(len(lines)), lines))
    new_state = dict(state)
    new_state["rooms"] = cur
    need_alert = len(failed) * 2 >= len(danchi) and len(danchi) > 0
    if need_alert and now.timestamp() - state.get("alert_ts", 0) > ALERT_INTERVAL:
        notes.append("【UR空室ウォッチ】取得エラー: {}/{}団地で失敗。最初のエラー: {}".format(
            len(failed), len(danchi), failed[0][1]))
        new_state["alert_ts"] = now.timestamp()
    if not need_alert:
        new_state.pop("alert_ts", None)
    stats = {"ok": len(ok_ids), "failed": len(failed), "rooms": len(cur),
             "match": len(matches_now), "new_match": len(new_match), "failed_list": failed}
    return new_state, notes, events, stats


def send_issue(repo, token, note):
    """note の1行目をIssueタイトル、残りを本文にしてIssueを作成する。失敗時は例外。"""
    title, _, body = note.partition("\n\n")
    payload = json.dumps({"title": title[:250], "body": body[:MAX_BODY] or title}).encode("utf-8")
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
    ns, notes, events, st = run_once(danchi, post_form, state, now)
    print(now.isoformat(timespec="seconds"), st)
    if a.dry_run:
        for m in notes:
            print("---\n" + m)
        return
    tgt = github_target()
    if notes and not tgt:
        sys.exit("GITHUB_REPOSITORY / GITHUB_TOKEN が未設定のため通知できません(stateは更新しません)")
    for m in notes:
        send_issue(*tgt, m)  # 失敗したら例外で終了 → stateを更新しないので次回再送される
    save_json(p("state.json"), ns)
    append_csv(p("log.csv"), ["time", "ok", "failed", "rooms", "match", "new_match"],
               [[now.isoformat(timespec="seconds"), st["ok"], st["failed"], st["rooms"], st["match"], st["new_match"]]])
    if events:
        append_csv(p("events.csv"), ["time", "event", "key", "danchi", "type", "rent", "match"],
                   [[e[0].isoformat(timespec="seconds")] + list(e[1:]) for e in events])


if __name__ == "__main__":
    main()
