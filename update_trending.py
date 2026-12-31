#!/usr/bin/env python3
"""Daily GitHub trending updater for CYLater.

Fetches GitHub Search API (unauthenticated first, token surrogate fallback),
writes trending.json, rebuilds the site, pushes via push_blog.py.
Run standalone: python3 ~/workspace/blog/update_trending.py
On API failure: keeps old data, exits nonzero, does not push.

Intros live in trending_i18n.json ({full_name: {zh,en,ko,ja,ru}}) plus
trending_zh.json ({full_name: 中文介绍}) for Chinese; both maintained by
hand/agent, this script never overwrites them. build.py falls back to the
original description for repos/languages without a translation.

Daily cron flow for new entries:
  1. python3 ~/workspace/blog/update_trending.py        (fetch + publish)
  2. python3 ~/workspace/blog/update_trending.py --check-missing
     Lists repos in trending.json lacking an intro in any of the five
     languages, with original description/language/topics for translation.
  3. If any are listed, write one concise sentence per repo in ALL five
     languages (zh/en/ko/ja/ru; what it does, plain language, accurate to
     the original; no hype, no invented features) into trending_i18n.json,
     and the Chinese one also into trending_zh.json, then rebuild +
     republish:
       python3 ~/workspace/blog/build.py
       python3 ~/workspace/custom-connectors/custom.github-blog/bin/push_blog.py "Add trending intros in 5 languages"
"""
import json, os, re, subprocess, sys, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "trending.json")
CST = timezone(timedelta(hours=8))
PUSH = os.path.expanduser("~/workspace/custom-connectors/custom.github-blog/bin/push_blog.py")


_USE_TOKEN = False
_LAST_FETCH = 0.0


def fetch(query, per_page, page=1):
    global _USE_TOKEN, _LAST_FETCH
    # Pace search requests to stay under the authenticated search limit
    # (30/min); the Chinese list merges many keyword queries.
    wait = 2.1 - (time.time() - _LAST_FETCH)
    if wait > 0:
        time.sleep(wait)
    _LAST_FETCH = time.time()
    url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
        {"q": query, "sort": "stars", "order": "desc",
         "per_page": per_page, "page": page})
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cylater-blog"}
    for use_token in ((True,) if _USE_TOKEN else (False, True)):
        req = urllib.request.Request(url, headers=headers)
        if use_token:
            sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
            from dynamic_credentials import add_surrogate_to_request
            add_surrogate_to_request(req, "custom.github-blog",
                                     allowed_hosts=["api.github.com"])
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())["items"]
        except urllib.error.HTTPError as e:
            print(f"fetch {'token' if use_token else 'unauth'} HTTP {e.code} q={query}",
                  file=sys.stderr)
            if e.code not in (403, 429):
                raise
            if not use_token:
                _USE_TOKEN = True  # unauthenticated search quota exhausted
    raise RuntimeError(f"GitHub API failed for query: {query}")


# Grey-area exclusion (user decision 2026-12-31): account-registration
# automation and AI restriction-bypass ("解缚/破限") projects are kept
# off both leaderboards. Patterns are deliberately narrow -- generic
# security research terms (reverse engineering, penetration testing,
# exploit research) are NOT blocked.
BLOCKED_REPOS = {"awesdfr/gpt-automation", "youywef/workbuddy-unbound"}
BLOCKED_PATTERNS = [re.compile(p, re.I) for p in (
    r"注册机", r"批量注册", r"自动注册.{0,6}(账号|帐号|账户)",
    r"解缚", r"破限", r"破甲", r"越狱提示", r"绕过.{0,8}(风控|内容限制|安全限制)",
    r"\bunbound\b", r"jailbreak\s*(prompt|prompts|tool|kit)?\b.{0,30}\b(prompt|llm|gpt|chatgpt|claude|ai)\b",
    r"\b(prompt|llm|gpt|chatgpt|claude)\b.{0,30}\bjailbreak",
    r"account\s*(generator|creator|registration)\s*(bot|automation|tool)?",
    r"(auto|mass|bulk)[-\s]?(register|registration|signup|sign-up)",
    r"(registration|signup|sign-up)\s*bot",
)]


def is_blocked(item):
    if item["full_name"].lower() in BLOCKED_REPOS:
        return True
    text = " ".join([item["full_name"], item.get("description") or "",
                     " ".join(item.get("topics") or [])])
    return any(p.search(text) for p in BLOCKED_PATTERNS)


def slim(item, prev_stars):
    stars = item["stargazers_count"]
    gain = stars - prev_stars[item["full_name"]] if item["full_name"] in prev_stars else None
    return {
        "full_name": item["full_name"],
        "url": item["html_url"],
        "description": (item.get("description") or "").strip(),
        "language": item.get("language") or "",
        "stars": stars,
        "forks": item["forks_count"],
        "gain": gain,
        "created_at": item["created_at"][:10],
        "pushed_at": item["pushed_at"][:10],
        "topics": (item.get("topics") or [])[:4],
    }


def check_missing():
    zh = {}
    zh_path = os.path.join(BASE, "trending_zh.json")
    if os.path.exists(zh_path):
        zh = json.load(open(zh_path, encoding="utf-8"))
    i18n = {}
    i18n_path = os.path.join(BASE, "trending_i18n.json")
    if os.path.exists(i18n_path):
        i18n = json.load(open(i18n_path, encoding="utf-8"))
    data = json.load(open(DATA, encoding="utf-8"))
    missing = []
    seen = set()
    for section in ("weekly", "top", "zh_weekly", "zh_top"):
        for r in data.get(section, []):
            name = r["full_name"]
            if name in seen:
                continue
            seen.add(name)
            entry = i18n.get(name) or {}
            lacks = [l for l in ("zh", "en", "ko", "ja", "ru")
                     if not (entry.get(l) or "").strip()]
            if "zh" in lacks and (zh.get(name) or "").strip():
                lacks.remove("zh")
            if lacks:
                missing.append((r, lacks))
    if not missing:
        print("all repos have intros in zh/en/ko/ja/ru")
        return
    print(f"{len(missing)} repos missing intros:")
    for r, lacks in missing:
        print(f"- {r['full_name']} | missing: {','.join(lacks)} | "
              f"{r.get('language') or '-'} | "
              f"{r.get('description') or '(no description)'} | "
              f"topics: {','.join(r.get('topics') or [])}")

def main():
    if "--check-missing" in sys.argv:
        check_missing()
        return
    prev = {}
    if os.path.exists(DATA):
        try:
            old = json.load(open(DATA, encoding="utf-8"))
            for section in ("weekly", "top", "zh_weekly", "zh_top"):
                for r in old.get(section, []):
                    prev[r["full_name"]] = r["stars"]
        except Exception as e:
            print("old data unreadable, ignoring:", e, file=sys.stderr)

    now = datetime.now(CST)
    week_ago = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    # Chinese list definition: repo description contains Chinese -- at
    # least 10 CJK characters, or 7+ CJK making up >=30% of the letters
    # (short Chinese descriptions like "100天从新手到大师"; bilingual
    # descriptions from Chinese teams such as AstrBot pass on count alone,
    # no ratio requirement). English-only descriptions are excluded even
    # for Chinese projects. Archived repos are excluded. GitHub Search
    # has no natural-language filter, so merge many common Chinese keyword
    # queries in:description (paginated), filter locally, rank by stars.
    def is_chinese(item):
        if item.get("archived"):
            return False
        desc = item.get("description") or ""
        # Japanese descriptions also contain kanji; kana marks them out.
        if len(re.findall(r"[\u3040-\u30ff]", desc)) >= 3:
            return False
        cjk = len(re.findall(r"[\u4e00-\u9fff]", desc))
        if cjk >= 10:
            return True
        if cjk < 7:
            return False
        letters = cjk + len(re.findall(r"[A-Za-z]", desc))
        return letters > 0 and cjk / letters >= 0.3
    ZH_KEYWORDS = ("中文", "开源", "的", "工具", "教程", "项目", "学习",
                   "开发", "系统", "平台", "框架", "指南", "面试", "技术",
                   "资源", "数据", "模型", "应用", "服务", "管理", "免费",
                   "中国", "代码", "算法", "智能", "网站", "客户端",
                   "服务器", "数据库", "网络", "安全", "游戏", "视频",
                   "音乐", "阅读", "笔记", "文档", "翻译", "助手", "插件",
                   "天", "新手", "书籍", "博客", "自动", "生成", "分析")
    def fetch_chinese(extra, min_stars, limit, pages):
        merged = {}
        for kw in ZH_KEYWORDS:
            for page in range(1, pages + 1):
                items = fetch(f"{kw} in:description {extra} stars:>{min_stars}",
                              100, page=page)
                for item in items:
                    if is_chinese(item) and not is_blocked(item):
                        merged[item["full_name"]] = item
                if len(items) < 100:
                    break
                # Results are star-sorted: once a page ends below the
                # current cut-off, deeper pages cannot enter the list.
                if len(merged) >= limit:
                    cutoff = sorted((i["stargazers_count"]
                                     for i in merged.values()),
                                    reverse=True)[limit - 1]
                    if items[-1]["stargazers_count"] < cutoff:
                        break
        ranked = sorted(merged.values(), key=lambda i: -i["stargazers_count"])
        return ranked[:limit]
    try:
        weekly = [i for i in fetch(f"created:>{week_ago} stars:>50", 100)
                  if not is_blocked(i)][:20]
        top = [i for i in fetch("stars:>1000", 100)
               if not is_blocked(i)][:50]
        zh_weekly = fetch_chinese(f"created:>{week_ago}", 10, 20, pages=2)
        zh_top = fetch_chinese("", 1000, 50, pages=3)
    except Exception as e:
        print("ERROR: fetch failed, keeping old data:", e, file=sys.stderr)
        sys.exit(1)
    if len(weekly) < 5 or len(top) < 20 or len(zh_top) < 20:
        print("ERROR: suspiciously few results, keeping old data", file=sys.stderr)
        sys.exit(1)

    data = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M"),
        "weekly": [slim(i, prev) for i in weekly],
        "top": [slim(i, prev) for i in top],
        "zh_weekly": [slim(i, prev) for i in zh_weekly],
        "zh_top": [slim(i, prev) for i in zh_top],
    }
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"wrote {DATA}: weekly={len(data['weekly'])} top={len(data['top'])} zh_weekly={len(data['zh_weekly'])} zh_top={len(data['zh_top'])} at {data['updated_at']}")

    subprocess.run([sys.executable, os.path.join(BASE, "build.py")], check=True)
    subprocess.run([sys.executable, PUSH,
                    f"Update GitHub trending {data['updated_at']}"], check=True)
    print("published")
    check_missing()


if __name__ == "__main__":
    main()
