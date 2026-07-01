# HermesRepliesTwitter

A small, security-conscious X/Twitter reply agent for monitoring high-signal accounts and preparing fast contextual replies.

The project is designed for a Hermes-style workflow:

1. Watch a curated list of X accounts.
2. Detect fresh posts while they are still early.
3. Print the exact source post plus a few contextual reply options.
4. Optionally open X's web composer in Chromium.
5. Only post when explicitly requested with `--post`.

This repository intentionally avoids shipping private browser profiles, cookies, API keys, tokens, logs, or personal runtime state.

## Hermes Tweet companion

Use this repository when you want a local reply-prep loop for selected accounts. Use [Hermes Tweet](https://github.com/Xquik-dev/hermes-tweet) when you need a packaged Hermes Agent plugin for broader X/Twitter exploration, profile or timeline reads, and opt-in tweet or follow actions guarded by explicit environment settings.

## What this does

- Monitors X/Twitter accounts for recent posts.
- Uses public Nitter RSS when available.
- Merges/falls back to X's public guest GraphQL flow when possible, which helps catch fresh posts that RSS mirrors sometimes miss.
- Filters out replies, reposts, old posts, and already-seen tweet ids.
- Generates simple contextual reply suggestions locally.
- Provides a Chromium/Playwright helper that can open the reply composer through the X web UI.
- Protects against duplicate replies by writing a local posted log.

## What this does not do

- It does not include your X login session.
- It does not include any API keys.
- It does not require the paid X API in the current version.
- It does not bypass login or platform controls.
- It does not post anything unless you explicitly pass `--post` to the Chromium helper.
- It does not promise compliance with X automation rules. You are responsible for using it safely and respecting X's Terms of Service.

## Repository structure

```text
.
├── scripts/
│   ├── x_hot_posts_watch.py        # Finds fresh source posts and prints reply opportunities
│   └── x_chromium_autoreply.js     # Opens/posts a reply through Chromium web UI
├── .env.example                    # Example configuration
├── requirements.txt                # Python dependency list
├── package.json                    # Node dependency list
├── .gitignore                      # Keeps browser sessions and local state out of git
└── README.md
```

## Requirements

- Python 3.10+
- Node.js 18+
- Chromium or Google Chrome/Chromium available on your machine
- An X account logged in inside the dedicated Chromium profile if you want to post through the web UI

Python dependency:

```bash
pip install -r requirements.txt
```

Node dependency:

```bash
npm install
```

## Configuration

Copy the example environment file:

```bash
cp .env.example .env
```

Edit `.env`:

```bash
X_TARGET_HANDLE=YOUR_HANDLE
X_WATCH_HANDLES=OpenAI,AnthropicAI,xai,solana,BNBCHAIN,ethereum,VitalikButerin,Cointelegraph,WatcherGuru
X_WATCH_MAX_AGE_MINUTES=45
X_WATCH_COUNT=3
X_WATCH_PRIMARY=nitter
X_REPLY_STATE_DIR=~/.x-reply-agent
CHROMIUM_PATH=chromium
X_CHROMIUM_CDP_PORT=9222
```

Important: `.env` is ignored by git. Do not commit local state, browser profiles, cookies, or logs.

## How the watcher works

Run:

```bash
python3 scripts/x_hot_posts_watch.py
```

If it finds fresh posts, it prints blocks like this:

```text
hot x posts detected. Review the exact source text and suggested replies below.

POST @OpenAI age=4m source=x_graphql score=123
text: Example source post text...
url: https://x.com/OpenAI/status/1234567890123456789
option 1: good ai updates change habits, not just benchmarks
option 2: this gets interesting when it saves time without needing babysitting
option 3: the gap between demo and daily use is still the whole game imo
END_POST
```

A scheduler, cron job, Hermes task, or human can then decide whether one of those options is good enough to use.

## How the Chromium reply helper works

First check whether Chromium can launch and whether you are logged in:

```bash
node scripts/x_chromium_autoreply.js --status
```

If it says login is needed, a Chromium window will open. Log in to X manually. The login session is stored only in your local `X_REPLY_STATE_DIR` profile directory.

Open a reply composer without posting:

```bash
node scripts/x_chromium_autoreply.js \
  --url "https://x.com/OpenAI/status/1234567890123456789" \
  --text "good ai updates change habits, not just benchmarks"
```

Actually post the reply:

```bash
node scripts/x_chromium_autoreply.js \
  --url "https://x.com/OpenAI/status/1234567890123456789" \
  --text "good ai updates change habits, not just benchmarks" \
  --post
```

The helper refuses empty text, over-280-character text, invalid tweet ids, and obvious placeholder ids. It also keeps a local duplicate-protection log so it does not reply twice to the same source tweet id.

## Example Hermes / cron workflow

One simple pattern is:

1. Run `x_hot_posts_watch.py` every few minutes.
2. If stdout is empty, do nothing.
3. If stdout contains candidates, ask your agent to choose the best reply option.
4. Call `x_chromium_autoreply.js` with the selected URL and text.
5. Keep a Telegram/Discord/email report of what happened.

Pseudo-command:

```bash
*/2 * * * * cd /path/to/HermesRepliesTwitter && . ./.env && python3 scripts/x_hot_posts_watch.py
```

For autonomous posting, keep the final posting step behind a quality threshold and monitor logs closely. A safer starting point is review-only mode: send the detected post and reply options to yourself, then manually approve.

## Safety and privacy checklist

Before making your own fork public, verify:

- No `.env` file is committed.
- No browser profile is committed.
- No cookies or local storage are committed.
- No `state/` or `logs/` directories are committed.
- No personal phone numbers, tokens, chat ids, or private webhook URLs appear in the repo.
- The only account handles in the code are public monitored accounts or placeholders.

Useful local check:

```bash
git grep -nE "(token|secret|cookie|password|Authorization|Bearer|telegram|webhook|api_key|github_pat_|gho_)" || true
```

Note: the source code contains the string `Bearer` because X's public web guest flow uses a public bearer token extracted from the public web bundle. That is not a private account token.

## Roadmap

### 1. Better VPS deployment

The next production step is to move the watcher and posting helper to a small VPS. A VPS setup would make the agent more reliable because it can run 24/7 without depending on a laptop, WSL session, or local browser window.

Planned VPS improvements:

- systemd service for the watcher
- separate systemd timer or cron schedule
- structured JSON logs
- health checks
- Telegram/Discord notifications
- safer rate limits
- explicit approval mode before posting
- automatic restart on failure
- encrypted secrets storage
- backup/restore for the local duplicate-protection state

### 2. Optional X API mode

A future version may support official X API keys. That would allow cleaner reads/writes, better error handling, and fewer browser automation edge cases.

Possible API-mode features:

- OAuth-based posting
- official recent-search or timeline endpoints
- better rate-limit handling
- reliable reply ids after publishing
- safer production deployments
- no dependency on a logged-in Chromium profile

The current browser-based mode is useful for experimentation, but official API mode is the cleaner long-term direction if the account grows or the automation becomes business-critical.

### 3. Better ranking and reply generation

Planned ranking upgrades:

- source reputation weighting
- freshness weighting
- engagement velocity detection
- topic-specific thresholds
- duplicate angle detection
- reply style profiles
- automatic skip reasons
- post-mortem metrics based on impressions/replies/likes

### 4. Human-in-the-loop controls

Before full autonomy, the recommended path is:

1. Backtest-only reports.
2. Manual approval.
3. Autopost only for high-confidence replies.
4. Daily review of replies and metrics.
5. Gradual threshold tuning.

## License

MIT
