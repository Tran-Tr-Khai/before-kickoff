import argparse
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from bs4 import BeautifulSoup
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

OUTPUT_ROOT = Path("output/raw/transfermarkt")
MATCH_PATH = re.compile(r"/spielbericht/([0-9]+)/?$")

LEAGUE_SLUGS = {
    "GB1": "premier-league",
    "ES1": "laliga",
    "L1": "bundesliga",
    "IT1": "serie-a",
    "FR1": "ligue-1",
}

LEAGUE_NAMES = {
    "GB1": "Premier League",
    "ES1": "LaLiga",
    "L1": "Bundesliga",
    "IT1": "Serie A",
    "FR1": "Ligue 1",
}


class MatchLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.game_ids: set[str] = set()
        self.link_id: str | None = None
        self.link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return

        attributes = dict(attrs)
        match = MATCH_PATH.search(urlsplit(attributes.get("href") or "").path)
        self.link_id = match.group(1) if match else None
        self.link_text.clear()
        if self.link_id and (attributes.get("title") or "").strip().lower() in {
            "match report", "match preview", "to the preview",
        }:
            self.game_ids.add(self.link_id)

    def handle_data(self, data: str) -> None:
        if self.link_id:
            self.link_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.link_id:
            # Matchday score links show e.g. 3:2 or -:-. Form links show W/D/L.
            label = "".join(self.link_text).strip()
            if re.fullmatch(r"(?:\d+|-)\s*:\s*(?:\d+|-)", label):
                self.game_ids.add(self.link_id)
            self.link_id = None


def download_round_html(
    league_code: str,
    season: int,
    round_number: int,
) -> str:
    """Tải HTML gốc của trang lịch."""
    slug = LEAGUE_SLUGS[league_code]
    url = (
        f"https://www.transfermarkt.com/{slug}/spieltag/wettbewerb/"
        f"{league_code}/saison_id/{season}/spieltag/{round_number}"
    )

    try:
        with urlopen(url, timeout=20) as response:
            if response.headers.get("x-amzn-waf-action", "").lower() == "challenge":
                return download_with_browser(url)
            if response.status != 200:
                raise ValueError(
                    f"Nguồn không trả trang lịch (HTTP {response.status}): {url}"
                )

            html = response.read().decode("utf-8-sig", errors="replace")
    except HTTPError as error:
        raise ValueError(f"Nguồn từ chối yêu cầu (HTTP {error.code}): {url}") from error
    except (URLError, TimeoutError) as error:
        raise ValueError(f"Không đọc được trang lịch {url}: {error}") from error

    if not html.strip():
        raise ValueError(f"Trang lịch trả nội dung rỗng: {url}")

    return html


def download_with_browser(url: str) -> str:
    """Tải trang bằng Chrome khi nguồn yêu cầu trình duyệt."""
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector('a[href*="/spielbericht/"]', timeout=20000)
                return page.content()
            finally:
                browser.close()
    except PlaywrightError as error:
        raise ValueError(
            f"Không tải được trang bằng Chrome: {url}. "
            "Kiểm tra Chrome đã được cài và trang không yêu cầu xác minh thủ công."
        ) from error


def parse_game_ids(html: str, source: str) -> list[str]:
    """Trích ID trận từ nội dung HTML của trang lịch."""
    parser = MatchLinkParser()
    parser.feed(html)
    parser.close()
    if not parser.game_ids:
        raise ValueError(f"Không tìm thấy ID trận nào trên trang lịch: {source}")

    return sorted(parser.game_ids, key=int)


def parse_matches(html: str) -> list[dict]:
    """Đọc đội và ngày thi đấu từ từng trận trên trang vòng đấu."""
    soup = BeautifulSoup(html, "html.parser")
    matches = []
    seen = set()

    for row in soup.select("tr.table-grosse-schrift"):
        result = row.select_one("td.spieltagsansicht-ergebnis a[href]")
        if not result:
            continue
        match = MATCH_PATH.search(urlsplit(result.get("href", "")).path)
        teams = row.select('td.spieltagsansicht-vereinsname.hide-for-small a[title][href*="/verein/"]')
        if not match or len(teams) != 2:
            raise ValueError("Không đọc được ID hoặc tên đội của một trận trên trang.")
        game_id = match.group(1)
        if game_id in seen:
            raise ValueError(f"ID trận bị trùng trong HTML: {game_id}")
        seen.add(game_id)

        date_row = row.find_next_sibling("tr")
        date_link = date_row.select_one('a[href*="/datum/"]') if date_row else None
        date_match = re.search(r"/datum/(\d{4}-\d{2}-\d{2})", date_link["href"]) if date_link else None
        matches.append({
            "id": game_id,
            "home_team": teams[0]["title"],
            "away_team": teams[1]["title"],
            "date": date_match.group(1) if date_match else None,
        })

    if not matches:
        raise ValueError("Không tìm thấy thông tin các trận trên trang vòng đấu.")
    return matches


def write_text_atomically(path: Path, content: str) -> None:
    """Ghi file qua file tạm để tránh để lại nội dung dở dang."""
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Thu thập thông tin các trận trong một vòng Transfermarkt."
    )
    parser.add_argument("league", type=str.upper, choices=LEAGUE_SLUGS)
    parser.add_argument("season", type=int, help="Năm bắt đầu mùa, ví dụ 2026")
    parser.add_argument("round", type=int, help="Số vòng đấu")
    parser.add_argument("--expected", type=int, help="Kiểm tra số trận kỳ vọng")
    parser.add_argument(
        "--html-file",
        type=Path,
        help="Đọc HTML đã lưu bằng trình duyệt thay vì tải trang trực tiếp.",
    )
    return parser


def run_collection(
    league_code: str,
    season: int,
    round_number: int,
    expected: int | None,
    html_file: Path | None,
) -> None:
    """Lưu thông tin các trận của một vòng đấu."""
    if html_file is None:
        html = download_round_html(league_code, season, round_number)
        source = "Transfermarkt"
    else:
        try:
            html = html_file.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as error:
            raise ValueError(f"Không đọc được file HTML {html_file}: {error}") from error
        source = str(html_file)
    game_ids = parse_game_ids(html, source)
    matches = parse_matches(html)
    if set(game_ids) != {match["id"] for match in matches}:
        raise ValueError("ID trận không khớp với danh sách trận trên trang.")

    if expected is not None and len(game_ids) != expected:
        raise ValueError(
            f"Tìm được {len(game_ids)} ID, kỳ vọng {expected}. "
            "Hãy kiểm tra mùa và vòng đấu, hoặc thử lại khi lịch đã cập nhật đầy đủ."
        )

    round_dir = (
        OUTPUT_ROOT
        / league_code
        / str(season)
        / f"round-{round_number:02d}"
    )
    round_dir.mkdir(parents=True, exist_ok=True)

    round_file = round_dir / "round.json"
    round_data = {
        "league": {"code": league_code, "name": LEAGUE_NAMES[league_code]},
        "season": season,
        "round": round_number,
        "matches": matches,
    }
    write_text_atomically(
        round_file, json.dumps(round_data, ensure_ascii=False, indent=2) + "\n"
    )

    print(f"{LEAGUE_NAMES[league_code]}: đã lưu {len(matches)} trận vào {round_file}")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    expected = args.expected

    if args.season <= 0 or args.round <= 0 or (expected is not None and expected <= 0):
        parser.error("Mùa, vòng và số trận kỳ vọng phải là số nguyên dương.")

    try:
        run_collection(
            args.league,
            args.season,
            args.round,
            expected,
            args.html_file,
        )
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
