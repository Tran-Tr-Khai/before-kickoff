import logging
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag


BASE_URL = "https://www.transfermarkt.com"

MATCH_URL = BASE_URL + "/spielbericht/index/spielbericht/{game_id}"

logger = logging.getLogger(__name__)

# Helpers

def clean_text(element: Tag | None) -> str | None:
    if element is None:
        return None

    value = element.get_text(" ", strip=True)

    return value or None


def extract_id(url: str, entity: str) -> str | None:
    match = re.search(
        rf"/{re.escape(entity)}/(\d+)",
        url,
    )

    return match.group(1) if match else None


def get_player_id(link: Tag | None) -> str | None:
    if link is None:
        return None

    href = link.get("href", "")

    return (
        extract_id(href, "spieler")
        or extract_id(href, "player-id")
    )


# Match URL

def build_game_url(game_id: str) -> str:
    return MATCH_URL.format(game_id=game_id)


# Match metadata

def parse_metadata(soup: BeautifulSoup) -> dict[str, Any]:
    """Extract the match header, score, venue, officials, and teams."""
    metadata = {
        "date": None,
        "kickoff": None,
        "stadium": None,
        "attendance": None,
        "referee": None,
        "competition": None,
        "matchday": None,
        "score": None,
        "halftime_score": None,
    }

    # Match date and matchday
    header_text = clean_text(
        soup.select_one(".sb-spieldaten")
    )

    if header_text:
        metadata["header"] = header_text

        matchday = re.search(
            r"(\d+)\.\s*(?:Matchday|Spieltag)",
            header_text,
            re.I,
        )
        if matchday:
            metadata["matchday"] = int(matchday.group(1))

        kickoff = re.search(
            r"\b(\d{1,2}:\d{2}\s*(?:AM|PM|Uhr))\b",
            header_text,
            re.I,
        )
        if kickoff:
            metadata["kickoff"] = re.sub(
                r"\s+",
                " ",
                kickoff.group(1),
            ).strip()

        referee = re.search(
            r"(?:Referee|Schiedsrichter):\s*([^|]+?)(?=\s*(?:\||$))",
            header_text,
            re.I,
        )
        if referee:
            metadata["referee"] = referee.group(1).strip()

    # Score
    score = (
        soup.select_one(".sb-endstand")
        or soup.select_one(".match-result")
    )

    metadata["score"] = clean_text(score)

    # Match information
    for element in soup.select(
        "span.hide-for-small, "
        ".sb-zusatzinfos span, "
        ".sb-spieldaten span"
    ):
        text = clean_text(element)

        if not text:
            continue

        lowered = text.lower()

        if "attendance" in lowered or "zuschauer" in lowered:
            attendance = re.search(
                r"(?:attendance|zuschauer):\s*(.+)$",
                text,
                re.I,
            )
            metadata["attendance"] = (
                attendance.group(1).strip() if attendance else text
            )

        elif "referee" in lowered or "schiedsrichter" in lowered:
            referee = re.search(
                r"(?:referee|schiedsrichter):\s*([^|]+)",
                text,
                re.I,
            )
            metadata["referee"] = (
                referee.group(1).strip() if referee else text
            )

    # Stadium link
    stadium = soup.select_one(
        '.sb-spieldaten a[href*="/stadion/"]'
    )

    metadata["stadium"] = clean_text(stadium)

    if stadium:
        metadata["stadium_url"] = urljoin(
            BASE_URL,
            stadium.get("href", ""),
        )

    competition = soup.select_one(
        '.sb-spielbericht-head .direct-headline__link[href*="/wettbewerb/"]'
    )
    metadata["competition"] = clean_text(competition)

    # Date from date links
    date_link = soup.select_one(
        '.sb-spieldaten a[href*="/datum/"]'
    )

    if date_link:
        date_match = re.search(
            r"/datum/(\d{4}-\d{2}-\d{2})",
            date_link.get("href", ""),
        )

        if date_match:
            metadata["date"] = date_match.group(1)

    halftime = re.search(
        r"\(\s*(\d+\s*:\s*\d+)\s*\)",
        metadata["score"] or "",
    )
    if halftime:
        metadata["halftime_score"] = re.sub(r"\s+", "", halftime.group(1))

    # Home and away teams
    teams = soup.select(
        '.sb-spielbericht-head a[href*="/verein/"]'
    )

    unique_teams = []
    seen = set()

    for team in teams:
        team_id = extract_id(
            team.get("href", ""),
            "verein",
        )

        name = clean_text(team)

        if team_id and name and team_id not in seen:
            seen.add(team_id)

            unique_teams.append({
                "id": team_id,
                "name": name,
                "url": urljoin(
                    BASE_URL,
                    team.get("href", ""),
                ),
            })

    metadata["teams"] = unique_teams[:2]

    return metadata


# Match events

def parse_event_minute(action: Tag) -> dict[str, int | str | None]:
    clock = action.select_one(
        ".sb-sprite-uhr-klein"
    )

    if not clock:
        return {
            "minute": None,
            "added_time": None,
        }

    added_text = clean_text(clock)

    added_time = None

    if added_text and added_text.startswith("+"):
        added_time = added_text[1:]

    style = clock.get("style", "")

    position = re.search(
        r"background-position:\s*(-?\d+)px\s+(-?\d+)px",
        style,
    )

    minute = None

    if position:
        x = abs(int(position.group(1)))
        y = abs(int(position.group(2)))

        sprite_width = 36
        sprite_height = 36
        columns = 10

        column = x // sprite_width
        row = y // sprite_height

        minute = row * columns + column + 1

    return {
        "minute": minute,
        "added_time": added_time,
    }


def parse_event_base(action: Tag) -> dict[str, Any]:
    return {
        "team": (
            "away"
            if "sb-aktion-gast" in action.get("class", [])
            else "home"
        ),
        **parse_event_minute(action),
    }


def parse_goals(soup: BeautifulSoup) -> list[dict[str, Any]]:
    events = []

    container = soup.select_one("#sb-tore")

    if not container:
        return events

    for action in container.select("li"):
        players = action.select("a.wichtig")

        if not players:
            continue

        scorer = players[0]

        assist = players[1] if len(players) > 1 else None

        goal = {
            **parse_event_base(action),
            "player": {
                "id": get_player_id(scorer),
                "name": clean_text(scorer),
                "url": urljoin(
                    BASE_URL,
                    scorer.get("href", ""),
                ),
            },
            "assist": None,
            "description": clean_text(action),
        }

        if assist:
            goal["assist"] = {
                "id": get_player_id(assist),
                "name": clean_text(assist),
                "url": urljoin(
                    BASE_URL,
                    assist.get("href", ""),
                ),
            }

        events.append(goal)

    return events


def parse_substitutions(soup: BeautifulSoup) -> list[dict[str, Any]]:
    events = []

    container = soup.select_one("#sb-wechsel")

    if not container:
        return events

    for action in container.select("li"):
        player_on = action.select_one(
            ".sb-aktion-wechsel-ein .wichtig"
        )

        player_off = action.select_one(
            ".sb-aktion-wechsel-aus .wichtig"
        )

        if not player_on or not player_off:
            continue

        events.append({
            **parse_event_base(action),
            "player_on": {
                "id": get_player_id(player_on),
                "name": clean_text(player_on),
            },
            "player_off": {
                "id": get_player_id(player_off),
                "name": clean_text(player_off),
            },
            "description": clean_text(action),
        })

    return events


def parse_cards(soup: BeautifulSoup) -> list[dict[str, Any]]:
    events = []

    container = soup.select_one("#sb-karten")

    if not container:
        return events

    for action in container.select("li"):
        player = action.select_one(
            ".sb-aktion-aktion .wichtig"
        )

        if not player:
            continue

        if action.select_one(".sb-gelbrot"):
            card_type = "yellow_red"

        elif action.select_one(".sb-rot"):
            card_type = "red"

        elif action.select_one(".sb-gelb"):
            card_type = "yellow"

        else:
            card_type = "unknown"

        events.append({
            **parse_event_base(action),
            "player": {
                "id": get_player_id(player),
                "name": clean_text(player),
            },
            "card": card_type,
            "description": clean_text(action),
        })

    return events


# Lineups

def parse_player_table(
    table: Tag,
    team: str,
    substitute: bool,
) -> list[dict[str, Any]]:
    players = []

    body = table.find("tbody", recursive=False)
    for row in (body or table).find_all("tr", recursive=False):
        cells = row.find_all("td", recursive=False)
        links = row.select('a[href*="/spieler/"]')
        link = next((item for item in links if clean_text(item)), None)
        if not link:
            continue

        number_element = row.select_one(".tm-shirt-number, .rn_nummer")
        position = cells[0].get("title") if cells else None
        if not position and len(cells) > 2:
            position = clean_text(cells[2])
        players.append({
            "id": get_player_id(link),
            "name": link.get("title") or clean_text(link),
            "number": clean_text(number_element),
            "team": team,
            "substitute": substitute,
            "position": position,
        })

    return players


def parse_lineups(
    html: str | None,
    team_ids: list[str],
) -> dict[str, Any]:
    """Parse all lineup fields from the dedicated Transfermarkt lineup page."""
    result = {
        "home": {
            "starting": [],
            "substitutes": [],
            "formation": None,
            "manager": None,
        },
        "away": {
            "starting": [],
            "substitutes": [],
            "formation": None,
            "manager": None,
        },
    }

    if not html:
        return result

    soup = BeautifulSoup(html, "html.parser")

    section_counts = {
        "starting": 0,
        "substitutes": 0,
        "manager": 0,
    }

    for box in soup.select(".box"):
        heading = box.select_one("h2.content-box-headline")
        label = clean_text(heading) if heading else None
        if not label:
            continue

        normalized_label = label.casefold()
        if re.search(r"starting\s+line[- ]?up", normalized_label):
            category = "starting"
        elif "substitut" in normalized_label or "bench" in normalized_label:
            category = "substitutes"
        elif "manager" in normalized_label:
            category = "manager"
        else:
            continue

        team_link = box.select_one('a[href*="/verein/"]')
        team_id = (
            extract_id(team_link.get("href", ""), "verein")
            if team_link
            else None
        )
        section_index = section_counts[category]
        section_counts[category] += 1

        if team_id in team_ids:
            team = "home" if team_ids.index(team_id) == 0 else "away"
        elif section_index < 2:
            team = ("home", "away")[section_index]
        else:
            continue

        formation = re.search(r"\b\d-\d-\d(?:-\d)?\b", label)
        if formation:
            result[team]["formation"] = formation.group()

        if category == "manager":
            manager = box.select_one('a[href*="/trainer/"]')
            result[team]["manager"] = clean_text(manager)
            continue

        table = box.select_one("table.items")
        if table:
            result[team][category] = parse_player_table(
                table,
                team,
                substitute=category == "substitutes",
            )

    return result


# Match statistics

def parse_statistics(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Extract home and away values from the dedicated statistics box."""
    statistics = []
    box = next(
        (box for box in soup.select(".box")
         if clean_text(box.select_one("h2.content-box-headline")) == "Statistics"),
        None,
    )
    if not box:
        return statistics

    for title in box.select(".unterueberschrift"):
        name = clean_text(title)
        section = title.find_next_sibling()
        if not name or not isinstance(section, Tag):
            continue

        if "sb-statistik" in section.get("class", []):
            home = clean_text(section.select_one(
                ".sb-statistik-heim .sb-statistik-zahl"
            ))
            away = clean_text(section.select_one(
                ".sb-statistik-gast .sb-statistik-zahl"
            ))
        elif "sb-st-ballbesitz" in section.get("class", []):
            # Highcharts renders the away label first, then the home label.
            labels = section.select(".highcharts-data-labels tspan")
            home = clean_text(labels[1]) if len(labels) == 2 else None
            away = clean_text(labels[0]) if len(labels) == 2 else None
        else:
            continue

        if home is not None and away is not None:
            statistics.append({
                "name": name,
                "home": home,
                "away": away,
            })

    return statistics


# Match parser

def parse_game(
    game_id: str,
    match_html: str,
    lineup_html: str | None,
    statistics_html: str | None = None,
) -> dict[str, Any]:
    """Build a normalized game record from report and lineup HTML."""
    logger.info("Parsing match: %s", game_id)

    soup = BeautifulSoup(
        match_html,
        "html.parser",
    )
    navigation = soup.select_one("tm-subnavigation")
    if navigation and navigation.get("id") != game_id:
        raise ValueError(f"Match page ID differs from requested ID {game_id}")
    if not soup.select_one(".sb-spieldaten"):
        raise ValueError(f"Match report unavailable or blocked: {game_id}")

    goals = parse_goals(soup)
    substitutions = parse_substitutions(soup)
    cards = parse_cards(soup)

    metadata = parse_metadata(soup)
    team_ids = [team["id"] for team in metadata["teams"] if team.get("id")]
    lineups = parse_lineups(lineup_html, team_ids)
    game = {
        "id": game_id,
        "url": build_game_url(game_id),
        "metadata": metadata,
        "lineups": lineups,
        "events": {
            "goals": goals,
            "substitutions": substitutions,
            "cards": cards,
        },
        "statistics": parse_statistics(
            BeautifulSoup(statistics_html, "html.parser")
            if statistics_html else soup
        ),
    }

    logger.info(
        "Parsed %s | Goals: %s | Substitutions: %s | Cards: %s "
        "| Starting XI: %s/%s",
        game_id,
        len(goals),
        len(substitutions),
        len(cards),
        len(lineups["home"]["starting"]),
        len(lineups["away"]["starting"]),
    )

    if not lineups["home"]["starting"] or not lineups["away"]["starting"]:
        logger.warning("Starting lineup missing for one or both teams: %s", game_id)

    return game





