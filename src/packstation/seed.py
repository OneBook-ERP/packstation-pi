"""Seed the cached item configuration, for demos where the ERP cannot be reached."""

import argparse
from pathlib import Path

from packstation.config import StationConfig
from packstation.store import CartonStore


def seed_item_config(config: StationConfig, item_config: dict) -> None:
    """Write the item configuration into the station's database."""
    CartonStore(config.db_path, station_code=config.station_code).save_item_config(item_config)


def positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be above 0, got {value}")
    return value


def parse_arguments(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="packstation.seed")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--code", required=True, help="the item code exactly as in ERPNext")
    parser.add_argument("--item", required=True, help="item name shown on the screen")
    parser.add_argument("--target", type=float, required=True, help="pack target in grams")
    parser.add_argument("--tolerance", type=float, required=True, help="allowed grams either way")
    parser.add_argument("--packs", type=int, required=True, help="packs per carton")
    parser.add_argument(
        "--items-per-pack", type=positive_int, default=1, help="pieces in one pack (default 1)"
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> None:
    args = parse_arguments(arguments)
    item_config = {
        "item": args.code,
        "item_name": args.item,
        "target_g": args.target,
        "tolerance_g": args.tolerance,
        "packs_per_carton": args.packs,
        "items_per_pack": args.items_per_pack,
    }
    seed_item_config(StationConfig.from_file(args.config), item_config)
    print(
        f"Seeded {args.item} ({args.code}): {args.packs} packs of {args.target:g} g,"
        f" {args.items_per_pack} per pack"
    )


if __name__ == "__main__":
    main()
