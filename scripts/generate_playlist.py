#!/usr/bin/env python3
"""
Genera una playlist M3U8 standard (senza proxy) usando PlaylistGenerator.
"""
import os
import sys
import argparse
import logging

sys.path.append(os.path.join(os.path.dirname(__file__), ".."))
from src.playlist_generator import PlaylistGenerator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(description="Generate Vavoo M3U8 playlist")
    parser.add_argument("--output", "-o", default="playlist.m3u8", help="Output M3U8 file")
    parser.add_argument("--epg-output", default="epg.xml", help="EPG output file (ignored, placeholder)")
    parser.add_argument("--groups", "-g", nargs="+", default=["Italy"], help="Groups to include")
    args = parser.parse_args()

    logger.info("Starting playlist generation for groups: %s", args.groups)

    gen = PlaylistGenerator()
    channels = gen.fetch_all_channels(target_groups=args.groups)
    if not channels:
        logger.error("No channels fetched.")
        sys.exit(1)

    processed = gen.process_channels(channels, groups=args.groups)
    if not processed:
        logger.error("No valid channels after processing.")
        sys.exit(1)

    # Firma corretta: (channels, output_path, groups=...)
    if not gen.generate_m3u8(processed, args.output, groups=args.groups):
        logger.error("Failed to write playlist.")
        sys.exit(1)

    logger.info("Done. Playlist: %s", args.output)


if __name__ == "__main__":
    main()
