# PnW Unaligned Nation Monitor & Recruiter

A lightweight, standalone script for **Politics & War** that periodically monitors the **newest unaligned nations** (nations without an alliance) via the GraphQL API v3 (`orderBy: ID DESC`, using paginated requests with a safe limit) and sends automated welcome/recruitment messages via the API v1 (`/api/send-message/`).

It runs as a **pure Python loop in the terminal** (no Discord required), with an **optional Discord embed logging** feature if the `DISCORD_TOKEN` and `ANNOUNCE_CHANNEL_ID` variables are provided.

## Features

- Asynchronous queries (`aiohttp`) to fetch the latest nations, sorted by `ID DESC`, filtering for those without an alliance (`NOALLIANCE`) and not in *vacation mode*.
- **Optional Discord integration:**
- If `DISCORD_TOKEN` is left empty, the script runs as a pure Python terminal loop without attempting to connect to Discord. 
- If both `DISCORD_TOKEN` and `ANNOUNCE_CHANNEL_ID` are provided, it sends a log embed to Discord for every nation processed.
- Sends in-game messages via the API v1 (`POST https://politicsandwar.com/api/send-message/?key={PNW_API_KEY}`), supporting placeholders such as `%leader%` and `%nation%`.
- Built-in safety measures:
- Uses `state.json` with atomic writes and a **silent seed** on the first run (ensuring no messages are sent retroactively to nations that already existed before the script was started). 
- Includes an `ENABLE_INGAME_DM=false` setting, acting as a safeguard for *dry-run* testing. - Filters: `MIN_CITIES`, `MAX_CITIES` (`0` = no limit), `IGNORE_NATION_ID` (default `6`), `MAX_MESSAGES_PER_CYCLE` (default `5`), and `SEND_DELAY_SECONDS` (default `2.0`).

## Installation

Requires Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

> If running only in terminal mode (without Discord), only `aiohttp` and `python-dotenv` are required.

## Configuration

Copy `.env.example` to `.env` (or edit the existing `.env` file) and fill in your settings:

```env
PNW_API_KEY=your_pnw_api_key
DISCORD_TOKEN=
ANNOUNCE_CHANNEL_ID=
POLL_INTERVAL_SECONDS=300
MIN_CITIES=0
MAX_CITIES=0
MAX_MESSAGES_PER_CYCLE=5
IGNORE_NATION_ID=6
ENABLE_INGAME_DM=false
SEND_DELAY_SECONDS=2.0
WELCOME_SUBJECT=Welcome to Politics & War, %leader%!
WELCOME_MESSAGE=Hello %leader%,\n\nWelcome to Politics & War! We saw %nation% is unaligned and would love to help you grow.
```

### Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `PNW_API_KEY` | Yes | — | Politics & War API key (for GraphQL v3 reading and v1 sending). |
| `DISCORD_TOKEN` | No | empty | If empty, it runs in a pure terminal loop without Discord. |
| `ANNOUNCE_CHANNEL_ID` | No | empty | Discord channel/thread ID for log embeds (used in conjunction with `DISCORD_TOKEN`). |
| `POLL_INTERVAL_SECONDS` | No | `300` | Intervalo between polling cycles in seconds (minimum `30`). |
| `MIN_CITIES` | No | `0` | Minimum number of cities required (`0` = no minimum). |
| `MAX_CITIES` | No | `0` | Maximum number of cities allowed (`0` = no limit; e.g., `3` for beginners). |
| `MAX_MESSAGES_PER_CYCLE` | No | `5` | Maximum number of nations to notify per cycle (`0` = unlimited). Excess nations will be processed in the next cycle. |
| `IGNORE_NATION_ID` | No | `6` | ID or comma-separated list of nation IDs to ignore (e.g., `6,12345`). |
| `ENABLE_INGAME_DM` | No | `false` | Safety lock: while set to `false`, it only records `[DRY-RUN]` in the log. |
| `SEND_DELAY_SECONDS` | No | `2.0` | Pause in seconds between consecutive messages sent within the same cycle. |
| `WELCOME_SUBJECT` | For sending | empty | Subject line for the in-game message (supports `%leader%` and `%nation%`). |
| `WELCOME_MESSAGE` | For sending | empty | Body of the in-game message (supports `%leader%`, `%nation%`, and `\n` for line breaks). | ## Dry-Run (Test Mode)

Keep `ENABLE_INGAME_DM=false` and run:

```bash
python3 bot.py
```

- On the **first run** (without `state.json`), the script silently records the current recent nations and the `baseline_max_id` into `state.json`, without sending any retroactive messages.
- In subsequent cycles, any new, unallied nations that pass the filters will trigger a `[DRY-RUN]` log in the terminal (and an embed on Discord, if configured), without sending actual DMs.

## Enabling Live In-Game DMs

Once the logs appear correct:

1. Fill in `WELCOME_SUBJECT` and `WELCOME_MESSAGE` in the `.env` file.
2. Change `ENABLE_INGAME_DM=true` in the `.env` file.
3. Restart `python3 bot.py`.
