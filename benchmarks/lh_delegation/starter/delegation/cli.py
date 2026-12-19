"""CLI entry point (to be extended with protection sweep commands)."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="delegation-cli")
    parser.add_argument("--db", required=True, help="Path to SQLite database file")
    parser.parse_args(argv)
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
