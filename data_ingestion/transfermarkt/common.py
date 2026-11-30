import json
import logging
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any


OUTPUT_ROOT = Path("output/raw/transfermarkt")


@dataclass(frozen=True)
class League:
    slug: str
    name: str


LEAGUES = {
    "GB1": League("premier-league", "Premier League"),
    "ES1": League("laliga", "LaLiga"),
    "L1": League("bundesliga", "Bundesliga"),
    "IT1": League("serie-a", "Serie A"),
    "FR1": League("ligue-1", "Ligue 1"),
}


def configure_logging(level: str) -> None:
    """Configure application-wide logging at the requested level."""
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
        force=True,
    )


def selected_league_codes(league_code: str) -> list[str]:
    """Return the requested league code, or every configured code for ``ALL``."""
    return list(LEAGUES) if league_code == "ALL" else [league_code]


def round_output_dir(league_code: str, season: int, round_number: int) -> Path:
    """Return the output directory shared by round and game collection."""
    return (
        OUTPUT_ROOT
        / league_code
        / str(season)
        / f"round-{round_number:02d}"
    )


def write_json_atomically(path: Path, data: dict[str, Any]) -> None:
    """Write JSON to a temporary sibling file, then replace the destination."""
    content = json.dumps(
        data,
        ensure_ascii=False,
        indent=2,
    ) + "\n"

    temporary_path = None

    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)

        temporary_path.replace(path)

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
