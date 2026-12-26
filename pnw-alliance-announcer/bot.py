"""Politics & War Unaligned Nation Monitor & Welcome/Recruitment DM Bot.

Periodically polls the Politics & War GraphQL API v3 (read-only) for the most
recent unaligned nations in the game (ordered by ID DESC, paginated with a safe
limit). When a new unaligned nation matches the configured filters:
  1. Optionally sends an in-game welcome/recruitment message via P&W API v1
     (protected by ENABLE_INGAME_DM=false by default).
  2. Optionally posts a log embed to a Discord channel if DISCORD_TOKEN and
     ANNOUNCE_CHANNEL_ID are configured.

If DISCORD_TOKEN is empty, runs as a pure Python terminal loop without trying
to connect to Discord.

State is persisted atomically in state.json only when changed. On first boot
(no state.json), existing recent nations are seeded silently without sending
any retroactive messages or announcements.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "state.json"

PNW_GRAPHQL_URL = "https://api.politicsandwar.com/graphql"
PNW_SEND_MESSAGE_URL = "https://politicsandwar.com/api/send-message/"

# Safe pagination limits for polling newest nations in the game.
FETCH_PAGE_SIZE = 100
MAX_FETCH_PAGES = 2

RECENT_NATIONS_QUERY = """
query RecentNations($first: Int, $page: Int) {
  nations(first: $first, page: $page, orderBy: [{ column: ID, order: DESC }]) {
    paginatorInfo {
      hasMorePages
      currentPage
      lastPage
    }
    data {
      id
      nation_name
      leader_name
      alliance_id
      alliance_position
      num_cities
      score
      color
      flag
      vacation_mode_turns
    }
  }
}
"""

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("pnw-announcer")

OnNewNationCallback = Callable[[dict[str, Any], str], Awaitable[None]]


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, name: str) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer for {name}: {value!r}") from exc


def _parse_optional_int(value: str | None, name: str) -> int | None:
    if value is None or value.strip() == "":
        return None
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer for {name}: {value!r}") from exc


def _parse_int_set(value: str | None, default: set[int], name: str) -> set[int]:
    if value is None or value.strip() == "":
        return set(default)
    result: set[int] = set()
    for part in value.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            result.add(int(cleaned))
        except ValueError as exc:
            raise ValueError(f"Invalid integer in {name}: {cleaned!r}") from exc
    return result


def _is_unaligned(nation: dict[str, Any]) -> bool:
    """Return True if the nation is not in an alliance (nor an applicant)."""
    position = str(nation.get("alliance_position") or "").upper()
    if position:
        return position == "NOALLIANCE"

    raw_alliance_id = nation.get("alliance_id")
    if raw_alliance_id is None:
        return True
    try:
        return int(raw_alliance_id) == 0
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class Config:
    pnw_api_key: str
    discord_token: str
    announce_channel_id: int | None
    poll_interval_seconds: int
    min_cities: int
    max_cities: int
    max_messages_per_cycle: int
    ignore_nation_ids: set[int]
    enable_ingame_dm: bool
    welcome_subject: str
    welcome_message: str
    send_delay_seconds: float

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv(BASE_DIR / ".env")

        pnw_api_key = os.getenv("PNW_API_KEY", "").strip()
        if not pnw_api_key:
            raise ValueError(
                "Missing required environment variable: PNW_API_KEY. "
                "Please fill in your .env file."
            )

        discord_token = os.getenv("DISCORD_TOKEN", "").strip()
        announce_channel_id = _parse_optional_int(
            os.getenv("ANNOUNCE_CHANNEL_ID"), "ANNOUNCE_CHANNEL_ID"
        )

        poll_interval = _parse_int(
            os.getenv("POLL_INTERVAL_SECONDS"), 300, "POLL_INTERVAL_SECONDS"
        )
        if poll_interval < 30:
            logger.warning(
                "POLL_INTERVAL_SECONDS=%s is very low; clamping to 30 seconds.",
                poll_interval,
            )
            poll_interval = 30

        min_cities = max(0, _parse_int(os.getenv("MIN_CITIES"), 0, "MIN_CITIES"))
        max_cities = max(0, _parse_int(os.getenv("MAX_CITIES"), 0, "MAX_CITIES"))
        if max_cities > 0 and min_cities > max_cities:
            raise ValueError(
                f"MIN_CITIES ({min_cities}) cannot be greater than MAX_CITIES ({max_cities})."
            )

        max_messages_per_cycle = max(
            0,
            _parse_int(
                os.getenv("MAX_MESSAGES_PER_CYCLE"), 5, "MAX_MESSAGES_PER_CYCLE"
            ),
        )
        ignore_nation_ids = _parse_int_set(
            os.getenv("IGNORE_NATION_ID"), {6}, "IGNORE_NATION_ID"
        )
        enable_ingame_dm = _parse_bool(os.getenv("ENABLE_INGAME_DM"), default=False)

        welcome_subject = os.getenv("WELCOME_SUBJECT", "").strip()
        raw_message = os.getenv("WELCOME_MESSAGE", "").strip()
        welcome_message = raw_message.replace("\\n", "\n")

        raw_delay = os.getenv("SEND_DELAY_SECONDS", "2.0").strip()
        try:
            send_delay = max(0.0, float(raw_delay)) if raw_delay else 2.0
        except ValueError as exc:
            raise ValueError(
                f"Invalid float for SEND_DELAY_SECONDS: {raw_delay!r}"
            ) from exc

        return cls(
            pnw_api_key=pnw_api_key,
            discord_token=discord_token,
            announce_channel_id=announce_channel_id,
            poll_interval_seconds=poll_interval,
            min_cities=min_cities,
            max_cities=max_cities,
            max_messages_per_cycle=max_messages_per_cycle,
            ignore_nation_ids=ignore_nation_ids,
            enable_ingame_dm=enable_ingame_dm,
            welcome_subject=welcome_subject,
            welcome_message=welcome_message,
            send_delay_seconds=send_delay,
        )


def render_template(template: str, nation_name: str, leader_name: str) -> str:
    """Replace supported placeholders in welcome subject/message templates."""
    return template.replace("%leader%", leader_name).replace("%nation%", nation_name)


class StateStore:
    """Lightweight JSON store with atomic writes for seen nation IDs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.initialized: bool = False
        self.seen_nation_ids: set[int] = set()
        self.baseline_max_id: int | None = None
        self.initialized_at: str | None = None

    def load(self) -> None:
        if not self.path.exists():
            self.initialized = False
            self.seen_nation_ids = set()
            self.baseline_max_id = None
            return

        with self.path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)

        raw_ids = data.get("seen_nation_ids", [])
        self.seen_nation_ids = {int(nid) for nid in raw_ids}
        raw_baseline = data.get("baseline_max_id")
        self.baseline_max_id = int(raw_baseline) if raw_baseline is not None else None
        self.initialized_at = data.get("initialized_at")
        self.initialized = True
        logger.info(
            "Loaded %d seen nation ID(s) (baseline_max_id=%s) from %s.",
            len(self.seen_nation_ids),
            self.baseline_max_id,
            self.path.name,
        )

    def save_atomic(self) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        if not self.initialized_at:
            self.initialized_at = now_iso

        payload = {
            "initialized_at": self.initialized_at,
            "updated_at": now_iso,
            "baseline_max_id": self.baseline_max_id,
            "seen_nation_ids": sorted(self.seen_nation_ids),
        }

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                json.dump(payload, tmp_file, indent=2)
                tmp_file.write("\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())

            os.replace(tmp_path, self.path)
            self.initialized = True
            logger.debug(
                "Atomically saved %d nation ID(s) to %s.",
                len(self.seen_nation_ids),
                self.path.name,
            )
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise


class NationMonitor:
    """Core P&W poller and in-game DM sender (works with or without Discord)."""

    def __init__(
        self,
        config: Config,
        state: StateStore,
        on_new_nation: OnNewNationCallback | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.on_new_nation = on_new_nation
        self.http_session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        if self.http_session is None or self.http_session.closed:
            timeout = aiohttp.ClientTimeout(total=30)
            self.http_session = aiohttp.ClientSession(
                timeout=timeout,
                headers={"User-Agent": "pnw-alliance-announcer/2.0"},
            )

    async def close(self) -> None:
        if self.http_session is not None and not self.http_session.closed:
            await self.http_session.close()

    async def fetch_recent_nations(self) -> tuple[list[dict[str, Any]], set[int], int | None]:
        """Read-only paginated fetch of the newest nations ordered by ID DESC.

        Returns:
            (unaligned_nations, all_fetched_ids, highest_fetched_id)
        """
        assert self.http_session is not None

        unaligned_nations: list[dict[str, Any]] = []
        all_fetched_ids: set[int] = set()
        highest_id: int | None = None

        for page in range(1, MAX_FETCH_PAGES + 1):
            payload = {
                "query": RECENT_NATIONS_QUERY,
                "variables": {
                    "first": FETCH_PAGE_SIZE,
                    "page": page,
                },
            }
            async with self.http_session.post(
                PNW_GRAPHQL_URL,
                params={"api_key": self.config.pnw_api_key},
                json=payload,
            ) as resp:
                if resp.status != 200:
                    body_preview = (await resp.text())[:300]
                    raise RuntimeError(
                        f"P&W GraphQL API returned HTTP {resp.status}: {body_preview}"
                    )
                result = await resp.json(content_type=None)

            if result.get("errors"):
                raise RuntimeError(f"P&W GraphQL errors: {result['errors']}")

            nations_block = (result.get("data") or {}).get("nations") or {}
            page_data = nations_block.get("data") or []
            if not page_data:
                break

            page_ids: list[int] = []
            for nation in page_data:
                nid = int(nation["id"])
                page_ids.append(nid)
                all_fetched_ids.add(nid)
                if highest_id is None or nid > highest_id:
                    highest_id = nid
                if _is_unaligned(nation):
                    unaligned_nations.append(nation)

            paginator = nations_block.get("paginatorInfo") or {}
            if not paginator.get("hasMorePages"):
                break

            # Once initialized, stop paginating early if this page already
            # reached nations at or below the first-boot baseline / seen set.
            if self.state.initialized:
                min_page_id = min(page_ids)
                if (
                    self.state.baseline_max_id is not None
                    and min_page_id <= self.state.baseline_max_id
                ) or all(nid in self.state.seen_nation_ids for nid in page_ids):
                    break

        return unaligned_nations, all_fetched_ids, highest_id

    async def send_ingame_welcome_dm(self, nation: dict[str, Any]) -> str:
        """Send an in-game message via P&W API v1 if ENABLE_INGAME_DM=true.

        Returns a status label: 'sent', 'dry-run', 'skipped', or 'failed'.
        """
        assert self.http_session is not None

        nation_id = int(nation["id"])
        nation_name = nation.get("nation_name") or f"Nation #{nation_id}"
        leader_name = nation.get("leader_name") or "Leader"

        if not self.config.welcome_subject or not self.config.welcome_message:
            logger.warning(
                "Skipping in-game DM for %s (%d): WELCOME_SUBJECT or WELCOME_MESSAGE is empty.",
                nation_name,
                nation_id,
            )
            return "skipped"

        subject = render_template(self.config.welcome_subject, nation_name, leader_name)
        body = render_template(self.config.welcome_message, nation_name, leader_name)

        if not self.config.enable_ingame_dm:
            logger.info(
                "[DRY-RUN] ENABLE_INGAME_DM=false -> Would send in-game DM to %s (%d) "
                "| Subject: %r",
                nation_name,
                nation_id,
                subject,
            )
            return "dry-run"

        form_data = {
            "to": str(nation_id),
            "subject": subject,
            "message": body,
        }

        try:
            async with self.http_session.post(
                PNW_SEND_MESSAGE_URL,
                params={"key": self.config.pnw_api_key},
                data=form_data,
            ) as resp:
                raw_text = await resp.text()
                if resp.status != 200:
                    logger.error(
                        "In-game DM failed for %s (%d): HTTP %d - %s",
                        nation_name,
                        nation_id,
                        resp.status,
                        raw_text[:250],
                    )
                    return "failed"

                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    logger.error(
                        "In-game DM returned non-JSON response for %s (%d): %s",
                        nation_name,
                        nation_id,
                        raw_text[:250],
                    )
                    return "failed"

                if data.get("success"):
                    logger.info(
                        "Sent in-game welcome DM to %s (%d).",
                        nation_name,
                        nation_id,
                    )
                    return "sent"

                logger.error(
                    "P&W API rejected in-game DM for %s (%d): %s",
                    nation_name,
                    nation_id,
                    data.get("general_message") or data,
                )
                return "failed"
        except aiohttp.ClientError as exc:
            logger.error(
                "Network error while sending in-game DM to %s (%d): %s",
                nation_name,
                nation_id,
                exc,
            )
            return "failed"

    async def poll_once(self) -> None:
        try:
            unaligned_nations, all_fetched_ids, highest_id = (
                await self.fetch_recent_nations()
            )
        except Exception as exc:
            logger.error("Failed to fetch recent nations from P&W API v3: %s", exc)
            return

        # First boot: seed state.json silently without firing retroactive spam.
        if not self.state.initialized:
            self.state.seen_nation_ids.update(all_fetched_ids)
            self.state.baseline_max_id = highest_id
            self.state.save_atomic()
            logger.info(
                "First boot complete: seeded %d existing nation(s) (baseline_max_id=%s) "
                "into %s (no retroactive notifications sent).",
                len(all_fetched_ids),
                highest_id,
                self.state.path.name,
            )
            return

        new_nations = [
            nation
            for nation in unaligned_nations
            if int(nation["id"]) not in self.state.seen_nation_ids
            and (
                self.state.baseline_max_id is None
                or int(nation["id"]) > self.state.baseline_max_id
            )
        ]

        if not new_nations:
            logger.debug(
                "Poll complete: %d recent unaligned nation(s) checked, none new.",
                len(unaligned_nations),
            )
            return

        # Process oldest new nations first (FIFO).
        new_nations.sort(key=lambda item: int(item["id"]))
        logger.info("Detected %d new unaligned nation(s).", len(new_nations))

        state_changed = False
        notifications_sent = 0

        try:
            for nation in new_nations:
                nation_id = int(nation["id"])
                nation_name = nation.get("nation_name") or f"Nation #{nation_id}"
                num_cities = int(nation.get("num_cities") or 0)
                vm_turns = int(nation.get("vacation_mode_turns") or 0)

                if nation_id in self.config.ignore_nation_ids:
                    logger.info(
                        "Ignoring nation %s (%d): matches IGNORE_NATION_ID.",
                        nation_name,
                        nation_id,
                    )
                    self.state.seen_nation_ids.add(nation_id)
                    state_changed = True
                    continue

                if vm_turns > 0:
                    logger.info(
                        "Skipping nation %s (%d): in vacation mode (%d turns).",
                        nation_name,
                        nation_id,
                        vm_turns,
                    )
                    self.state.seen_nation_ids.add(nation_id)
                    state_changed = True
                    continue

                if self.config.min_cities > 0 and num_cities < self.config.min_cities:
                    logger.info(
                        "Skipping nation %s (%d): %d cities < MIN_CITIES (%d).",
                        nation_name,
                        nation_id,
                        num_cities,
                        self.config.min_cities,
                    )
                    self.state.seen_nation_ids.add(nation_id)
                    state_changed = True
                    continue

                if self.config.max_cities > 0 and num_cities > self.config.max_cities:
                    logger.info(
                        "Skipping nation %s (%d): %d cities > MAX_CITIES (%d).",
                        nation_name,
                        nation_id,
                        num_cities,
                        self.config.max_cities,
                    )
                    self.state.seen_nation_ids.add(nation_id)
                    state_changed = True
                    continue

                if (
                    self.config.max_messages_per_cycle > 0
                    and notifications_sent >= self.config.max_messages_per_cycle
                ):
                    logger.info(
                        "Reached MAX_MESSAGES_PER_CYCLE (%d); deferring remaining "
                        "nation(s) to the next poll cycle.",
                        self.config.max_messages_per_cycle,
                    )
                    break

                if notifications_sent > 0 and self.config.send_delay_seconds > 0:
                    await asyncio.sleep(self.config.send_delay_seconds)

                dm_status = await self.send_ingame_welcome_dm(nation)
                if self.on_new_nation is not None:
                    await self.on_new_nation(nation, dm_status)

                self.state.seen_nation_ids.add(nation_id)
                state_changed = True
                notifications_sent += 1
        finally:
            if state_changed:
                self.state.save_atomic()


async def run_terminal_mode(config: Config, state: StateStore) -> None:
    """Run the monitor as a standalone pure-Python terminal loop (no Discord)."""
    monitor = NationMonitor(config=config, state=state)
    await monitor.start()
    logger.info(
        "Running in pure terminal mode (no Discord). Polling newest unaligned "
        "nations every %ds | MIN_CITIES=%d | MAX_CITIES=%s | "
        "MAX_MESSAGES_PER_CYCLE=%s | ENABLE_INGAME_DM=%s",
        config.poll_interval_seconds,
        config.min_cities,
        config.max_cities if config.max_cities > 0 else "unlimited",
        config.max_messages_per_cycle
        if config.max_messages_per_cycle > 0
        else "unlimited",
        config.enable_ingame_dm,
    )
    try:
        while True:
            await monitor.poll_once()
            await asyncio.sleep(config.poll_interval_seconds)
    except asyncio.CancelledError:
        pass
    finally:
        await monitor.close()


def run_discord_mode(config: Config, state: StateStore) -> None:
    """Run the monitor with optional Discord embed logging."""
    try:
        import discord
        from discord.ext import tasks
    except ImportError:
        logger.error(
            "DISCORD_TOKEN is set, but discord.py is not installed. "
            "Install it (`pip install discord.py`) or leave DISCORD_TOKEN empty "
            "to run in pure terminal mode."
        )
        sys.exit(1)

    class PnWDiscordAnnouncerBot(discord.Client):
        def __init__(self) -> None:
            intents = discord.Intents.default()
            super().__init__(intents=intents)
            self.monitor = NationMonitor(
                config=config,
                state=state,
                on_new_nation=self.send_discord_announcement,
            )

        async def setup_hook(self) -> None:
            await self.monitor.start()
            self.poll_nations.change_interval(seconds=config.poll_interval_seconds)
            self.poll_nations.start()

        async def close(self) -> None:
            if self.poll_nations.is_running():
                self.poll_nations.cancel()
            await self.monitor.close()
            await super().close()

        async def on_ready(self) -> None:
            logger.info(
                "Logged in to Discord as %s (ID: %s). Polling newest unaligned "
                "nations every %ds | MIN_CITIES=%d | MAX_CITIES=%s | "
                "MAX_MESSAGES_PER_CYCLE=%s | ENABLE_INGAME_DM=%s | "
                "ANNOUNCE_CHANNEL_ID=%s",
                self.user,
                self.user.id if self.user else "unknown",
                config.poll_interval_seconds,
                config.min_cities,
                config.max_cities if config.max_cities > 0 else "unlimited",
                config.max_messages_per_cycle
                if config.max_messages_per_cycle > 0
                else "unlimited",
                config.enable_ingame_dm,
                config.announce_channel_id or "disabled",
            )

        async def send_discord_announcement(
            self, nation: dict[str, Any], dm_status: str
        ) -> None:
            channel_id = config.announce_channel_id
            if channel_id is None:
                return

            channel = self.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.fetch_channel(channel_id)
                except (
                    discord.NotFound,
                    discord.Forbidden,
                    discord.HTTPException,
                ) as exc:
                    logger.error(
                        "Unable to access ANNOUNCE_CHANNEL_ID=%d: %s", channel_id, exc
                    )
                    return

            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                logger.error(
                    "ANNOUNCE_CHANNEL_ID=%d is not a text channel or thread.",
                    channel_id,
                )
                return

            nation_id = int(nation["id"])
            nation_name = nation.get("nation_name") or f"Nation #{nation_id}"
            leader_name = nation.get("leader_name") or "Unknown"
            num_cities = nation.get("num_cities", 0)
            score = nation.get("score", 0.0)
            color_name = str(nation.get("color") or "unknown").capitalize()
            flag_url = nation.get("flag")

            embed = discord.Embed(
                title=f"New Unaligned Nation: {nation_name}",
                url=f"https://politicsandwar.com/nation/id={nation_id}",
                description=(
                    f"**{leader_name}** is unaligned (`NOALLIANCE`) and matched "
                    "the recruitment monitor."
                ),
                color=(
                    discord.Color.green()
                    if dm_status == "sent"
                    else discord.Color.blue()
                ),
                timestamp=datetime.now(timezone.utc),
            )
            embed.add_field(name="Leader", value=leader_name, inline=True)
            embed.add_field(name="Nation ID", value=str(nation_id), inline=True)
            embed.add_field(name="In-Game DM", value=dm_status, inline=True)
            embed.add_field(name="Cities", value=str(num_cities), inline=True)
            embed.add_field(name="Score", value=f"{float(score):,.2f}", inline=True)
            embed.add_field(name="Color", value=color_name, inline=True)

            if isinstance(flag_url, str) and flag_url.startswith(
                ("http://", "https://")
            ):
                embed.set_thumbnail(url=flag_url)

            dm_mode = "enabled" if config.enable_ingame_dm else "disabled (dry-run)"
            embed.set_footer(text=f"Politics & War • In-game DM: {dm_mode}")

            try:
                await channel.send(embed=embed)
                logger.info(
                    "Posted Discord log embed for %s (%d) in channel %d.",
                    nation_name,
                    nation_id,
                    channel_id,
                )
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.error(
                    "Failed to send Discord embed for nation %d: %s", nation_id, exc
                )

        @tasks.loop(seconds=300)
        async def poll_nations(self) -> None:
            await self.monitor.poll_once()

        @poll_nations.before_loop
        async def before_poll_nations(self) -> None:
            await self.wait_until_ready()

    bot = PnWDiscordAnnouncerBot()
    bot.run(config.discord_token, log_handler=None)


def main() -> None:
    try:
        config = Config.from_env()
    except ValueError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    state = StateStore(STATE_FILE)
    state.load()

    if config.discord_token:
        run_discord_mode(config, state)
    else:
        if config.announce_channel_id is not None:
            logger.warning(
                "ANNOUNCE_CHANNEL_ID is set, but DISCORD_TOKEN is empty; "
                "running in pure terminal mode without Discord."
            )
        try:
            asyncio.run(run_terminal_mode(config, state))
        except KeyboardInterrupt:
            logger.info("Interrupted by user. Shutting down.")


if __name__ == "__main__":
    main()
