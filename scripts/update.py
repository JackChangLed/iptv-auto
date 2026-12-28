#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
iptv-auto / scripts/update.py

每日生成中文 IPTV 直播源（纯 HLS + EPG + 台标）。

流程：
  1. 读取种子清单 seeds/user-seed.m3u（用户在家里 iStoreOS 实测过的 239 条）
     并拉取 4 个活跃公开中文源（iptv-zb-zy、siumiu HK、cs3306 IPTV-Sources、
     xJEYDAin HK）。
  2. 统一清洗/别名归类为 7 个分组：香港热门 / 台湾频道 / 澳门频道 /
     凤凰频道 / 央视频道 / 卫视频道 / 其他频道。
  3. 并发探测每条线路：HTTP 200/206 + 正文以 #EXTM3U 开头（纯 HLS），
     且不是 #EXT-X-ENDLIST 的 VOD / 循环占位。
  4. 每频道最多保留 4 条（优先不同主机）；种子实测通过的线路优先，
     其次是公开源实测通过的线路；若某频道实测通过的线路不足 2 条，
     用种子清单里原有的线路补齐（海外机房可能测不到国内 IP 源）。
  5. 校验 EPG 地址可用，补全并校验 tvg-logo，写出 out/iptv-live.m3u、
     out/stats.json、out/index.html。

只依赖 Python 3 标准库。
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import gzip
import html
import io
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED_PATH = os.path.join(ROOT, "seeds", "user-seed.m3u")
OUT_DIR = os.path.join(ROOT, "out")
OUT_M3U = os.path.join(OUT_DIR, "iptv-live.m3u")
OUT_STATS = os.path.join(OUT_DIR, "stats.json")
OUT_INDEX = os.path.join(OUT_DIR, "index.html")

TZ = dt.timezone(dt.timedelta(hours=8))

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

EPG_CANDIDATES = [
    "https://epg.112114.xyz/pp.xml.gz",
    "https://live.fanmingming.cn/e.xml",
]
EPG_URL = EPG_CANDIDATES[0]
LOGO_TEMPLATE = "https://epg.112114.xyz/logo/{name}.png"

CATEGORIES = [
    "香港热门",
    "台湾频道",
    "澳门频道",
    "凤凰频道",
    "央视频道",
    "卫视频道",
    "其他频道",
]

MAX_PER_CHANNEL = 4          # 每频道最多线路数
MIN_VERIFIED_BEFORE_FALLBACK = 2
PROBE_WORKERS = 64
PROBE_TIMEOUT = 7
RETRY_WORKERS = 48
RETRY_TIMEOUT = 9
LOGO_WORKERS = 32
LOGO_TIMEOUT = 6

REMOTE_SOURCES = [
    ("iptv-zb-zy", "https://raw.githubusercontent.com/ANOKO1122/iptv-zb-zy/master/output/ipv4/result.m3u"),
    ("siumiu-hk", "https://gist.githubusercontent.com/siumiu1968/b6f1358a2504d228636149de4ca8d5e0/raw/hk_channels_merged_v2.m3u"),
    ("cs3306", "https://raw.githubusercontent.com/cs3306/IPTV-Sources/main/data/output/iptv_collection.m3u"),
    ("xjey-hk", "https://raw.githubusercontent.com/xJEYDAin/iptv-scraper/master/output/hk_merged.m3u"),
]

SRC_PRIORITY = {
    "seed": 0,
    "siumiu-hk": 1,
    "iptv-zb-zy": 2,
    "xjey-hk": 3,
    "cs3306": 4,
}

SSL_CTX = ssl._create_unverified_context()


def url_fix(u: str) -> str:
    """把含中文/空格的 URL 路径编码成可请求的形式（保留已有转义与分隔符）。"""
    return urllib.parse.quote((u or "").strip(), safe="!$&'()*+,;=:@/?%-._~#[]")


# --------------------------------------------------------------------------
# 繁 → 简 小词表（覆盖频道名常见字）
# --------------------------------------------------------------------------
_T2S_PAIRS = [
    ("鳳", "凤"), ("視", "视"), ("訊", "讯"), ("資", "资"), ("衛", "卫"), ("臺", "台"),
    ("灣", "湾"), ("無", "无"), ("綫", "线"), ("線", "线"), ("東", "东"), ("華", "华"),
    ("緯", "纬"), ("來", "来"), ("麗", "丽"), ("戲", "戏"), ("劇", "剧"), ("綜", "综"),
    ("藝", "艺"), ("電", "电"), ("聞", "闻"), ("龍", "龙"), ("亞", "亚"), ("歐", "欧"),
    ("體", "体"), ("樂", "乐"), ("財", "财"), ("經", "经"), ("紀", "纪"), ("頻", "频"),
    ("門", "门"), ("廣", "广"), ("點", "点"), ("傳", "传"), ("說", "说"), ("書", "书"),
    ("畫", "画"), ("車", "车"), ("馬", "马"), ("鳥", "鸟"), ("魚", "鱼"), ("長", "长"),
    ("見", "见"), ("覺", "觉"), ("區", "区"), ("別", "别"), ("機", "机"), ("構", "构"),
    ("權", "权"), ("國", "国"), ("語", "语"), ("數", "数"), ("學", "学"), ("號", "号"),
    ("組", "组"), ("網", "网"), ("絡", "络"), ("導", "导"), ("遊", "游"), ("慶", "庆"),
    ("豐", "丰"), ("饗", "飨"), ("匯", "汇"), ("創", "创"), ("嵐", "岚"), ("環", "环"),
    ("娛", "娱"), ("熱", "热"), ("術", "术"), ("際", "际"), ("錄", "录"), ("場", "场"),
    ("師", "师"), ("優", "优"), ("質", "质"), ("標", "标"), ("備", "备"), ("總", "总"),
    ("閩", "闽"), ("麥", "麦"), ("話", "话"), ("級", "级"), ("碼", "码"), ("歲", "岁"),
    ("裡", "里"), ("裏", "里"), ("動", "动"), ("運", "运"), ("賽", "赛"), ("間", "间"),
    ("俠", "侠"), ("醫", "医"), ("藥", "药"), ("圖", "图"), ("鄉", "乡"), ("鎮", "镇"), ("縣", "县"),
    ("農", "农"), ("業", "业"), ("漁", "渔"), ("產", "产"), ("會", "会"), ("員", "员"),
    ("與", "与"), ("為", "为"), ("於", "于"), ("這", "这"), ("讓", "让"), ("時", "时"),
    ("開", "开"), ("關", "关"), ("對", "对"), ("應", "应"), ("該", "该"), ("進", "进"),
    ("還", "还"), ("沒", "没"), ("麼", "么"), ("嗎", "吗"), ("樣", "样"), ("種", "种"),
    ("眾", "众"), ("從", "从"), ("後", "后"), ("過", "过"), ("達", "达"), ("選", "选"),
    ("舉", "举"), ("報", "报"), ("讀", "读"), ("寫", "写"), ("買", "买"), ("賣", "卖"),
    ("價", "价"), ("錢", "钱"), ("銀", "银"), ("鐵", "铁"), ("鋼", "钢"), ("輛", "辆"),
    ("問", "问"), ("陽", "阳"), ("陰", "阴"), ("隊", "队"), ("難", "难"), ("離", "离"),
    ("雲", "云"), ("霧", "雾"), ("靈", "灵"), ("風", "风"), ("飛", "飞"), ("飯", "饭"),
    ("髮", "发"), ("鬥", "斗"), ("龜", "龟"), ("臺", "台"), ("灣", "湾"), ("兒", "儿"),
    ("劇", "剧"), ("場", "场"), ("館", "馆"), ("廳", "厅"), ("樓", "楼"), ("廠", "厂"),
    ("舖", "铺"), ("藥", "药"), ("處", "处"), ("務", "务"), ("訊", "讯"), ("號", "号"),
    ("稱", "称"), ("檔", "档"), ("線", "线"), ("續", "续"), ("寬", "宽"), ("頻", "频"),
]
T2S_TABLE = str.maketrans({k: v for k, v in _T2S_PAIRS})


def t2s(s: str) -> str:
    return s.translate(T2S_TABLE)


def compact(s: str) -> str:
    return re.sub(r"[\s\-_·.]+", "", s).lower()


def strip_brackets(s: str) -> str:
    s = re.sub(r"\[[^\]]*\]|【[^】]*】|（[^）]*）|\([^)]*\)", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_display(name: str) -> str:
    """用于展示的频道名：去括号备注、去清晰度/备用/线路等修饰词。"""
    s = strip_brackets(t2s(name))
    # 英文画质/版本词（中文后面紧贴的也去掉，如 “翡翠台backup”）
    s = re.sub(
        r"(?i)(backup\d*|fhd|uhd|hevc|h\.?265|h\.?264|1080p?|720p?|576p?|480p?|4k|8k)",
        " ",
        s,
    )
    s = re.sub(r"(?i)\b(hd|sd)\b", " ", s)
    # 中文修饰词
    s = re.sub(
        r"(備用|备用|主線|主线|線路|线路|直播|高清|超清|標清|标清|藍光|蓝光|超高清)\s*\d*",
        " ",
        s,
    )
    s = re.sub(r"台台$", "台", s.strip())
    s = re.sub(r"\s+", " ", s).strip(" -_.·|")
    return s


# --------------------------------------------------------------------------
# 频道别名 → 规范 ID
# --------------------------------------------------------------------------
_ALIAS_RAW = {
    # ---- 香港热门 ----
    "翡翠台": "翡翠台81", "tvb翡翠台": "翡翠台81", "翡翠台4k": "翡翠台81",
    "翡翠台81": "翡翠台81", "电视翡翠台": "翡翠台81",
    "华丽翡翠台": "华丽翡翠台",
    "明珠台": "明珠台84", "tvb明珠台": "明珠台84", "明珠台84": "明珠台84",
    "无线新闻": "无线新闻台83", "无线新闻台": "无线新闻台83", "tvb无线新闻": "无线新闻台83",
    "tvb无线新闻台": "无线新闻台83", "无线新闻台83": "无线新闻台83",
    "tvbplus": "tvbplus82", "tvbplus82": "tvbplus82", "j2": "tvbplus82", "tvbj2": "tvbplus82",
    "tvb星河": "tvb星河", "tvb星河台": "tvb星河", "tvb无线星河": "tvb星河",
    "viutv": "viutv99", "viutv1": "viutv99", "viutv99": "viutv99",
    "viutv6": "viutv6", "viu6": "viutv6", "viutvsix": "viutv6",
    "hoytv": "hoytv77", "hoytv77": "hoytv77", "hoy77": "hoytv77",
    "hoytv78": "hoytv78", "hoy78": "hoytv78",
    "hoytv76": "hoytv76", "hoy76": "hoytv76",
    "hoytv资讯台": "hoy资讯台", "hoy资讯台": "hoy资讯台",
    "hoyinfotainment": "hoy资讯台", "hoytvinfotainment": "hoy资讯台",
    "rthk31": "港台电视31", "rthktv31": "港台电视31", "港台电视31": "港台电视31",
    "rthk32": "港台电视32", "rthktv32": "港台电视32", "港台电视32": "港台电视32",
    "rthk33": "港台电视33", "rthktv33": "港台电视33", "港台电视33": "港台电视33",
    "rthk34": "港台电视34", "rthktv34": "港台电视34", "港台电视34": "港台电视34",
    "rthk35": "港台电视35", "rthktv35": "港台电视35", "港台电视35": "港台电视35",
    "tvb娱乐新闻": "tvb娱乐新闻台", "tvb娱乐新闻台": "tvb娱乐新闻台",
    "now新闻台": "now新闻台", "now新闻": "now新闻台", "now新闻台332": "now新闻台",
    "nowtvnews": "now新闻台",
    "nowtvrock": "nowtvrock", "rightnowtv": "rightnowtv", "nowtv": "nowtv",
    "tvb经典台": "tvb经典台", "tvb生活台": "tvb生活台",
    "tvb亚洲武侠": "tvb亚洲武侠", "亚洲武侠": "tvb亚洲武侠",
    "翡翠台北美版": "翡翠台北美版", "tvbpearl": "明珠台84",
    "千禧经典": "千禧经典台", "千禧经典台": "千禧经典台",
    "tvb无线财经": "tvb无线财经", "tvb1": "tvb1",
    "tvbs精采台": "tvbs精彩台", "tvbs精彩台": "tvbs精彩台",
    "大立电视": "大立电视台", "大立电视台": "大立电视台",
    "有线电视新闻台": "有线电视新闻台", "right now tv": "rightnowtv",
    # ---- 台湾 ----
    "tvbs新闻": "tvbs新闻台", "tvbs新闻台": "tvbs新闻台", "tvbsnews": "tvbs新闻台",
    "tvbs": "tvbs新闻台",
    "tvbs亚洲": "tvbs亚洲台", "tvbs亚洲台": "tvbs亚洲台", "tvbsasia": "tvbs亚洲台",
    "tvbs欢乐台": "tvbs欢乐台", "tvbs精彩台": "tvbs精彩台",
    "台视新闻": "台视新闻台", "台视新闻台": "台视新闻台", "台视": "台视",
    "民视新闻": "民视新闻台", "民视新闻台": "民视新闻台", "民视": "民视",
    "民视第一台": "民视第一台", "民视综艺台": "民视综艺台", "民视影剧台": "民视影剧台",
    "民视台湾台": "民视台湾台", "民视旅游台": "民视旅游台",
    "中视": "中视", "中视新闻台": "中视新闻台", "中视新闻": "中视新闻台",
    "中视菁采": "中视菁采台", "中视菁采台": "中视菁采台",
    "中视经典": "中视经典台", "中视经典台": "中视经典台",
    "华视": "华视", "华视新闻": "华视新闻", "华视新闻资讯": "华视新闻",
    "华视教育文化": "华视教育文化",
    "三立戏剧": "三立戏剧台", "三立戏剧台": "三立戏剧台",
    "三立台湾台": "三立台湾台", "三立都会台": "三立都会台",
    "三立新闻": "三立新闻台", "三立新闻台": "三立新闻台",
    "东森超视": "东森超视", "东森美洲台": "东森美洲台", "东森美洲": "东森美洲台",
    "东森新闻": "东森新闻台", "东森综合": "东森综合台", "东森电影": "东森电影台",
    "东森财经新闻": "东森财经新闻台", "东森幼幼": "东森幼幼台", "东森戏剧": "东森戏剧台",
    "纬来精彩台": "纬来精彩台", "纬来精彩": "纬来精彩台", "纬来精采": "纬来精彩台",
    "纬来戏剧台": "纬来戏剧台", "纬来体育台": "纬来体育台", "纬来育乐台": "纬来育乐台",
    "纬来电影台": "纬来电影台", "纬来日本台": "纬来日本台", "纬来综合台": "纬来综合台",
    "公视": "公视", "公视台语台": "公视台语台", "公视戏剧": "公视戏剧",
    "人间卫视": "人间卫视",
    "goodtv好消息": "goodtv好消息", "goodtv": "goodtv好消息", "好消息": "goodtv好消息",
    "大爱1台": "大爱1台", "大爱2台": "大爱2台", "大爱电视台": "大爱1台",
    "八大戏剧台": "八大戏剧台", "八大综合台": "八大综合台", "八大第一台": "八大第一台",
    "八大娱乐台": "八大娱乐台", "八大优频道": "八大优频道",
    "龙华电影": "龙华电影", "龙华经典": "龙华经典", "龙华卡通": "龙华卡通",
    "龙华戏剧": "龙华戏剧", "龙华偶像": "龙华偶像",
    "原住民族电视台": "原住民族电视台", "beautifullifetv": "beautifullifetv",
    "cgntv中文台": "cgntv中文台", "ntdtv亚太台": "ntdtv亚太台",
    "无上师电视台": "无上师电视台", "wxtv": "wxtv",
    # ---- 澳门 ----
    "澳视澳门": "澳视澳门", "澳门澳视": "澳视澳门", "澳广视": "澳视澳门",
    "澳广视oumun": "澳视澳门", "tdmoumun": "澳视澳门",
    "澳视卫星": "澳视卫星", "澳门卫星": "澳视卫星",
    "澳广视macausatellite": "澳视卫星", "tdmmacausatellite": "澳视卫星",
    "macausatellite": "澳视卫星", "澳门卫视": "澳门卫视",
    "澳视体育": "澳视体育", "澳门体育": "澳视体育", "澳广视sports": "澳视体育",
    "tdmsports": "澳视体育",
    "澳视综艺": "澳视综艺", "澳门综艺": "澳视综艺", "澳广视entertainment": "澳视综艺",
    "tdmentertainment": "澳视综艺",
    "澳视资讯": "澳视资讯", "澳视葡文": "澳视葡文",
    "澳亚卫视": "澳亚卫视", "澳门澳亚卫视": "澳亚卫视",
    "莲花卫视": "莲花卫视", "lotustv": "莲花卫视", "canalmacau": "澳门电视台",
    # ---- 凤凰 ----
    "凤凰中文": "凤凰卫视中文台", "凤凰卫视中文": "凤凰卫视中文台",
    "凤凰卫视中文台": "凤凰卫视中文台", "凤凰卫视台": "凤凰卫视中文台",
    "凤凰卫视": "凤凰卫视中文台",
    "凤凰资讯": "凤凰卫视资讯台", "凤凰资讯台": "凤凰卫视资讯台",
    "凤凰卫视资讯台": "凤凰卫视资讯台", "凤凰资讯高清": "凤凰卫视资讯台",
    "凤凰香港": "凤凰卫视香港台", "凤凰香港台": "凤凰卫视香港台",
    "凤凰卫视香港": "凤凰卫视香港台", "凤凰卫视香港台": "凤凰卫视香港台",
    "凤凰香港高清": "凤凰卫视香港台",
    "凤凰电影": "凤凰电影", "凤凰电影台": "凤凰电影",
    # ---- 其他 ----
    "香港卫视": "香港卫视", "星空卫视": "星空卫视", "环球电视": "环球电视",
    "耀才财经": "耀才财经", "美亚电影": "美亚电影", "美亚电影台": "美亚电影",
    "美亚c+": "美亚c+",
    "cetv1": "cetv-1中国教育台", "cetv-1": "cetv-1中国教育台",
    "cetv-1中国教育台": "cetv-1中国教育台", "中国教育一台": "cetv-1中国教育台",
    "cetv2": "cetv-2中国教育台", "中国教育二台": "cetv-2中国教育台",
    # 央视付费频道短名（Guovin / zbzy 写法）
    "文化精品": "cctv文化精品", "卫生健康": "cctv卫生健康", "风云音乐": "cctv风云音乐",
    "第一剧场": "cctv第一剧场", "国防军事": "cctv国防军事", "女性时尚": "cctv女性时尚",
    "世界地理": "cctv世界地理", "怀旧剧场": "cctv怀旧剧场", "风云剧场": "cctv风云剧场",
}
ALIASES = {compact(k): compact(v) for k, v in _ALIAS_RAW.items()}


def canonical_id(raw_name: str) -> str:
    """把各种写法的频道名归一为规范 ID。"""
    name = t2s(raw_name or "")
    raw_key = compact(strip_brackets(name))
    clean_key = compact(clean_display(name))

    # CCTV / CGTN
    if "cctv" in raw_key or "cctv" in clean_key:
        s = clean_key if "cctv" in clean_key else raw_key
        nm_s = name.translate(T2S_TABLE)
        if re.search(r"cctv[-\s]*5\s*\+|cctv5plus", nm_s, re.I) or "5+" in s:
            return "CCTV5+"
        if re.search(r"cctv[-\s]*4k", nm_s, re.I):
            return "CCTV4K"
        m = re.search(r"cctv[-\s]*(\d+)", nm_s, re.I)
        if m:
            num = int(m.group(1))
            if 1 <= num <= 17:
                return f"CCTV{num}"
        low = clean_display(name).lower()
        eng_map = {
            "culture of quality": "文化精品", "health": "卫生健康",
            "storm music": "风云音乐", "first theater": "第一剧场",
            "weapon": "国防军事", "women": "女性时尚",
            "world geography": "世界地理", "nostalgia theater": "怀旧剧场",
            "storm theater": "风云剧场",
        }
        for k, cn in eng_map.items():
            if k in low:
                return f"CCTV{cn}"
        for cn in ("文化精品", "卫生健康", "风云音乐", "第一剧场", "国防军事",
                   "女性时尚", "世界地理", "怀旧剧场", "风云剧场", "风云足球",
                   "央视付费"):
            if cn in name:
                return f"CCTV{cn}"
        return "CCTV其他"
    if "cgtn" in raw_key or "cgtn" in clean_key:
        low = clean_display(name).lower()
        if "纪录" in name or "记录" in name or "document" in low or "record" in low:
            return "CGTN纪录"
        if "法" in name or "french" in low:
            return "CGTN法语"
        if "西" in name or "spanish" in low:
            return "CGTN西班牙语"
        if "阿" in name or "arabic" in low:
            return "CGTN阿拉伯语"
        if "俄" in name or "russian" in low:
            return "CGTN俄语"
        if "global" in low or "biz" in low:
            return "CGTNGlobalBiz"
        return "CGTN"

    for k in (raw_key, clean_key):
        if k in ALIASES:
            return ALIASES[k]
    return clean_key or raw_key


# --------------------------------------------------------------------------
# 分类
# --------------------------------------------------------------------------
TAIWAN_RE = re.compile(
    r"台视|中视|华视|民视|公视|三立|东森|中天|纬来|tvbs|大爱|大立|年代|非凡|"
    r"寰宇|八大|龙华|靖天|原住民族|人间卫视|goodtv|好消息|beautifullife|"
    r"cgntv|ntdtv|无上师|wxtv|台湾|客家|台语|华特|龙祥|龙绍|东森|"
    r"中视|台视|民视|三立|tvbs|cts|ttv|ftv|pts|ebc|cti|setnews|daai",
    re.I,
)
HK_HOT_RE = re.compile(
    r"翡翠台|明珠台|无线新闻|tvb\s*plus|tvb星河|viutv|hoy\s*(tv)?\s*(76|77|78|资讯台)|"
    r"港台电视3[1-5]|rthk\s*(tv)?\s*3[1-5]|tvb娱乐新闻|now\s*新闻台",
    re.I,
)
HK_OTHER_RE = re.compile(
    r"tvb|香港|有线电视|now ?tv|耀才|美亚|星空卫视|环球电视|千禧经典|j2|"
    r"港台|rthk|viutv|hoy|亚洲武侠|翡翠台北美版",
    re.I,
)
MO_RE = re.compile(
    r"澳门|澳视|澳亚|澳广视|tdm|macau|oumun|lotus|莲花|canalmacau", re.I
)
PHOENIX_RE = re.compile(r"凤凰|phoenix|ifeng", re.I)
CCTV_RE = re.compile(r"cctv|cgtn|央视|中央电视台", re.I)


def category_of(name: str, group: str = "") -> str:
    n = t2s(name or "")
    g = t2s(group or "")
    gkey = g.lower()

    if PHOENIX_RE.search(n) or "凤凰" in g:
        return "凤凰频道"
    if MO_RE.search(n) or "澳门" in g:
        return "澳门频道"
    if re.search(r"cetv", n, re.I):
        return "其他频道"
    if CCTV_RE.search(n) or "央视" in g:
        return "央视频道"
    if TAIWAN_RE.search(n) or "台湾" in g or "🇹🇼" in group:
        return "台湾频道"
    low = n.lower()
    if "right now tv" in low or "now tv" in low:
        return "其他频道"
    if HK_HOT_RE.search(n):
        return "香港热门"
    if "卫视" in n and not re.search(r"星空|香港卫视", n):
        return "卫视频道"
    if HK_OTHER_RE.search(n) or any(k in gkey for k in ("tvb", "viutv", "rthk", "hoy", "now tv", "有线")) or "香港" in g:
        return "其他频道"
    return "其他频道"


# --------------------------------------------------------------------------
# M3U 解析
# --------------------------------------------------------------------------
def parse_m3u(text: str, src: str):
    entries = []
    pending = None
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = dict(re.findall(r'([A-Za-z0-9_-]+)="([^"]*)"', line))
            # 频道显示名：最后一个未被引号包住的逗号之后
            disp = line.rsplit(",", 1)[-1].strip() if "," in line else ""
            pending = {
                "name": disp or attrs.get("tvg-name", ""),
                "tvg_id": attrs.get("tvg-id", ""),
                "tvg_name": attrs.get("tvg-name", ""),
                "logo": attrs.get("tvg-logo", "").strip(),
                "group": attrs.get("group-title", "").strip(),
                "src": src,
            }
        elif line.startswith("#"):
            continue
        elif pending is not None:
            pending["url"] = line
            entries.append(pending)
            pending = None
    return entries


def fetch_text(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url_fix(url), headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
        data = r.read()
        if url.lower().endswith(".gz") or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return data.decode("utf-8", "ignore")


# --------------------------------------------------------------------------
# EPG 检查
# --------------------------------------------------------------------------
def check_epg():
    result = {"url": EPG_URL, "ok": False, "status": None, "channels": 0,
              "has_cctv": False, "has_jade": False, "programmes": 0, "error": None}
    for url in EPG_CANDIDATES:
        try:
            req = urllib.request.Request(url_fix(url), headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as r:
                status = r.status
                data = r.read()
            if url.endswith(".gz") or data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            text = data.decode("utf-8", "ignore")
            ids = set(re.findall(r'<channel id="([^"]+)"', text))
            progs = len(re.findall(r"<programme ", text))
            has_cctv = any(i.upper().startswith("CCTV") for i in ids)
            has_jade = any("翡翠" in i for i in ids)
            result.update(url=url, ok=True, status=status, channels=len(ids),
                          has_cctv=has_cctv, has_jade=has_jade, programmes=progs)
            if has_cctv and has_jade:
                return result, ids, text
        except Exception as e:  # try next candidate
            result["error"] = f"{type(e).__name__}: {e}"
            continue
    return result, set(), ""


# --------------------------------------------------------------------------
# 探测：HTTP 200/206 + #EXTM3U + 非 ENDLIST
# --------------------------------------------------------------------------
def probe_stream(url: str, timeout: float):
    t0 = time.time()
    out = {"ok": False, "status": None, "ctype": "", "hls": False,
           "endlist": False, "err": None, "ms": None, "final": None}
    try:
        req = urllib.request.Request(
            url_fix(url),
            headers={
                "User-Agent": UA,
                "Accept": "*/*",
                "Range": "bytes=0-16383",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            out["status"] = getattr(r, "status", None) or r.getcode()
            out["ctype"] = (r.headers.get("Content-Type") or "").strip()
            out["final"] = r.geturl()
            data = r.read(16384)
        text = data.decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
        up = text.upper()
        out["hls"] = text.startswith("#EXTM3U")
        out["endlist"] = "#EXT-X-ENDLIST" in up
        ok = (out["status"] in (200, 206) and out["hls"] and not out["endlist"]
              and ("#EXT-X" in up or "#EXTINF" in up))
        out["ok"] = ok
    except urllib.error.HTTPError as e:
        out["status"] = e.code
        out["err"] = f"HTTPError {e.code}"
    except Exception as e:
        out["err"] = type(e).__name__
    out["ms"] = int((time.time() - t0) * 1000)
    return out


def run_probes(urls, workers: int, timeout: float):
    res = {}
    if not urls:
        return res

    def one(u):
        return u, probe_stream(u, timeout)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for u, r in ex.map(one, urls):
            res[u] = r
    return res


def url_ok_precheck(url: str) -> bool:
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return False
    try:
        p = urlparse(u)
        host = p.hostname or ""
    except Exception:
        return False
    if not host or host.startswith("[") or host.endswith("]"):
        return False
    if ":" in host:
        return False
    if host in ("127.0.0.1", "localhost", "0.0.0.0"):
        return False
    if "update_time" in u.lower() or "127.0.0.1" in u:
        return False
    path = (p.path or "").lower()
    if path.endswith((".flv", ".ts", ".mp4", ".mpd", ".mkv", ".webm", ".mp3",
                      ".aac", ".jpg", ".jpeg", ".png", ".gif", ".m4s")):
        return False
    if "_audio" in u.lower():
        return False
    return True


PLACEHOLDER_NAME_RE = re.compile(
    r"测试|測試|广告|廣告|占位|福利|demo|example|update_time|更新时间|公告|^\d{4}-\d{2}-\d{2}", re.I
)


def accept_entry(e, src: str) -> bool:
    name = e.get("name", "").strip()
    url = e.get("url", "").strip()
    if not name or not url_ok_precheck(url):
        return False
    if PLACEHOLDER_NAME_RE.search(name):
        return False
    if "[Geo-blocked]" in name or "[Not 24/7]" in name or "[Not24/7]" in name:
        return False
    g = e.get("group", "")
    if src == "iptv-zb-zy" and not any(k in g for k in ("央视", "凤凰", "香港", "澳门", "台湾", "其他")):
        return False
    if src == "cs3306" and not any(k in g for k in ("中国大陆 · 央视", "中国大陆 · 卫视", "香港 · 综合", "台湾 · 综合", "台湾 · 新闻")):
        return False
    if src == "xjey-hk":
        if g == "📺 TVB":
            # 过滤 TVB 子串污染（PlutoTVB、TVBrasil 等外国台）
            if not re.search(r"[\u4e00-\u9fff]", name) and not re.match(
                r"^(TVBS|TVBPlus|TVBPearl|TVB1|TVB ?J2|J2|TVB ?Classic|TVBS-Asia|TVB亚洲)",
                name,
                re.I,
            ):
                return False
        elif g == "📡 卫视频道":
            if not re.search(r"凤凰|华视|星空", name):
                return False
        elif g == "🇨🇳 中国源":
            if not re.search(r"无线|翡翠|TVB", name):
                return False
    return True


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main() -> int:
    t_start = time.time()
    now = dt.datetime.now(TZ)
    os.makedirs(OUT_DIR, exist_ok=True)

    # ---- 1. 读取种子 ----
    seed_text = open(SEED_PATH, encoding="utf-8", errors="ignore").read()
    seed_entries = parse_m3u(seed_text, "seed")
    seed_urls = {e["url"] for e in seed_entries if e.get("url")}

    # ---- 2. 拉取公开源 ----
    raw_entries = []
    source_report = {"seed": {"ok": True, "entries": len(seed_entries)}}
    for idx, e in enumerate(seed_entries):
        e["seed"] = True
        e["seed_index"] = idx
        raw_entries.append(e)

    for name, url in REMOTE_SOURCES:
        last_err = None
        for attempt in range(1, 4):
            try:
                text = fetch_text(url, timeout=30)
                entries = parse_m3u(text, name)
                kept = [e for e in entries if accept_entry(e, name)]
                for e in kept:
                    e["seed"] = False
                    raw_entries.append(e)
                source_report[name] = {"ok": True, "url": url, "entries": len(entries),
                                       "kept": len(kept), "attempts": attempt}
                break
            except Exception as e:
                last_err = e
                if attempt < 3:
                    time.sleep(2 * attempt)
        else:
            source_report[name] = {"ok": False, "url": url,
                                   "error": f"{type(last_err).__name__}: {last_err}"}
            print(f"[warn] source {name} failed after 3 attempts: {type(last_err).__name__}: {last_err}")

    # 种子条目不需要 group 过滤
    for e in raw_entries:
        if e.get("seed") and not accept_entry(e, "seed"):
            # 种子里的占位/非 HLS 后缀也过滤
            pass

    # ---- 3. 归并候选（按 URL 去重） ----
    candidates = {}
    rejected_pre = Counter()
    for e in raw_entries:
        if e.get("seed"):
            if not e.get("url") or not e.get("name"):
                rejected_pre["seed_empty"] += 1
                continue
            if not url_ok_precheck(e["url"]):
                rejected_pre["seed_bad_url"] += 1
                continue
        else:
            if not accept_entry(e, e.get("src", "")):
                rejected_pre["source_filtered"] += 1
                continue
        url = e["url"].strip()
        cname = e.get("tvg_name") or e.get("name")
        cid = canonical_id(cname)
        cur = candidates.get(url)
        if cur is None:
            candidates[url] = {
                "url": url,
                "name": cname,
                "display_raw": e["name"],
                "cid": cid,
                "logo": e.get("logo", ""),
                "group": e.get("group", ""),
                "src": e.get("src", ""),
                "sources": [e.get("src", "")],
                "seed": bool(e.get("seed")),
                "seed_index": e.get("seed_index", 10 ** 6),
            }
        else:
            if e.get("src") and e["src"] not in cur["sources"]:
                cur["sources"].append(e["src"])
            if e.get("seed") and not cur["seed"]:
                cur["seed"] = True
                cur["seed_index"] = e.get("seed_index", 10 ** 6)
                cur["name"] = cname
                cur["display_raw"] = e["name"]
                cur["cid"] = cid
                if e.get("logo"):
                    cur["logo"] = e["logo"]
            if not cur.get("logo") and e.get("logo"):
                cur["logo"] = e.get("logo")

    all_urls = list(candidates.keys())
    print(f"[info] candidates: {len(all_urls)} unique urls "
          f"(seed {sum(1 for c in candidates.values() if c['seed'])}) "
          f"pre-filtered {dict(rejected_pre)}")

    # ---- 4. 探测（第 1 轮 + 失败重试 1 轮） ----
    probe_res = run_probes(all_urls, PROBE_WORKERS, PROBE_TIMEOUT)
    fail_urls = [u for u in all_urls if not probe_res[u]["ok"]]
    print(f"[info] probe pass1: {len(all_urls) - len(fail_urls)}/{len(all_urls)} ok; "
          f"retrying {len(fail_urls)} ...")
    retry_res = run_probes(fail_urls, RETRY_WORKERS, RETRY_TIMEOUT)
    for u, r in retry_res.items():
        if r["ok"]:
            probe_res[u] = r
        else:
            # 保留第一次的错误信息，如果第二次是超时也记下来
            probe_res[u]["retry_err"] = r.get("err") or r.get("status")
    alive_urls = {u for u, r in probe_res.items() if r["ok"]}
    print(f"[info] probe final alive: {len(alive_urls)}/{len(all_urls)}")

    # ---- 5. 建立规范频道表（种子优先） ----
    seed_group_cat = {
        "香港·热门": "香港热门",
        "台湾·热门": "台湾频道",
        "台湾·其他": "台湾频道",
        "澳门": "澳门频道",
        "凤凰": "凤凰频道",
        "央视 CCTV": "央视频道",
        "各省卫视": "卫视频道",
        "香港·其他": "其他频道",
        "其他中文": "其他频道",
    }
    channels = {}   # cid -> dict
    cat_order_counter = Counter()

    def register(cid, raw_name, cat, seed_display=None, seed=True):
        if cid in channels:
            ch = channels[cid]
            if seed_display and len(seed_display) < len(ch["display"]):
                # seed display 已在首次注册，通常不变
                pass
            return ch
        disp = seed_display if seed_display else clean_display(raw_name) or raw_name
        cat_order_counter[cat] += 1
        ch = {
            "id": cid,
            "cat": cat,
            "display": disp,
            "order": cat_order_counter[cat] * 10,
            "seed": bool(seed),
            "epg_id": "",
        }
        channels[cid] = ch
        return ch

    # 先按种子文件出现顺序注册（保证显示名/排序沿用原来的好经验）
    for e in seed_entries:
        sname = (e.get("tvg_name") or e["name"]).strip()
        cid = canonical_id(sname)
        cat = seed_group_cat.get(e.get("group", ""), category_of(sname, e.get("group", "")))
        register(cid, sname, cat, seed_display=sname, seed=True)

    seed_cids = set(channels.keys())

    # 个别新频道的分类/展示名以规范 ID 为准（避免英文名来源先出现时归错组或显示成英文）
    known_new_cat = {
        "now新闻台": "香港热门", "hoytv76": "香港热门", "hoy资讯台": "香港热门",
        "港台电视33": "香港热门", "港台电视34": "香港热门", "港台电视35": "香港热门",
        "viutv6": "香港热门",
    }
    known_new_display = {
        "CCTV风云剧场": "CCTV 风云剧场",
        "now新闻台": "Now 新闻台",
    }

    # 再把所有候选归类（新频道加入）
    for url, c in candidates.items():
        cid = c["cid"]
        if cid not in channels:
            cat = known_new_cat.get(cid) or category_of(c["name"], c.get("group", ""))
            ch_new = register(cid, c["name"], cat, seed=False)
            if cid in known_new_display:
                ch_new["display"] = known_new_display[cid]
        c["cat"] = channels[cid]["cat"]

    # ---- 6. 选择线路 ----
    by_cid = defaultdict(list)
    for url, c in candidates.items():
        c["alive"] = url in alive_urls
        c["probe"] = probe_res.get(url, {})
        c["host"] = (urlparse(url).hostname or "").lower()
        by_cid[c["cid"]].append(c)

    def host_key(c):
        return c["host"]

    selected = []  # list of (cid, [candidates])
    for cid, ch in channels.items():
        pool = by_cid.get(cid, [])
        if not pool:
            continue
        verified = [c for c in pool if c["alive"]]
        unverified_seed = [c for c in pool if (not c["alive"]) and c["seed"]]

        def rank(c):
            best_src = min([SRC_PRIORITY.get(s, 9) for s in c.get("sources", [])] or [9])
            return (
                0 if c["seed"] else 1,
                best_src if not c["seed"] else 0,
                c["seed_index"] if c["seed"] else 0,
                len(c["name"]),
                c["url"],
            )

        verified.sort(key=rank)
        unverified_seed.sort(key=lambda c: c["seed_index"])

        chosen = []
        used_hosts = set()
        # 先选实测通过的，尽量不同主机
        for c in verified:
            if len(chosen) >= MAX_PER_CHANNEL:
                break
            if c["host"] in used_hosts:
                continue
            chosen.append(c)
            used_hosts.add(c["host"])
        # 再用同主机补齐（若实测通过不足上限）
        for c in verified:
            if len(chosen) >= MAX_PER_CHANNEL:
                break
            if c in chosen:
                continue
            chosen.append(c)
        # 种子回填：实测通过不足 MIN_VERIFIED_BEFORE_FALLBACK 条时，用种子原线路托底
        if len([c for c in chosen if c["alive"]]) < MIN_VERIFIED_BEFORE_FALLBACK:
            for c in unverified_seed:
                if len(chosen) >= MIN_VERIFIED_BEFORE_FALLBACK:
                    break
                if c in chosen:
                    continue
                chosen.append(c)

        if chosen:
            selected.append((cid, chosen))
            ch["lines"] = len(chosen)
            ch["verified_lines"] = sum(1 for c in chosen if c["alive"])

    # ---- 7. 计算 EPG ID ----
    epg_report, epg_ids, _ = check_epg()
    print(f"[info] EPG check: {epg_report}")

    def guess_epg_id(cid, display, cat):
        cands = []
        if cid in epg_ids:
            cands.append(cid)
        n = t2s(display)
        simple = re.sub(r"\s+\d+$", "", n).strip()
        cands += [n, simple, compact(n), compact(simple)]
        if cat == "香港热门" and cid == "翡翠台81":
            cands.insert(0, "翡翠台")
        if cid == "CCTV4K":
            cands.insert(0, "CCTV4K")
        if cat == "凤凰频道":
            m = {"凤凰卫视中文台": "凤凰中文", "凤凰卫视资讯台": "凤凰资讯"}.get(cid)
            if m:
                cands.insert(0, m)
        for x in cands:
            if x in epg_ids:
                return x
        # CCTV ids in EPG are like CCTV1, CCTV5+
        if re.match(r"^CCTV\d+\+?$", cid):
            return cid
        return cands[0] if cands else cid

    for cid, ch in channels.items():
        ch["epg_id"] = guess_epg_id(cid, ch["display"], ch["cat"])

    # ---- 8. 组装输出行 ----
    final_rows = []
    cid_to_lines = {}
    for cid, chosen in selected:
        ch = channels[cid]
        ch_lines = []
        for i, c in enumerate(chosen):
            if i == 0:
                line_disp = ch["display"]
            else:
                line_disp = f"{ch['display']} 备用{i + 1}"
            ch_lines.append({
                "cid": cid,
                "display": line_disp,
                "base_display": ch["display"],
                "tvg_id": ch["epg_id"],
                "tvg_name": ch["epg_id"] if ch["epg_id"] else ch["display"],
                "cat": ch["cat"],
                "logo": c.get("logo", ""),
                "url": c["url"],
                "verified": c["alive"],
                "seed": c["seed"],
                "src": c["src"],
            })
        cid_to_lines[cid] = ch_lines
        final_rows.extend(ch_lines)

    # 同频道 logo 补齐
    logo_by_cid = {}
    for ch_line in final_rows:
        if ch_line["logo"] and ch_line["cid"] not in logo_by_cid:
            logo_by_cid[ch_line["cid"]] = ch_line["logo"]
    for ch_line in final_rows:
        if not ch_line["logo"]:
            ch_line["logo"] = logo_by_cid.get(ch_line["cid"], "")
        ch_line["epg_id"] = channels[ch_line["cid"]]["epg_id"]

    # ---- 9. 台标可用性校验 ----
    def logo_check(url):
        try:
            req = urllib.request.Request(
                url_fix(url), headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8",
                                  "Range": "bytes=0-2047"})
            with urllib.request.urlopen(req, timeout=LOGO_TIMEOUT, context=SSL_CTX) as r:
                ct = (r.headers.get("Content-Type") or "").lower()
                data = r.read(2048)
                st = getattr(r, "status", None) or r.getcode()
                if st not in (200, 206) or len(data) < 20:
                    return False
                if "html" in ct or "text/" in ct:
                    return False
                if ct.startswith("image/"):
                    return True
                return (data[:8].startswith(b"\x89PNG") or data[:2] == b"\xff\xd8"
                        or data[:6] in (b"GIF87a", b"GIF89a")
                        or data[:4] == b"RIFF" or b"<svg" in data[:200].lower())
        except Exception:
            return False

    logo_fallback_names = {}
    for cid, ch in channels.items():
        names = []
        if ch["epg_id"] and ch["epg_id"] not in ("",):
            names.append(ch["epg_id"])
        simple = re.sub(r"\s+\d+$", "", t2s(ch["display"])).strip()
        if simple not in names:
            names.append(simple)
        if compact(simple) not in names:
            names.append(compact(simple))
        logo_fallback_names[cid] = names

    unique_logos = sorted({r["logo"] for r in final_rows if r["logo"]})
    logo_res = {}
    if unique_logos:
        with cf.ThreadPoolExecutor(max_workers=LOGO_WORKERS) as ex:
            for u, ok in zip(unique_logos, ex.map(logo_check, unique_logos)):
                logo_res[u] = ok

    # 收集需要 fallback 的频道
    cid_all_logos_bad = set()
    for cid, lines in cid_to_lines.items():
        ok_logos = [l["logo"] for l in lines if l["logo"] and logo_res.get(l["logo"])]
        if not ok_logos:
            cid_all_logos_bad.add(cid)

    fallback_urls = {}
    for cid in cid_all_logos_bad:
        for nm in logo_fallback_names[cid]:
            if nm:
                fallback_urls[(cid, nm)] = LOGO_TEMPLATE.format(name=urllib.parse.quote(nm))
    fb_res = {}
    if fallback_urls:
        keys = list(fallback_urls.keys())
        urls = [fallback_urls[k] for k in keys]
        with cf.ThreadPoolExecutor(max_workers=LOGO_WORKERS) as ex:
            for k, ok in zip(keys, ex.map(logo_check, urls)):
                fb_res[k] = ok

    channels_without_logo = set()
    for cid, lines in cid_to_lines.items():
        # 先看现有 logo 是否可用
        for l in lines:
            if l["logo"]:
                if logo_res.get(l["logo"]):
                    l["logo_ok"] = True
                    continue
                l["logo"] = ""
                l["logo_ok"] = False
            if not l["logo"]:
                # 找同频道其他可用 logo 或 fallback
                good = next((x["logo"] for x in lines if x.get("logo") and logo_res.get(x["logo"])), "")
                if not good:
                    for nm in logo_fallback_names[cid]:
                        if fb_res.get((cid, nm)):
                            good = fallback_urls[(cid, nm)]
                            break
                l["logo"] = good
                l["logo_ok"] = bool(good)
                if not good:
                    channels_without_logo.add(cid)

    # ---- 10. 排序 & 输出 ----
    def row_sort_key(r):
        ch = channels[r["cid"]]
        return (CATEGORIES.index(r["cat"]), ch["order"], r["display"])

    final_rows.sort(key=row_sort_key)

    # 统计
    cat_lines = Counter(r["cat"] for r in final_rows)
    cat_chans = {c: len({r["cid"] for r in final_rows if r["cat"] == c}) for c in CATEGORIES}
    total_channels = len({r["cid"] for r in final_rows})
    verified_lines = sum(1 for r in final_rows if r["verified"])
    unverified_seed_lines = sum(1 for r in final_rows if not r["verified"])

    lines_out = []
    lines_out.append(
        f'#EXTM3U url-tvg="{EPG_URL}" x-tvg-url="{EPG_URL}"'
    )
    lines_out.append(
        "# 中文直播源 · 纯 HLS · 每日自动更新（GitHub Actions，北京时间每日 04:30）"
    )
    lines_out.append(
        f"# 生成时间：{now.strftime('%Y-%m-%d %H:%M')} (Asia/Shanghai)"
    )
    lines_out.append(
        f"# 频道 {total_channels} 个 / 线路 {len(final_rows)} 条"
        f"（本轮实测通过 {verified_lines} 条，海外机房测不到而保留的种子线路 {unverified_seed_lines} 条）"
    )
    lines_out.append(
        "# 来源：用户实测种子 seeds/user-seed.m3u + iptv-zb-zy + siumiu-hk + "
        "cs3306/IPTV-Sources + xJEYDAin-hk"
    )
    lines_out.append(f"# EPG：{EPG_URL}")

    cur_cat = None
    for r in final_rows:
        if r["cat"] != cur_cat:
            cur_cat = r["cat"]
            lines_out.append("")
            lines_out.append(f"# ===== {cur_cat} =====")
        logo_part = f' tvg-logo="{r["logo"]}"' if r.get("logo") else ""
        lines_out.append(
            f'#EXTINF:-1 tvg-id="{r["tvg_id"]}" tvg-name="{r["tvg_name"]}"'
            f'{logo_part} group-title="{r["cat"]}",{r["display"]}'
        )
        lines_out.append(r["url"])
    lines_out.append("")

    with open(OUT_M3U, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines_out))

    # ---- 11. 抽检 5 条（覆盖不同分类） ----
    sample = []
    try:
        picks = []
        # 每个分类取第一条 verified
        for cat in CATEGORIES:
            for r in final_rows:
                if r["cat"] == cat and r["verified"]:
                    picks.append(r)
                    break
        # 不足 5 条时从 verified 里补
        for r in final_rows:
            if len(picks) >= 5:
                break
            if r["verified"] and r not in picks:
                picks.append(r)
        picks = picks[:5]
        for r in picks:
            pr = probe_stream(r["url"], 10)
            sample.append({
                "channel": r["base_display"], "cat": r["cat"], "url": r["url"],
                "ok": pr["ok"], "status": pr["status"], "hls": pr["hls"],
                "ms": pr["ms"], "err": pr["err"],
            })
    except Exception as e:
        print("[warn] sample check error:", e)

    # ---- 12. stats.json ----
    channels_json = []
    for cid, lines in sorted(
        cid_to_lines.items(),
        key=lambda kv: (CATEGORIES.index(channels[kv[0]]["cat"]), channels[kv[0]]["order"], channels[kv[0]]["display"]),
    ):
        ch = channels[cid]
        channels_json.append({
            "name": ch["display"],
            "category": ch["cat"],
            "epg_id": ch["epg_id"],
            "lines": len(lines),
            "verified_lines": sum(1 for x in lines if x["verified"]),
            "logo": lines[0].get("logo", ""),
        })

    stats = {
        "updated_at": now.isoformat(timespec="seconds"),
        "duration_s": round(time.time() - t_start, 1),
        "repo": "JackChangLed/iptv-auto",
        "epg_url": epg_report.get("url"),
        "epg_check": epg_report,
        "sources": source_report,
        "pre_filtered": dict(rejected_pre),
        "candidates_total": len(all_urls),
        "candidates_seed": sum(1 for c in candidates.values() if c["seed"]),
        "probe_alive": len(alive_urls),
        "probe_dead": len(all_urls) - len(alive_urls),
        "probe_alive_seed": sum(1 for u in alive_urls if candidates[u]["seed"]),
        "probe_alive_new": sum(1 for u in alive_urls if not candidates[u]["seed"]),
        "total_lines": len(final_rows),
        "total_channels": total_channels,
        "verified_lines": verified_lines,
        "unverified_seed_lines": unverified_seed_lines,
        "seed_baseline": {"lines": len(seed_entries), "channels": len(seed_cids)},
        "categories": {
            c: {
                "lines": cat_lines.get(c, 0),
                "verified_lines": sum(1 for r in final_rows if r["cat"] == c and r["verified"]),
                "channels": cat_chans.get(c, 0),
            }
            for c in CATEGORIES
        },
        "logos": {
            "unique_checked": len(unique_logos),
            "ok": sum(1 for v in logo_res.values() if v),
            "channels_fallback_checked": len(cid_all_logos_bad),
            "channels_without_logo": len(channels_without_logo),
        },
        "sample_check": sample,
        "channels": channels_json,
    }
    with open(OUT_STATS, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    # ---- 13. index.html（GitHub Pages 首页） ----
    rows_html = []
    for c in CATEGORIES:
        ch_list = [x for x in channels_json if x["category"] == c]
        if not ch_list:
            continue
        rows_html.append(
            f'<tr><td><b>{html.escape(c)}</b></td>'
            f'<td>{cat_chans.get(c, 0)}</td>'
            f'<td>{cat_lines.get(c, 0)}</td>'
            f'<td>{sum(1 for r in final_rows if r["cat"] == c and r["verified"])}</td></tr>'
        )
    ch_names_html = []
    for c in CATEGORIES:
        ch_list = [x["name"] for x in channels_json if x["category"] == c]
        if not ch_list:
            continue
        ch_names_html.append(
            f"<p><b>{html.escape(c)}</b>（{len(ch_list)}）：{html.escape('、'.join(ch_list))}</p>"
        )
    raw_base = "https://raw.githubusercontent.com/JackChangLed/iptv-auto/main/out/"
    sample_html = "".join(
        f"<li>{'✅' if s['ok'] else '❌'} {html.escape(s['channel'])} — "
        f"HTTP {s['status']} / {s['ms']}ms</li>"
        for s in sample
    )
    index_html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>iptv-auto · 中文直播源</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;max-width:860px;margin:24px auto;padding:0 16px;line-height:1.6;color:#1f2328}}
code{{background:#f3f4f6;padding:2px 6px;border-radius:4px;word-break:break-all}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}th,td{{border:1px solid #d0d7de;padding:6px 10px;text-align:left}}
th{{background:#f6f8fa}}a{{color:#0969da}}.muted{{color:#57606a;font-size:14px}}
</style></head><body>
<h1>📡 iptv-auto · 每日自动更新中文直播源</h1>
<p class="muted">生成时间：{now.strftime('%Y-%m-%d %H:%M')} (Asia/Shanghai) · 用时 {stats['duration_s']}s</p>
<p><b>订阅地址（M3U）：</b><br>
<code>https://jackchangled.github.io/iptv-auto/iptv-live.m3u</code><br>
备用：<code>{raw_base}iptv-live.m3u</code></p>
<p><b>EPG：</b><code>{html.escape(EPG_URL)}</code>（已实测 {epg_report.get('status')}，
{epg_report.get('channels')} 个频道）</p>
<p><b>总览：</b>{total_channels} 个频道 / {len(final_rows)} 条线路（本轮实测通过 {verified_lines} 条，种子托底 {unverified_seed_lines} 条）</p>
<table><tr><th>分类</th><th>频道数</th><th>线路数</th><th>实测通过</th></tr>{''.join(rows_html)}</table>
<h2>抽检 5 条</h2><ul>{sample_html}</ul>
<h2>频道清单</h2>{''.join(ch_names_html)}
<p class="muted">数据来自 <a href="https://github.com/JackChangLed/iptv-auto">JackChangLed/iptv-auto</a> ·
查看统计：<a href="stats.json">stats.json</a></p>
</body></html>"""
    with open(OUT_INDEX, "w", encoding="utf-8") as f:
        f.write(index_html)

    # ---- 14. 终端摘要 ----
    print("=" * 60)
    print(f"updated_at={stats['updated_at']}  duration={stats['duration_s']}s")
    print(f"EPG: {stats['epg_url']} ok={epg_report.get('ok')} channels={epg_report.get('channels')}")
    print(f"candidates={stats['candidates_total']} alive={stats['probe_alive']} "
          f"(seed {stats['probe_alive_seed']}, new {stats['probe_alive_new']})")
    print(f"RESULT: {total_channels} channels / {len(final_rows)} lines "
          f"(verified {verified_lines}, fallback seed {unverified_seed_lines})")
    for c in CATEGORIES:
        print(f"  {c}: {cat_chans.get(c, 0)} channels / {cat_lines.get(c, 0)} lines "
              f"(verified {stats['categories'][c]['verified_lines']})")
    print(f"logos: unique={len(unique_logos)} ok={stats['logos']['ok']} "
          f"without_logo={len(channels_without_logo)}")
    print("sample check:")
    for s in sample:
        print(f"  {'OK ' if s['ok'] else 'BAD'} {s['channel']} | HTTP {s['status']} "
              f"hls={s['hls']} {s['ms']}ms {s['url']}")
    print("=" * 60)

    if not final_rows:
        print("ERROR: empty playlist", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
