import argparse
import logging
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import (
    Error as PlaywrightError,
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


MATCH_PATH = re.compile(r"/spielbericht/(\d+)/?$")
DATE_PATH = re.compile(r"/datum/(\d{4}-\d{2}-\d{2})")

logger = logging.getLogger(__name__)


def build_round_url(
    league_code: str,
    season: int,
    round_number: int,
) -> str:
    """Build the Transfermarkt URL for one league matchday."""
    league = LEAGUES[league_code]

    return (
        f"https://www.transfermarkt.com/{league.slug}/spieltag/"
        f"wettbewerb/{league_code}/saison_id/{season}/"
        f"spieltag/{round_number}"
    )


def download_matchday(url: str) -> str:
    """Download a matchday page and return its rendered HTML.

    Args:
        url: Transfermarkt matchday URL.

    Returns:
        The rendered page HTML.

    Raises:
        ValueError: If the page cannot be downloaded or match links do not load.
    """
    logger.info("Downloading matchday with Playwright")
    logger.info("URL: %s", url)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                channel="chrome",
                headless=True,
            )

            try:
                page = browser.new_page()

                response = page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=30000,
                )

                if response:
                    logger.info(
                        "Browser response: HTTP %s",
                        response.status,
                    )
                    waf_action = response.headers.get("x-amzn-waf-action")
                    if response.status >= 400:
                        raise ValueError(
                            f"Matchday returned HTTP {response.status}"
                        )
                    if response.status == 202 or waf_action:
                        logger.warning(
                            "Matchday returned HTTP %s%s; waiting for fixture links",
                            response.status,
                            f" with WAF action {waf_action}"
                            if waf_action
                            else "",
                        )

                logger.info("Waiting for match links")

                try:
                    page.wait_for_selector(
                        'a[href*="/spielbericht/"]',
                        timeout=20000,
                    )
                except PlaywrightTimeoutError as error:
                    if response and response.headers.get("x-amzn-waf-action"):
                        message = (
                            "Transfermarkt WAF challenge did not resolve; "
                            "fixture links are unavailable."
                        )
                    else:
                        message = (
                            "Match links did not load. Transfermarkt may "
                            "require verification."
                        )
                    raise ValueError(
                        message
                    ) from error

                html = page.content()

                logger.info("Matchday page loaded successfully")

                return html

            finally:
                browser.close()

    except PlaywrightError as error:
        raise ValueError(
            f"Playwright download failed: {error}"
        ) from error


def parse_matches(html: str) -> list[dict[str, str | None]]:
    """Extract fixture IDs, teams, and dates from matchday page HTML.

    Args:
        html: Rendered Transfermarkt matchday page.

    Returns:
        Fixture records with IDs, teams, and optional dates.

    Raises:
        ValueError: If no fixtures are found or a row lacks its ID or teams.
    """
    logger.info("Parsing matches")

    soup = BeautifulSoup(html, "html.parser")

    matches = []
    seen_ids = set()

    rows = soup.select("tr.table-grosse-schrift")

    logger.info("Found %s potential match rows", len(rows))

    for row_number, row in enumerate(rows, start=1):
        result = row.select_one(
            'td.spieltagsansicht-ergebnis a[href*="/spielbericht/"]'
        )

        if not result:
            continue

        match = MATCH_PATH.search(
            urlsplit(result.get("href", "")).path
        )

        if not match:
            raise ValueError(
                f"Cannot extract match ID from row {row_number}"
            )

        game_id = match.group(1)

        if game_id in seen_ids:
            raise ValueError(f"Duplicate match ID: {game_id}")

        teams = row.select(
            'td.spieltagsansicht-vereinsname.hide-for-small '
            'a[title][href*="/verein/"]'
        )

        if len(teams) != 2:
            raise ValueError(
                f"Cannot identify teams for match {game_id}"
            )

        home_team = teams[0].get("title", "").strip()
        away_team = teams[1].get("title", "").strip()

        if not home_team or not away_team:
            raise ValueError(
                f"Missing team name for match {game_id}"
            )

        date = None
        date_row = row.find_next_sibling("tr")

        if date_row:
            date_link = date_row.select_one(
                'a[href*="/datum/"]'
            )

            if date_link:
                date_match = DATE_PATH.search(
                    date_link.get("href", "")
                )

                if date_match:
                    date = date_match.group(1)

        if date is None:
            logger.warning(
                "Missing date: %s vs %s",
                home_team,
                away_team,
            )

        matches.append({
            "id": game_id,
            "home_team": home_team,
            "away_team": away_team,
            "date": date,
        })

        seen_ids.add(game_id)

    if not matches:
        raise ValueError("No matches found in matchday")

    logger.info("Parsed %s matches", len(matches))

    return matches


def collect_round(
    league_code: str,
    season: int,
    round_number: int,
    expected: int | None = None,
) -> int:
    """Collect fixtures for one league or all configured leagues.

    Args:
        league_code: Configured league code or ``ALL``.
        season: Starting year of the season.
        round_number: Matchday number to collect.
        expected: Optional expected fixture count per league.

    Returns:
        ``0`` if all selected leagues succeed, otherwise ``1``.
    """
    league_codes = selected_league_codes(league_code)

    successful = []
    failed = []
    total_matches = 0

    logger.info("=" * 50)
    logger.info("Starting Transfermarkt collection")
    logger.info("Season: %s | Round: %s", season, round_number)
    logger.info("Leagues: %s", len(league_codes))

    for code in league_codes:
        league = LEAGUES[code]

        try:
            logger.info("-" * 50)
            logger.info("League: %s (%s)", league.name, code)

            url = build_round_url(
                code,
                season,
                round_number,
            )

            html = download_matchday(url)
            matches = parse_matches(html)

            if expected is not None and len(matches) != expected:
                raise ValueError(
                    f"Expected {expected} matches, found {len(matches)}"
                )

            round_dir = round_output_dir(code, season, round_number)

            round_file = round_dir / "round.json"

            round_data = {
                "league": {
                    "code": code,
                    "name": league.name,
                },
                "season": season,
                "round": round_number,
                "matches": matches,
            }

            round_dir.mkdir(parents=True, exist_ok=True)

            write_json_atomically(round_file, round_data)

            count = len(matches)
            total_matches += count
            successful.append(code)

            logger.info("Saved: %s", round_file)
            logger.info("Completed: %s matches", count)

        except (OSError, ValueError) as error:
            logger.error(
                "%s (%s) failed: %s",
                league.name,
                code,
                error,
            )
            failed.append(code)

    logger.info("=" * 50)
    logger.info("COLLECTION SUMMARY")
    logger.info("Successful: %s/%s", len(successful), len(league_codes))
    logger.info("Failed: %s/%s", len(failed), len(league_codes))
    logger.info("Total matches: %s", total_matches)

    if successful:
        logger.info("Completed leagues: %s", ", ".join(successful))

    if failed:
        logger.error("Failed leagues: %s", ", ".join(failed))

    logger.info("=" * 50)

    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect Transfermarkt matchday data."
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
        "--expected",
        type=int,
        help="Expected match count (single league only)",
    )

    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging level",
    )

    return parser


def main() -> int:
    """Parse command-line arguments and run matchday collection."""
    parser = build_parser()
    args = parser.parse_args()

    configure_logging(args.log_level)

    if args.season <= 0 or args.round <= 0:
        parser.error("Season and round must be positive integers.")

    if args.expected is not None and args.expected <= 0:
        parser.error("--expected must be a positive integer.")

    if args.league == "ALL" and args.expected is not None:
        parser.error("--expected cannot be used with ALL.")

    try:
        return collect_round(
            args.league,
            args.season,
            args.round,
            args.expected,
        )

    except (OSError, ValueError) as error:
        logger.error("Collection failed: %s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
