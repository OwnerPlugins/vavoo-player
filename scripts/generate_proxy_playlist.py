#!/usr/bin/env python3
"""
Generate Vavoo Playlist with Proxy URLs for VLC.
"""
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
        logger.error("No channels fetched.")
        return False

    logger.info("Fetched %d channels", len(channels))

    try:
        with open(output_path, "w", encoding="utf-8") as f:
            epg_url = "https://raw.githubusercontent.com/mich-de/vavoo-player/master/epg.xml"
            f.write(f'#EXTM3U x-tvg-url="{epg_url}"\n')

            for ch in channels:
                encoded_url = encode_url_for_proxy(ch["url"])
                stream_url = f"{proxy_url}/stream/{encoded_url}"

                ch_group = ch.get("group") or "Italy"
                ch_name = ch.get("clean_name") or ch.get("name", "")
                ch_tvg_id = ch.get("tvg_id", "")
                ch_logo = ch.get("logo", "")

                f.write("#EXTVLCOPT:http-user-agent=okhttp/4.11.0\n")
                f.write("#EXTVLCOPT:http-reconnect=true\n")
                f.write("#EXTVLCOPT:network-caching=3000\n")

                header = (
                    f'#EXTINF:-1 tvg-id="{ch_tvg_id}" '
                    f'tvg-name="{ch_name}" '
                    f'tvg-logo="{ch_logo}" '
                    f'channel="{ch_tvg_id}" '
                    f'group-title="{ch_group}",'
                    f'{ch_name}'
                )
                f.write(f"{header}\n")
                f.write(f"{stream_url}\n")

        logger.info("Successfully wrote playlist to %s", output_path)
        return True

    except Exception as e:
        logger.error("Failed to write playlist: %s", e)
        return False


def main():
    parser = argparse.ArgumentParser(description="Generate Vavoo proxy playlist")
    parser.add_argument("--output", "-o", default="playlist_proxy.m3u8")
    parser.add_argument("--groups", "-g", nargs="+", default=["Italy"])
    parser.add_argument("--proxy-url", default=DEFAULT_REMOTE_PROXY)
    args = parser.parse_args()

    if not generate_proxy_playlist(args.output, args.groups, args.proxy_url):
        sys.exit(1)


if __name__ == "__main__":
    main()
