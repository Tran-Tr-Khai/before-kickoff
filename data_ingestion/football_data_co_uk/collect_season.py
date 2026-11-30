import argparse
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import urlopen

BASE_URL = "https://www.football-data.co.uk/mmz4281"

SEASONS = {
    "2223": "2022-23",
    "2324": "2023-24",
    "2425": "2024-25",
    "2526": "2025-26",
    "2627": "2026-27",
}

LEAGUES = {
    "E0": ("premier-league", "Premier League"),
    "SP1": ("la-liga", "La Liga"),
    "D1": ("bundesliga", "Bundesliga"),
    "I1": ("serie-a", "Serie A"),
    "F1": ("ligue-1", "Ligue 1"),
}


def download_csv(url: str, destination: Path) -> None:
    """Tải CSV, kiểm tra header rồi thay file đích an toàn."""
    temporary_path = None

    try:
        with urlopen(url, timeout=60) as response:
            header = response.readline()
            if not header.lstrip(b"\xef\xbb\xbf").startswith(b"Div,Date,"):
                raise ValueError(f"Phản hồi không đúng định dạng CSV: {url}")

            with NamedTemporaryFile(
                mode="wb", dir=destination.parent, delete=False
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(header)
                copyfileobj(response, temporary_file)

        temporary_path.replace(destination)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def run_collection(output_dir: Path, refresh_current: bool) -> int:
    """Tải các CSV còn thiếu cho mọi mùa và giải đã cấu hình.

    File đã tồn tại được bỏ qua, trừ CSV của mùa mới nhất khi
    ``refresh_current`` là ``True``.

    Args:
        output_dir: Thư mục gốc để lưu dữ liệu thô.
        refresh_current: Tải lại CSV của mùa mới nhất.

    Returns:
        ``0`` nếu mọi lượt tải thành công; ``1`` nếu có ít nhất một lượt lỗi.
    """
    failed = 0
    current_source_season = next(reversed(SEASONS))

    for source_season, season_label in SEASONS.items():
        season_dir = output_dir / "football_data_co_uk" / f"season={season_label}"
        season_dir.mkdir(parents=True, exist_ok=True)
        refresh = refresh_current and source_season == current_source_season

        for code, (league_slug, league_name) in LEAGUES.items():
            destination = season_dir / f"{league_slug}_{code}.csv"

            if destination.is_file() and not refresh:
                print(f"[Đã có] {destination}")
                continue

            url = f"{BASE_URL}/{source_season}/{code}.csv"

            try:
                download_csv(url, destination)
            except (URLError, OSError, ValueError) as error:
                failed += 1
                print(f"[Lỗi] {season_label} · {league_name} · {error}")
                continue

            print(f"[Đã tải] {season_label} · {league_name} → {destination}")

    return 1 if failed else 0


def main() -> int:
    """Parse command-line arguments and run the season collection."""
    parser = argparse.ArgumentParser(
        description="Tải CSV gốc của 5 giải bóng đá trong 5 mùa."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("output/raw"),
        help="Thư mục gốc để lưu dữ liệu thô.",
    )
    parser.add_argument(
        "--refresh-current",
        action="store_true",
        help="Tải lại CSV của mùa 2026-27.",
    )
    args = parser.parse_args()

    return run_collection(args.out, args.refresh_current)


if __name__ == "__main__":
    raise SystemExit(main())
