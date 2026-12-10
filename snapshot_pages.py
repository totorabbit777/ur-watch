#!/usr/bin/env python3
# pending_snapshots.json の各詳細ページをブラウザで開き、HTML・テキスト・全体スクリーンショットを保存する。
# 個別の失敗は記録して続行し、常に終了コード0で終わる(監視本体を止めない)。
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
PENDING = os.path.join(BASE, "pending_snapshots.json")


def snapshot_one(page, item):
    d = os.path.join(BASE, item["dir"])
    os.makedirs(d, exist_ok=True)
    page.goto(item["url"], wait_until="networkidle", timeout=45000)
    html = page.content()
    text = page.inner_text("body")
    with open(os.path.join(d, "page.html"), "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(d, "page.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    page.screenshot(path=os.path.join(d, "page.png"), full_page=True)


def main():
    try:
        with open(PENDING, encoding="utf-8") as f:
            items = json.load(f)
    except FileNotFoundError:
        print("no pending snapshots")
        return
    failed = []
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="ja-JP")
            for it in items:
                try:
                    snapshot_one(page, it)
                    print("saved", it["dir"])
                except Exception as e:  # noqa
                    failed.append(it["key"])
                    print("snapshot failed:", it["key"], str(e)[:200])
            browser.close()
    except Exception as e:  # noqa
        print("browser failed:", str(e)[:200])
        failed = [it["key"] for it in items]
    finally:
        try:
            os.remove(PENDING)
        except OSError:
            pass
    if failed:
        print("failed:", failed, file=sys.stderr)


if __name__ == "__main__":
    main()
