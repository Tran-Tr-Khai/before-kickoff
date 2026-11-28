import argparse
import json
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

BASE_URL = "https://tmapi.transfermarkt.technology/game"


def main() -> None:
    parser = argparse.ArgumentParser(description="Tải JSON gốc của một trận.")
    parser.add_argument("game_id")
    args = parser.parse_args()

    if not args.game_id.isascii() or not args.game_id.isdecimal():
        parser.error("game_id phải gồm các chữ số.")

    url = f"{BASE_URL}/{args.game_id}"

    try:
        with urlopen(url, timeout=20) as response:
            if response.status != 200 or response.headers.get("x-amzn-waf-action"):
                raise ValueError(f"Nguồn không trả dữ liệu trận (HTTP {response.status}).")
            raw = response.read()

        payload = json.loads(raw)
        game = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(game, dict) or str(game.get("id")) != args.game_id:
            raise ValueError("JSON không chứa đúng mã trận đã yêu cầu.")

    except (URLError, ValueError, TimeoutError) as error:
        parser.exit(1, f"Tải trận {args.game_id} thất bại: {error}\n")

    destination = Path("output/raw/transfermarkt/games") / f"{args.game_id}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    print(f"Đã lưu: {destination}")


if __name__ == "__main__":
    main()