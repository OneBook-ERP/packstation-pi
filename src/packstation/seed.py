"""Seed the cached item configuration, for demos where the ERP cannot be reached."""

import argparse
import sys
from pathlib import Path

from packstation.config import StationConfig
from packstation.store import ITEM_CONFIG_DEFAULTS, CartonStore
from packstation.weighing import (
    DEFAULT_BOX_HOLD_S,
    DEFAULT_PACK_HOLD_S,
    box_settings_problem,
    settings_problem,
)


def seed_item_config(config: StationConfig, item_config: dict, add: bool = False) -> None:
    """Write the default item, or with add=True another item the operator may switch to.

    The default is listed first; other listed items are kept. Mirrors what a pull from the ERP caches.
    """
    problem = settings_problem(item_config["target_g"], item_config["tolerance_g"])
    if problem:
        raise ValueError(problem)
    problem = box_settings_problem(
        item_config["target_g"], item_config["tolerance_g"],
        *(item_config.get(name, ITEM_CONFIG_DEFAULTS[name])
          for name in ("packing_weight_g", "box_tolerance_g", "pack_hold_s", "box_hold_s")),
    )
    if problem:
        raise ValueError(problem)
    store = CartonStore(config.db_path, station_code=config.station_code)
    default = store.get_item_config()
    if add and default is None:
        raise ValueError("seed the default item first")
    if not add:
        default = item_config
        store.save_item_config(default)
    others = [entry for entry in store.get_item_list()
              if entry["item"] not in (default["item"], item_config["item"])]
    store.save_item_list([default, *others, *([item_config] if add else [])])


def positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be above 0, got {value}")
    return value


def parse_arguments(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="packstation.seed")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "--add", action="store_true",
        help="list this item as one more the operator may switch to (the default stays)",
    )
    parser.add_argument("--code", required=True, help="the item code exactly as in ERPNext")
    parser.add_argument("--item", required=True, help="item name shown on the screen")
    parser.add_argument("--target", type=float, required=True, help="pack target in grams")
    parser.add_argument("--tolerance", type=float, required=True, help="allowed grams either way")
    parser.add_argument("--packs", type=int, required=True, help="packs per carton")
    parser.add_argument(
        "--items-per-pack", type=positive_int, default=1, help="pieces in one pack (default 1)"
    )
    parser.add_argument(
        "--packing-weight", type=int, default=0, help="packing material per carton in grams"
    )
    parser.add_argument(
        "--box-tolerance", type=int, default=0, help="grams either way for the closed box; 0 = off"
    )
    parser.add_argument("--pack-hold", type=int, default=DEFAULT_PACK_HOLD_S,
                        help="seconds a pack must hold")
    parser.add_argument("--box-hold", type=int, default=DEFAULT_BOX_HOLD_S,
                        help="seconds the box must hold")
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
        "packing_weight_g": args.packing_weight,
        "box_tolerance_g": args.box_tolerance,
        "pack_hold_s": args.pack_hold,
        "box_hold_s": args.box_hold,
    }
    try:
        seed_item_config(StationConfig.from_file(args.config), item_config, add=args.add)
    except ValueError as error:
        print(f"packstation.seed: error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    print(
        f"{'Added' if args.add else 'Seeded'} {args.item} ({args.code}): {args.packs} packs of"
        f" {args.target:g} g, {args.items_per_pack} per pack"
    )


if __name__ == "__main__":
    main()
