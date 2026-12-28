#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抽检 out/iptv-live.m3u 的 5 条线路：HTTP 200/206 且返回 #EXTM3U（纯 HLS）。"""
import os
import re
import ssl
import sys
import time
import urllib.request
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M3U = os.path.join(ROOT, "out", "iptv-live.m3u")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SSL_CTX = ssl._create_unverified_context()


def url_fix(u):
    return urllib.parse.quote(u.strip(), safe="!$&'()*+,;=:@/?%-._~#[]")


def probe(url, timeout=12):
    try:
        req = urllib.request.Request(url_fix(url), headers={
            "User-Agent": UA, "Accept": "*/*", "Range": "bytes=0-16383"})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            status = getattr(r, "status", None) or r.getcode()
            data = r.read(16384)
        text = data.decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
        up = text.upper()
        ok = (status in (200, 206) and text.startswith("#EXTM3U")
              and "#EXT-X-ENDLIST" not in up and "#EXT-X" in up)
        return ok, status
    except Exception as e:
        return False, type(e).__name__


def main():
    if not os.path.exists(M3U):
        print("missing", M3U)
        return 1
    lines = open(M3U, encoding="utf-8").read().splitlines()
    entries = []
    pending = None
    for line in lines:
        line = line.strip()
        if line.startswith("#EXTINF"):
            attrs = dict(re.findall(r'([A-Za-z0-9_-]+)="([^"]*)"', line))
            name = line.rsplit(",", 1)[-1].strip()
            pending = {"name": name, "group": attrs.get("group-title", ""),
                       "logo": attrs.get("tvg-logo", ""), "id": attrs.get("tvg-id", "")}
        elif line and not line.startswith("#") and pending is not None:
            pending["url"] = line
            entries.append(pending)
            pending = None

    print(f"[verify] total entries: {len(entries)}")
    picks = []
    stats_path = os.path.join(ROOT, "out", "stats.json")
    if os.path.exists(stats_path):
        try:
            import json
            st = json.load(open(stats_path, encoding="utf-8"))
            for s in st.get("sample_check", []):
                picks.append({"group": s.get("cat", ""), "name": s.get("channel", ""),
                              "url": s.get("url", "")})
        except Exception as e:
            print(f"[verify] stats.json unreadable: {e}")
    if not picks:
        # 取前 5 个不同分组各第 1 条（不足再从其余里补）
        seen_groups = set()
        for e in entries:
            if e["group"] not in seen_groups:
                picks.append(e)
                seen_groups.add(e["group"])
            if len(picks) >= 5:
                break
        for e in entries:
            if len(picks) >= 5:
                break
            if e not in picks:
                picks.append(e)

    failed = 0
    for e in picks:
        ok, status = probe(e["url"])
        if not ok:
            time.sleep(1)
            ok, status = probe(e["url"])
        print(f"[verify] {'OK ' if ok else 'BAD'} [{e['group']}] {e['name']} | "
              f"status={status} | {e['url']}")
        if not ok:
            failed += 1
    if failed:
        print(f"[verify] FAILED: {failed}/{len(picks)} sampled streams")
        return 1
    print(f"[verify] PASSED: {len(picks)}/{len(picks)} sampled streams return #EXTM3U")
    return 0


if __name__ == "__main__":
    sys.exit(main())
