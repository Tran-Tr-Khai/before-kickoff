import argparse
import json
import logging
from pathlib import Path
from typing import Any, TypedDict

from playwright.sync_api import (
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from ..common import (
    LEAGUES,
    configure_logging,
    round_output_dir,
    selected_league_codes,
    write_json_atomically,
)
from .parser import build_game_url, parse_game


logger = logging.getLogger(__name__)


class DownloadedGame(TypedDict):
    match_html: str
    lineup_html: str | None
    statistics_html: str | None


# Browser

def download_game(page: Page, game_id: str) -> DownloadedGame:
    """Download the match report, lineups, and statistics pages.

    The match report also contains a compact lineup if the detailed page fails.

    Args:
        page: Open Playwright page used for report and lineup requests.
        game_id: Transfermarkt game identifier.

    Returns:
        Match report HTML and optional lineup and statistics HTML.
    """

    url = build_game_url(game_id)

    logger.info("Downloading match: %s", game_id)
    logger.debug("URL: %s", url)

    response = page.goto(
        url,
        wait_until="domcontentloaded",
        timeout=30000,
    )

    if response:
        logger.info(
            "Match %s: HTTP %s",
            game_id,
            response.status,
        )
        waf_action = response.headers.get("x-amzn-waf-action")
        if response.status >= 400:
            if waf_action:
                raise ValueError(
                    f"Transfermarkt WAF {waf_action} response for match "
                    f"{game_id} (HTTP {response.status})"
                )
            raise ValueError(
                f"Match {game_id} returned HTTP {response.status}"
            )
        if response.status == 202 or waf_action:
            logger.warning(
                "Match %s returned HTTP %s%s; waiting for match content",
                game_id,
                response.status,
                f" with WAF action {waf_action}" if waf_action else "",
            )

    try:
        page.wait_for_selector(".sb-spieldaten", timeout=20000)
    except PlaywrightTimeoutError as error:
        waf_action = (
            response.headers.get("x-amzn-waf-action")
            if response
            else None
        )
        if waf_action:
            raise ValueError(
                f"Transfermarkt WAF {waf_action} challenge did not resolve "
                f"for match {game_id}"
            ) from error
        if response and response.status == 202:
            raise ValueError(
                f"Match {game_id} returned HTTP 202 without match content"
            ) from error
        raise

    match_html = page.content()

    # Build detail URLs from the home/away team slugs in the report header.
    detail_urls = page.evaluate("""
    (gameId) => {
        const links = Array.from(document.querySelectorAll(
            '.sb-spielbericht-head a[href*="/verein/"]'
        ));
        const teams = [];

        for (const link of links) {
            const url = new URL(link.href);
            const id = url.pathname.match(/\/verein\/(\d+)/)?.[1];
            const slug = url.pathname.split('/').filter(Boolean)[0];
            if (id && slug && !teams.some(team => team.id === id)) {
                teams.push({id, slug});
            }
        }

        if (teams.length !== 2) {
            return {lineup: null, statistics: null, teams};
        }

        const matchSlug = `${teams[0].slug}_${teams[1].slug}`;
        const detailUrl = (section) => new URL(
            `/${matchSlug}/${section}/spielbericht/${gameId}`,
            location.origin,
        ).href;

        return {
            lineup: detailUrl('aufstellung'),
            statistics: detailUrl('statistik'),
            teams,
        };
    }
    """, game_id)

    lineup_html = None
    statistics_html = None
    for kind, selector in (
        ("lineup", ".box table.items"),
        ("statistics", ".sb-statistik, .sb-st-ballbesitz"),
    ):
        detail_url = detail_urls.get(kind)
        if not detail_url:
            logger.warning(
                "%s URL unavailable for %s. Team links: %s",
                kind,
                game_id,
                detail_urls.get("teams", []),
            )
            continue
        try:
            detail_response = page.goto(
                detail_url,
                wait_until="domcontentloaded",
                timeout=30000,
            )
            if detail_response and detail_response.status < 400:
                waf_action = detail_response.headers.get("x-amzn-waf-action")
                if detail_response.status == 202 or waf_action:
                    logger.warning(
                        "%s for %s returned HTTP %s%s; waiting for content",
                        kind,
                        game_id,
                        detail_response.status,
                        f" with WAF action {waf_action}"
                        if waf_action
                        else "",
                    )

                page.wait_for_selector(selector, timeout=10000)
                if kind == "lineup":
                    lineup_html = page.content()
                else:
                    try:
                        page.wait_for_selector(
                            ".highcharts-data-labels tspan", timeout=3000,
                        )
                    except PlaywrightTimeoutError:
                        logger.debug("Possession chart unavailable for %s", game_id)
                    statistics_html = page.content()
            else:
                logger.warning("%s unavailable for %s", kind, game_id)

        except (PlaywrightError, PlaywrightTimeoutError) as error:
            logger.warning("Cannot download %s for %s: %s", kind, game_id, error)

    return {
        "match_html": match_html,
        "lineup_html": lineup_html,
        "statistics_html": statistics_html,
    }


# Collection

def load_round(round_file: Path) -> dict[str, Any]:
    """Load a round file and validate its top-level matches collection.

    Args:
        round_file: Path to the round JSON file.

    Returns:
        Parsed round data.

    Raises:
        ValueError: If the JSON is not an object with a matches list.
    """
    with round_file.open(
        "r",
        encoding="utf-8",
    ) as file:
        data = json.load(file)

    if not isinstance(data, dict):
        raise ValueError("Invalid round.json structure")

    if not isinstance(data.get("matches"), list):
        raise ValueError("Missing matches list in round.json")

    return data


def collect_game(
    league_code: str,
    season: int,
    round_number: int,
    overwrite: bool = False,
) -> int:
    """Collect detailed reports for fixtures already saved in ``round.json``.

    Existing game files are skipped unless ``overwrite`` is enabled.

    Args:
        league_code: Configured league code.
        season: Starting year of the season.
        round_number: Matchday number to collect.
        overwrite: Re-download game files that already exist.

    Returns:
        ``0`` if all matches succeed, otherwise ``1``.
    """
    round_dir = round_output_dir(league_code, season, round_number)

    round_file = round_dir / "round.json"
    games_dir = round_dir / "games"

    if not round_file.exists():
        raise FileNotFoundError(round_file)

    round_data = load_round(round_file)
    matches = round_data["matches"]

    games_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    successful = 0
    failed = 0
    skipped = 0

    logger.info("=" * 50)
    logger.info("Starting game collection")
    logger.info("League: %s", league_code)
    logger.info("Season: %s", season)
    logger.info("Round: %s", round_number)
    logger.info("Matches: %s", len(matches))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome",
            headless=True,
        )

        try:
            page = browser.new_page()

            page.set_default_timeout(15000)

            for index, match in enumerate(matches, start=1):
                game_id = str(match["id"])

                output_file = (
                    games_dir / f"{game_id}.json"
                )

                logger.info(
                    "[%s/%s] Match ID: %s",
                    index,
                    len(matches),
                    game_id,
                )

                previous = None
                if output_file.exists():
                    try:
                        previous = json.loads(output_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        logger.warning("Existing game JSON is invalid: %s", output_file)

                if previous and not overwrite:
                    lineups = previous.get("lineups") or {}
                    complete = (
                        all(len((lineups.get(side) or {}).get("starting") or []) == 11
                            for side in ("home", "away"))
                        and bool(previous.get("statistics"))
                    )
                    if complete:
                        logger.info("Already complete, skipping: %s", output_file)
                        skipped += 1
                        continue

                try:
                    downloaded = download_game(
                        page,
                        game_id,
                    )

                    game_data = parse_game(
                        game_id,
                        downloaded["match_html"],
                        downloaded["lineup_html"],
                        downloaded["statistics_html"],
                    )

                    teams = game_data["metadata"]["teams"]
                    if len(teams) != 2:
                        raise ValueError(f"Missing match teams: {game_id}")
                    for side, team in zip(("home_team", "away_team"), teams):
                        expected = match.get(side)
                        if expected and expected.casefold() != team["name"].casefold():
                            logger.warning(
                                "Team name differs from round.json: %s (%s / %s)",
                                game_id, expected, team["name"],
                            )

                    # Keep source information from round.json.
                    game_data["fixture"] = {
                        "home_team": match.get("home_team"),
                        "away_team": match.get("away_team"),
                        "date": match.get("date"),
                    }

                    game_data["collection"] = {
                        "source": "Transfermarkt",
                        "league": league_code,
                        "season": season,
                        "round": round_number,
                    }

                    write_json_atomically(
                        output_file,
                        game_data,
                    )

                    successful += 1

                    logger.info(
                        "Saved: %s",
                        output_file,
                    )

                except (
                    OSError,
                    ValueError,
                    PlaywrightError,
                ) as error:

                    failed += 1

                    logger.exception(
                        "Match %s failed: %s",
                        game_id,
                        error,
                    )

        finally:
            browser.close()

    logger.info("=" * 50)
    logger.info("GAME COLLECTION SUMMARY")
    logger.info("Total: %s", len(matches))
    logger.info("Successful: %s", successful)
    logger.info("Skipped: %s", skipped)
    logger.info("Failed: %s", failed)
    logger.info("=" * 50)

    return 1 if failed else 0


# CLI

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect Transfermarkt match details."
    )

    parser.add_argument(
        "league",
        type=str.upper,
        choices=[*LEAGUES, "ALL"],
        help="League code or ALL",
    )

    parser.add_argument(
        "season",
        type=int,
        help="Starting year of the season",
    )

    parser.add_argument(
        "round",
        type=int,
        help="Matchday number",
    )

    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-download existing match files",
    )

    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging level",
    )

    return parser


def main() -> int:
    """Parse command-line arguments and collect one or more leagues."""
    parser = build_parser()
    args = parser.parse_args()

    configure_logging(args.log_level)

    if args.season <= 0 or args.round <= 0:
        parser.error(
            "Season and round must be positive integers."
        )

    league_codes = selected_league_codes(args.league)

    results = []

    for code in league_codes:
        try:
            result = collect_game(
                code,
                args.season,
                args.round,
                args.overwrite,
            )

            results.append(result)

        except (OSError, ValueError) as error:
            logger.exception(
                "League %s failed: %s",
                code,
                error,
            )

            results.append(1)

    return 1 if any(results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
