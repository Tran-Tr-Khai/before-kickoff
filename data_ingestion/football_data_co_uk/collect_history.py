import argparse
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import urlopen

BASE_URL = "https://www.football-data.co.uk/mmz4281"

SEASONS = ("2223", "2324", "2425", "2526", "2627")

LEAGUE_CODES = {
    "E0": "Premier League",
    "SP1": "La Liga",
    "D1": "Bundesliga",
    "I1": "Serie A",
    "F1": "Ligue 1"
}


def download_csv(url: str, destination: Path) -> None:
    """Tải CSV, kiểm tra header rồi thay file đích theo cách an toàn.

    File được tải vào file tạm cùng thư mục và chỉ thay file đích sau khi
    tải xong. Lỗi mạng, lỗi ghi file hoặc header không hợp lệ được đẩy lên
    cho hàm gọi xử lý.

    Args:
        url: Địa chỉ CSV cần tải.
        destination: Đường dẫn file đích; thư mục cha phải tồn tại.
    """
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
        output_dir: Thư mục gốc để lưu các thư mục theo mã mùa.
        refresh_current: Tải lại CSV của mùa mới nhất dù file đã tồn tại.

    Returns:
        ``0`` nếu mọi lượt tải thành công; ``1`` nếu có ít nhất một lượt lỗi.
    """
    failed = 0

    for season in SEASONS:
        season_dir = output_dir / season
        season_dir.mkdir(parents=True, exist_ok=True)
        refresh = refresh_current and season == SEASONS[-1]

        for code, league in LEAGUE_CODES.items():
            destination = season_dir / f"{code}.csv"

            if destination.is_file() and not refresh:
                print(f"[Đã có] {destination}")
                continue

            url = f"{BASE_URL}/{season}/{code}.csv"

            try:
                download_csv(url, destination)
            except (URLError, OSError, ValueError) as error:
                failed += 1
                print(f"[Lỗi] {season} · {league} · {error}")
                continue

            print(f"[Đã tải] {season} · {league} → {destination}")

    return 1 if failed else 0


def main() -> int:
    """Đọc tham số dòng lệnh và chạy quy trình tải dữ liệu."""
    parser = argparse.ArgumentParser(
        description="Tải CSV gốc của 5 giải bóng đá trong 5 mùa."
    )
    parser.add_argument("--out", type=Path, default=Path("output/raw"))
    parser.add_argument(
        "--refresh-current",
        action="store_true",
        help="Tải lại CSV của mùa 2026/27.",
    )
    args = parser.parse_args()

    return run_collection(args.out, args.refresh_current)


if __name__ == "__main__":
    raise SystemExit(main())
