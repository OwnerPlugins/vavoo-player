#!/usr/bin/env python3
import os
import sys
import base64
import logging
import argparse

sys.path.append(os.path.join(os.path.dirname(__file__), ".."))
from src.playlist_generator import PlaylistGenerator

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

DEFAULT_REMOTE_PROXY = "https://vavoo-proxy.onrender.com"


def encode_url_for_proxy(url: str) -> str:
    return base64.urlsafe_b64encode(url.encode("utf-8")).decode("utf-8")


def generate_proxy_playlist(output_path="playlist_proxy.m3u8", groups=None, proxy_url=None) -> bool:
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
    processed = gen.process_channels(channels)
    if not processed:
        logger.error("No valid channels to write.")
        return False

    logger.info("Processed %d channels", len(processed))
    try:
        with open(output_path, "w", encoding="utf-8") as f:
            epg_url = "https://raw.githubusercontent.com/mich-de/vavoo-player/master/epg.xml"
            f.write(f'#EXTM3U x-tvg-url="{epg_url}"\n')
            for ch in processed:
                encoded = encode_url_for_proxy(ch.url)
                stream_url = f"{proxy_url}/stream/{encoded}"
                f.write("#EXTVLCOPT:http-user-agent=okhttp/4.11.0\n")
                f.write("#EXTVLCOPT:http-reconnect=true\n")
                f.write("#EXTVLCOPT:network-caching=3000\n")
                f.write(
                    f'#EXTINF:-1 tvg-id="{ch.tvg_id}" tvg-name="{ch.clean_name}" '
                    f'tvg-logo="{ch.logo_override or ch.logo}" '
                    f'channel="{ch.tvg_id}" group-title="{ch.group}",{ch.clean_name}\n'
                )
                f.write(f"{stream_url}\n")
        logger.info("Successfully wrote playlist to %s", output_path)
        return True
    except Exception as e:
        logger.error("Failed to write playlist: %s", e)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Vavoo proxy playlist")
    parser.add_argument("--output", "-o", default="playlist_proxy.m3u8")
    parser.add_argument("--groups", "-g", nargs="+", default=["Italy"])
    parser.add_argument("--proxy-url", default=DEFAULT_REMOTE_PROXY)
    args = parser.parse_args()
    if not generate_proxy_playlist(args.output, args.groups, args.proxy_url):
        sys.exit(1)


if __name__ == "__main__":
    main()
