"""Source-tree wrapper for the installed replay CLI."""

import argparse

from agent.cli import main


def run():
    wrapper = argparse.ArgumentParser(add_help=False)
    wrapper.add_argument("--db", required=True)
    args, rest = wrapper.parse_known_args()
    return main(["--db", args.db, "replay-iridia", *rest])


if __name__ == "__main__":
    raise SystemExit(run())
