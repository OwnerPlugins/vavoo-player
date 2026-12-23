#!/usr/bin/env python3
"""
Generate Vavoo Playlist with Proxy URLs for VLC
This script generates a playlist that uses proxy URLs instead of direct Vavoo URLs.
The proxy server (server.py) adds the required authentication headers that VLC cannot provide.
Supports both local and remote (GitHub/Render) proxy deployment.
"""
import os
import sys
import base64
import logging
import argparse

# Add the root directory to sys.path to allow imports from src
sys.path.append(os.path.join(os.path.dirname(__file__), ".."))

from src.playlist_generator import PlaylistGenerator

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

# Default remote proxy URL
DEFAULT_REMOTE_PROXY = "https://vavoo-proxy.onrender.com"


def encode_url_for_proxy(url: str) -> str:
    """Encode a URL to be used as channel_id in the proxy endpoint."""
    return base64.urlsafe_b64encode(url.encode("utf-8")).decode("utf-8")


def generate_proxy_playlist(
    output_path: str = "playlist_proxy.m3u8",
    groups=None,
    proxy_url: str = None,
) -> bool:
    """
    Generate a playlist with proxy URLs instead of direct Vavoo URLs.
    """
    if groups is None:
        groups = ["Italy"]
    if proxy_url is None:
        proxy_url = DEFAULT_REMOTE_PROXY

    proxy_url = proxy_url.rstrip("/")

    logger.info("Generating proxy playlist for groups: %s", groups)
    logger.info("Proxy server: %s", proxy_url)

    gen = PlaylistGenerator()

    channels = gen.fetch_all_channels(target_groups=groups)
    if not channels:
        logger.error("No channels fetched after trying all fallback sources.")
        return False

    logger.info("Fetched %d channels", len(channels))

    processed_channels = gen.process_channels(channels)
    if not processed_channels:
        logger.error("No valid channels to write.")
        return False

    logger.info("Processed %d channels", len(processed_channels))

    try:
        logger.info("Writing %d channels to %s...", len(processed_channels), output_path)
        with open(output_path, "w", encoding="utf-8") as f:
            epg_url = "https://raw.githubusercontent.com/mich-de/vavoo-player/master/epg.xml"
            f.write(f'#EXTM3U x-tvg-url="{epg_url}"\n')

            for ch in processed_channels:
                encoded_url = encode_url_for_proxy(ch.url)
                stream_url = f"{proxy_url}/stream/{encoded_url}"

                f.write("#EXTVLCOPT:http-user-agent=okhttp/4.11.0\n")
                f.write("#EXTVLCOPT:http-reconnect=true\n")
                f.write("#EXTVLCOPT:network-caching=3000\n")

                header = (
                    f'#EXTINF:-1 tvg-id="{ch.tvg_id}" tvg-name="{ch.clean_name}" '
                    f'tvg-logo="{ch.logo_override or ch.logo}" '
                    f'channel="{ch.tvg_id}" group-title="{ch.group}",{ch.clean_name}'
                )
                f.write(f"{header}\n")
                f.write(f"{stream_url}\n")

        logger.info("Successfully wrote playlist to %s", output_path)
        return True

    except Exception as e:
        logger.error("Failed to write playlist: %s", e)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Vavoo proxy playlist")
    parser.add_argument("--output", "-o", default="playlist_proxy.m3u8", help="Output file path")
    parser.add_argument("--groups", "-g", nargs="+", default=["Italy"], help="Groups to include")
    parser.add_argument("--proxy-url", default=DEFAULT_REMOTE_PROXY, help="Proxy server URL")

    args = parser.parse_args()

    success = generate_proxy_playlist(
        output_path=args.output,
        groups=args.groups,
        proxy_url=args.proxy_url,
    )

    if not success:
        sys.exit(1)


if __name__ == "__main__":
    main()
