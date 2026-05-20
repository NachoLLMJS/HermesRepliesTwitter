#!/usr/bin/env python3
"""Watch selected X/Twitter accounts and print fresh reply opportunities.

This script is intentionally credential-light:
- Public timelines are read through Nitter RSS when available.
- It can also use X's public guest GraphQL flow as a fallback/merge source.
- It does not log in, does not post, and does not store secrets.

The output is designed to be consumed by a scheduler/agent (for example Hermes)
that decides whether to draft or publish a reply.
"""
import json
import os
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path

import requests

DEFAULT_HANDLES = [
    # AI / dev tools
    "OpenAI", "OpenAIDevs", "AnthropicAI", "xai", "cursor_ai", "Replit",
    "vercel", "perplexity_ai", "NousResearch", "Teknium",
    # Web3 / crypto
    "toly", "HyperliquidX", "base", "solana", "avax", "BNBCHAIN", "binance",
    "cz_binance", "ethereum", "VitalikButerin", "arbitrum", "0xPolygon",
    "SuiNetwork", "monad_xyz", "SeiNetwork", "Cointelegraph", "WatcherGuru", "Uniswap",
]

HANDLES = [h.strip() for h in os.environ.get("X_WATCH_HANDLES", ",".join(DEFAULT_HANDLES)).split(",") if h.strip()]
TARGET_HANDLE = os.environ.get("X_TARGET_HANDLE", "YOUR_HANDLE").lstrip("@")
MAX_AGE_MINUTES = int(os.environ.get("X_WATCH_MAX_AGE_MINUTES", "45"))
COUNT_PER_USER = int(os.environ.get("X_WATCH_COUNT", "3"))
PRIMARY_SOURCE = os.environ.get("X_WATCH_PRIMARY", "nitter").strip().lower()
STATE_DIR = Path(os.environ.get("X_REPLY_STATE_DIR", Path.home() / ".x-reply-agent"))
STATE_PATH = STATE_DIR / "x_hot_posts_seen.json"
STATUS_PATH = STATE_DIR / "x_hot_posts_status.json"
LOG_PATH = STATE_DIR / "x_hot_posts_watch.log"
UA = os.environ.get("X_WATCH_USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/123 Safari/537.36")
NITTER_INSTANCES = [
    x.strip().rstrip("/")
    for x in os.environ.get("X_WATCH_NITTER_INSTANCES", "https://nitter.net,https://nitter.poast.org,https://xcancel.com").split(",")
    if x.strip()
]


def write_status(status):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(status, indent=2, sort_keys=True))


def log_line(message):
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now(timezone.utc).isoformat()} {message}\n")


def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:
        return {"seen": {}, "last_run": None}


def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True))


def get_session():
    # X publishes a public bearer token inside the web bundle. The guest token below
    # is not a user credential and does not grant account access.
    main = requests.get("https://abs.twimg.com/responsive-web/client-web/main.e69da32a.js", headers={"User-Agent": UA}, timeout=20).text
    m = re.search(r"Bearer ([A-Za-z0-9%]+)", main)
    if not m:
        raise RuntimeError("could not extract public bearer token")
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "authorization": "Bearer " + m.group(1),
        "x-twitter-active-user": "yes",
        "x-twitter-client-language": "en",
    })
    r = s.post("https://api.x.com/1.1/guest/activate.json", timeout=20)
    r.raise_for_status()
    s.headers["x-guest-token"] = r.json()["guest_token"]
    return s, main


def module(main, operation):
    m = re.search(
        r'queryId:"([^"]+)",operationName:"' + re.escape(operation) + r'".*?metadata:\{featureSwitches:\[(.*?)\],fieldToggles:\[(.*?)\]\}',
        main,
    )
    if not m:
        raise RuntimeError(f"could not find module for {operation}")
    qid = m.group(1)
    features = {k: True for k in re.findall(r'"([^"]+)"', m.group(2))}
    fields = {k: True for k in re.findall(r'"([^"]+)"', m.group(3))}
    return qid, features, fields


def gql(s, main, operation, variables):
    qid, features, field_toggles = module(main, operation)
    params = {
        "variables": json.dumps(variables, separators=(",", ":")),
        "features": json.dumps(features, separators=(",", ":")),
        "fieldToggles": json.dumps(field_toggles, separators=(",", ":")),
    }
    r = s.get(f"https://api.x.com/graphql/{qid}/{operation}", params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def collect_tweets(data):
    out = []
    seen = set()

    def walk(o):
        if isinstance(o, dict):
            legacy = o.get("legacy")
            if isinstance(legacy, dict) and "full_text" in legacy and o.get("rest_id") not in seen:
                seen.add(o.get("rest_id"))
                user = ""
                try:
                    user = o["core"]["user_results"]["result"]["core"]["screen_name"]
                except Exception:
                    pass
                out.append({
                    "id": o.get("rest_id"),
                    "user": user,
                    "text": legacy.get("full_text", ""),
                    "created_at": legacy.get("created_at"),
                    "likes": legacy.get("favorite_count", 0),
                    "replies": legacy.get("reply_count", 0),
                    "retweets": legacy.get("retweet_count", 0),
                    "quotes": legacy.get("quote_count", 0),
                    "in_reply_to": legacy.get("in_reply_to_status_id_str"),
                    "source": "x_graphql",
                })
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    return out


def strip_html(text):
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def fetch_nitter_tweets(handle):
    last_error = None
    headers = {"User-Agent": UA, "Accept": "application/rss+xml,text/xml,*/*"}
    for instance in NITTER_INSTANCES:
        try:
            r = requests.get(f"{instance}/{handle}/rss", headers=headers, timeout=15)
            r.raise_for_status()
            root = ET.fromstring(r.text)
            tweets = []
            for item in root.findall("./channel/item")[:COUNT_PER_USER]:
                link = (item.findtext("link") or "").strip()
                title = strip_html(item.findtext("title") or "")
                description = strip_html(item.findtext("description") or "")
                pub_date = (item.findtext("pubDate") or "").strip()
                m = re.search(r"/status/(\d+)", link)
                if not m:
                    continue
                tweets.append({
                    "id": m.group(1), "user": handle, "text": description or title,
                    "created_at": pub_date, "likes": 0, "replies": 0, "retweets": 0,
                    "quotes": 0, "in_reply_to": None, "source": f"nitter:{instance}",
                })
            if tweets:
                return tweets
        except Exception as e:
            last_error = e
    raise RuntimeError(f"nitter failed for @{handle}: {last_error}")


def sanitize_for_prompt(text):
    text = text or ""
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in {"Cf", "Cc", "Cs"})


def clean_text(text):
    text = sanitize_for_prompt(text)
    text = re.sub(r"https://t\.co/\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:300]


def suggested_replies(text, handle, n=3):
    lower = text.lower()
    candidates = []

    def has(words): return any(w in lower for w in words)

    if has(["payment", "pay ", "paid", "checkout", "transaction", "visa", "settlement"]):
        candidates += [
            "the win is when it feels like a normal payment and nobody has to think about the chain",
            "the less the user has to understand, the more real this gets imo",
            "this only works at scale if the crypto part disappears from the user experience",
        ]
    if has(["launch", "live", "mainnet", "testnet", "beta", "release", "shipping", "rolled out"]):
        candidates += [
            "shipping is the part that matters, the market gets bored of promises pretty fast",
            "the real test starts after launch, when users touch it without the hype filter",
            "now the question is whether people keep using it after the first wave",
        ]
    if has(["ai", "agent", "agents", "model", "claude", "gpt", "openai", "anthropic", "xai"]):
        candidates += [
            "good ai updates change habits, not just benchmarks",
            "this gets interesting when it saves time without needing babysitting",
            "the gap between demo and daily use is still the whole game imo",
        ]
    if has(["wallet", "account", "login", "onboarding", "ux", "mobile", "consumer"]):
        candidates += [
            "the best ux is usually the one you barely have to explain",
            "consumer crypto only works if the first minute feels normal",
            "if this removes one confusing step, it is probably bigger than it looks",
        ]
    if not candidates:
        candidates += [
            "the useful question is what changes after this, not just what got announced",
            "the headline is fine, but the follow through is what usually matters",
            "this is cool if it changes what people do next week, not just what they repost today",
        ]

    deduped = []
    seen = set()
    for c in candidates:
        key = c.lower().strip()
        if key not in seen:
            deduped.append(c)
            seen.add(key)
    seed = sum(ord(ch) for ch in (handle + text[:180]))
    start = seed % len(deduped)
    return (deduped[start:] + deduped[:start])[:n]


def main():
    state = load_state()
    seen = state.setdefault("seen", {})
    now = datetime.now(timezone.utc)
    alerts = []
    handles_checked = tweets_seen_this_run = skipped_old_or_seen = errors = nitter_uses = 0

    try:
        s, bundle = get_session()
    except Exception as e:
        s = bundle = None
        log_line(f"public x session failed, nitter-only mode: {e}")

    def fetch_graphql_tweets(handle):
        if s is None or bundle is None:
            raise RuntimeError("x public session unavailable")
        user = gql(s, bundle, "UserByScreenName", {"screen_name": handle})
        uid = user["data"]["user"]["result"]["rest_id"]
        data = gql(s, bundle, "UserTweets", {
            "userId": uid, "count": COUNT_PER_USER, "includePromotedContent": False,
            "withQuickPromoteEligibilityTweetFields": False, "withVoice": True,
        })
        return [tw for tw in collect_tweets(data) if (tw.get("user") or "").lower() == handle.lower()]

    for handle in HANDLES:
        try:
            tweets = []
            if PRIMARY_SOURCE in {"nitter", "merged"}:
                try:
                    tweets = fetch_nitter_tweets(handle)
                    nitter_uses += 1
                except Exception:
                    tweets = []
                try:
                    by_id = {tw.get("id"): tw for tw in tweets if tw.get("id")}
                    for tw in fetch_graphql_tweets(handle):
                        if tw.get("id"):
                            by_id[tw["id"]] = tw
                    tweets = list(by_id.values())
                except Exception:
                    if not tweets:
                        raise
            else:
                try:
                    tweets = fetch_graphql_tweets(handle)
                except Exception:
                    tweets = fetch_nitter_tweets(handle)
                    nitter_uses += 1
        except Exception:
            errors += 1
            continue

        handles_checked += 1
        tweets_seen_this_run += len(tweets)
        for tw in tweets:
            tid = tw.get("id")
            text = tw.get("text") or ""
            if not tid or tid in seen:
                skipped_old_or_seen += 1
                continue
            if tw.get("in_reply_to") or text.startswith("RT @"):
                seen[tid] = int(time.time())
                continue
            try:
                dt = parsedate_to_datetime(tw["created_at"])
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            except Exception:
                seen[tid] = int(time.time())
                continue
            age_min = (now - dt).total_seconds() / 60
            if age_min < 0 or age_min > MAX_AGE_MINUTES:
                seen[tid] = int(time.time())
                continue
            score = tw.get("likes", 0) + 3 * tw.get("replies", 0) + 2 * tw.get("retweets", 0) + 2 * tw.get("quotes", 0)
            alerts.append((age_min, score, tw.get("user") or handle, tw))
            seen[tid] = int(time.time())

    if len(seen) > 3000:
        state["seen"] = dict(sorted(seen.items(), key=lambda kv: kv[1], reverse=True)[:2000])
    state["last_run"] = now.isoformat()
    save_state(state)

    status = {
        "last_run": now.isoformat(), "status": "ok", "target_handle": TARGET_HANDLE,
        "handles_total": len(HANDLES), "handles_checked": handles_checked, "handle_errors": errors,
        "nitter_uses": nitter_uses, "tweets_seen_this_run": tweets_seen_this_run,
        "skipped_old_or_seen": skipped_old_or_seen, "alerts": len(alerts),
        "max_age_minutes": MAX_AGE_MINUTES, "count_per_user": COUNT_PER_USER,
    }
    write_status(status)
    log_line(f"ok handles={handles_checked}/{len(HANDLES)} errors={errors} tweets={tweets_seen_this_run} alerts={len(alerts)}")

    if not alerts:
        return

    alerts.sort(key=lambda x: (x[0], -x[1]))
    print("hot x posts detected. Review the exact source text and suggested replies below.\n")
    for age_min, score, handle, tw in alerts[:8]:
        url = f"https://x.com/{handle}/status/{tw['id']}"
        print(f"POST @{handle} age={int(age_min)}m source={tw.get('source', 'x')} score={score}")
        print(f"text: {clean_text(tw['text'])}")
        print(f"url: {url}")
        for idx, reply in enumerate(suggested_replies(tw["text"], handle), 1):
            print(f"option {idx}: {reply}")
        print("END_POST\n")


if __name__ == "__main__":
    main()
