"""
Playlist Manager - Vavoo/Geil/Kool con fallback su indice /live2/index.
Circuit breaker per fonte + ricerca RSI locale (no rete extra).
"""
from __future__ import annotations

import os
import sys
import time
import uuid
import json
import re
import logging
from dataclasses import dataclass
from typing import List, Optional, Dict, Any

import requests
import urllib3

sys.path.append(os.path.join(os.path.dirname(__file__), ".."))
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

USER_AGENT = "okhttp/4.11.0"

PING_URLS = [
    "https://www.vavoo.tv/api/app/ping",
    "https://www.vypn.net/api/app/ping",
]

# (URL, requires_token)
CATALOG_URLS = [
    ("https://geil.to/mediahubmx-catalog.json", False),
    ("https://vavoo.to/mediahubmx-catalog.json", True),
    ("https://vavoo.net/mediahubmx-catalog.json", True),
    ("https://voltop.net/mediahubmx-catalog.json", True),
    ("https://kool.to/mediahubmx-catalog.json", True),
]

VAVOO_INDEX_SITES = [
    "https://vavoo.to",
    "https://vavoo.net",
    "https://voltop.net",
]

GROUPS = ["Italy"]

_http_session = requests.Session()
_http_session.headers.update({"User-Agent": USER_AGENT})


@dataclass
class Channel:
    name: str
    url: str
    group: str = "Italy"
    logo: str = ""
    logo_override: str = ""
    tvg_id: str = ""
    clean_name: str = ""
    priority: int = 0

    def __post_init__(self):
        if not self.clean_name:
            self.clean_name = self._normalize(self.name)
        if not self.tvg_id:
            self.tvg_id = self._derive_tvg_id(self.name)

    @staticmethod
    def _normalize(name: str) -> str:
        n = name.strip()
        n = re.sub(r"\s*\((?:[^)]*(?:HD|SD|FHD|UHD|Backup|ALT)[^)]*)\)\s*", " ", n, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", n).strip()

    @staticmethod
    def _derive_tvg_id(name: str) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "", name).lower() or "unknown"


class PlaylistGenerator:
    def __init__(self):
        self._auth_cache: Dict[str, Any] = {"sig": None, "timestamp": 0.0}
        self._logos_cache: Optional[Dict[str, str]] = None
        self._dead_catalog_urls: set = set()
        self._cached_channels: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # AUTH
    # ------------------------------------------------------------------
    def _get_auth_signature(self) -> Optional[str]:
        current_timestamp = int(time.time() * 1000)
        unique_id = str(uuid.uuid4())
        data = {
            "token": "", "reason": "app-focus", "locale": "it", "theme": "dark",
            "metadata": {
                "device": {"type": "phone", "uniqueId": unique_id},
                "os": {"name": "android", "version": "14", "abis": ["arm64-v8a"], "host": "android"},
                "app": {"platform": "android"},
                "version": {"package": "net.vypn.app", "binary": "1.4.1", "js": "1.4.1"},
            },
            "appFocusTime": 0, "playerActive": False, "playDuration": 0,
            "devMode": False, "hasAddon": True, "castConnected": False,
            "package": "net.vypn.app", "version": "1.4.1", "process": "app",
            "firstAppStart": current_timestamp - 86400000,
            "lastAppStart": current_timestamp, "ipLocation": None,
            "adblockEnabled": True, "migrationApplied": False,
            "migrationTargetInstalled": False,
            "proxy": {"supported": ["ss"], "engine": "Mu", "ssVersion": "2022",
                      "enabled": False, "autoServer": True, "id": ""},
            "iap": {"supported": False, "error": ""},
        }
        headers = {
            "user-agent": USER_AGENT, "accept": "application/json",
            "content-type": "application/json; charset=utf-8",
            "accept-encoding": "gzip",
        }
        logging.info("Requesting authentication signature...")
        for url in PING_URLS:
            try:
                logging.info("Trying authentication endpoint: %s", url)
                r = _http_session.post(url, json=data, headers=headers, timeout=15)
                r.raise_for_status()
                result = r.json()
                sig = result.get("addonSig") or result.get("mhub")
                if sig:
                    self._auth_cache["sig"] = sig
                    self._auth_cache["timestamp"] = time.time()
                    logging.info("Authentication signature received successfully.")
                    return sig
            except Exception as e:
                logging.warning("Auth endpoint failed: %s", e)
        logging.error("All authentication endpoints failed.")
        return None

    def get_signature(self, max_age_seconds: int = 3600) -> Optional[str]:
        if self._auth_cache["sig"] and (time.time() - self._auth_cache["timestamp"] < max_age_seconds):
            return self._auth_cache["sig"]
        return self._get_auth_signature()

    # ------------------------------------------------------------------
    # HTTP POST CON RETRY CORTO
    # ------------------------------------------------------------------
    def _post_catalog_request(self, url, data, headers, max_retries=2, initial_delay=2):
        delay = initial_delay
        last_exc = None
        for attempt in range(max_retries):
            try:
                r = _http_session.post(url, json=data, headers=headers, timeout=15, verify=False)
                r.raise_for_status()
                return r
            except Exception as e:
                last_exc = e
                logging.warning("Tentativo %d/%d fallito per %s: %s", attempt + 1, max_retries, url, e)
                if attempt < max_retries - 1:
                    time.sleep(delay)
                    delay *= 2
        if last_exc:
            raise last_exc
        raise RuntimeError(f"Richiesta fallita: {url}")

    # ------------------------------------------------------------------
    # QUERY CATALOGO (con circuit breaker)
    # ------------------------------------------------------------------
    def _query_catalog(self, catalog_url, requires_token, group, search="", max_retries=2):
        if catalog_url in self._dead_catalog_urls:
            logging.info("Fonte %s marcata come morta, salto.", catalog_url)
            return []

        sig = None
        if requires_token:
            sig = self.get_signature()
            if not sig:
                return []

        items_out = []
        cursor: Any = 0
        try:
            while True:
                data = {
                    "language": "en", "region": "US", "catalogId": "iptv", "id": "iptv",
                    "adult": False, "search": search, "sort": "name",
                    "filter": {"group": group}, "cursor": cursor, "clientVersion": "3.0.2",
                }
                headers = {
                    "user-agent": USER_AGENT, "accept": "application/json",
                    "content-type": "application/json; charset=utf-8",
                }
                if requires_token and sig:
                    headers["mediahubmx-signature"] = sig

                r = self._post_catalog_request(catalog_url, data, headers, max_retries=max_retries)
                res = r.json()
                items = res.get("items", []) or []
                if not items:
                    break
                items_out.extend(items)
                cursor = res.get("nextCursor")
                if cursor is None:
                    break
        except Exception as e:
            logging.error("Fonte %s morta: %s. La marco per non ritentarla.", catalog_url, e)
            self._dead_catalog_urls.add(catalog_url)
            return []

        return items_out

    # ------------------------------------------------------------------
    # FALLBACK INDICE
    # ------------------------------------------------------------------
    def _fetch_from_vavoo_index(self, group: str) -> List[Dict[str, Any]]:
        logging.info("Fallback indice /live2/index per %s...", group)
        params = {"countries": "all", "output": "json"}
        for base in VAVOO_INDEX_SITES:
            url = f"{base}/live2/index"
            try:
                r = _http_session.get(url, params=params, timeout=20, verify=False)
                r.raise_for_status()
                data = r.json()
            except Exception as e:
                logging.warning("Indice %s fallito: %s", url, e)
                continue

            raw_items = data if isinstance(data, list) else (
                data.get("channels") or data.get("items") or []
            )
            if not raw_items:
                continue

            channels = []
            for it in raw_items:
                name = it.get("name") or it.get("title")
                stream_url = it.get("url") or it.get("stream")
                if not name or not stream_url:
                    continue
                country = (it.get("country") or "").lower()
                if group.lower() not in ("all", "") and country and country != group.lower():
                    continue
                channels.append({
                    "name": name, "url": stream_url, "group": group,
                    "logo": it.get("logo", ""), "priority": 0,
                })

            if channels:
                logging.info("Indice %s: %d canali per %s.", url, len(channels), group)
                return channels

        logging.error("Nessun mirror indice risponde per %s.", group)
        return []

    # ------------------------------------------------------------------
    # FETCH ALL
    # ------------------------------------------------------------------
    def fetch_all_channels(self, target_groups: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        if target_groups is None:
            target_groups = GROUPS

        all_channels: List[Dict[str, Any]] = []
        seen_keys: set = set()

        for group in target_groups:
            logging.info("Fetching group: %s...", group)
            group_channels: List[Dict[str, Any]] = []

            for catalog_url, requires_token in CATALOG_URLS:
                logging.info("Fonte: %s (token=%s) per %s", catalog_url, requires_token, group)
                items = self._query_catalog(catalog_url, requires_token, group)
                temp = []
                for item in items:
                    url, name = item.get("url"), item.get("name")
                    if not url or not name:
                        continue
                    key = (name, url)
                    if key in seen_keys:
                        continue
                    temp.append({
                        "name": name, "url": url, "group": group,
                        "logo": item.get("logo", ""), "priority": 0,
                    })
                    seen_keys.add(key)

                if temp:
                    logging.info(" > %d canali da %s", len(temp), catalog_url)
                    group_channels = temp
                    break
                logging.warning(" > 0 canali da %s", catalog_url)

            if not group_channels:
                logging.warning("Catalogo morto per %s, uso indice.", group)
                group_channels = self._fetch_from_vavoo_index(group)
                for ch in group_channels:
                    seen_keys.add((ch["name"], ch["url"]))

            if not group_channels:
                logging.error("Nessun canale per %s.", group)
            else:
                all_channels.extend(group_channels)

        self._cached_channels = list(all_channels)

        rsi_channels = self.brute_force_search_rsi()
        for rsi_ch in rsi_channels:
            key = (rsi_ch["name"], rsi_ch["url"])
            if key not in seen_keys:
                all_channels.append(rsi_ch)
                seen_keys.add(key)

        return all_channels

    # ------------------------------------------------------------------
    # RSI: PRIMA LOCALE, POI RETE (solo fonti vive)
    # ------------------------------------------------------------------
    def brute_force_search_rsi(self) -> List[Dict[str, Any]]:
        target_names = ["RSI LA 1", "RSI LA 2", "RSI LA1", "RSI LA2"]
        found: List[Dict[str, Any]] = []
        seen_urls_rsi: set = set()

        logging.info("Ricerca RSI locale su %d canali in cache...", len(self._cached_channels))
        for ch in self._cached_channels:
            name = ch.get("name", "") or ""
            url = ch.get("url")
            if url and url not in seen_urls_rsi and any(tn.upper() in name.upper() for tn in target_names):
                found.append({
                    "name": name, "url": url, "group": "Switzerland",
                    "logo": ch.get("logo", ""), "priority": 100,
                })
                seen_urls_rsi.add(url)

        if found:
            logging.info("RSI trovati localmente: %d canali.", len(found))
            return found

        logging.info("RSI non trovati in cache, provo via indice...")
        idx_channels = self._fetch_from_vavoo_index("all")
        for ch in idx_channels:
            name = ch.get("name", "") or ""
            url = ch.get("url")
            if url and url not in seen_urls_rsi and any(tn.upper() in name.upper() for tn in target_names):
                found.append(ch)
                seen_urls_rsi.add(url)

        logging.info("RSI trovati via indice: %d canali.", len(found))
        return found

    # ------------------------------------------------------------------
    # PROCESS + M3U (con filtro groups)
    # ------------------------------------------------------------------
    def _build_logos_cache(self) -> Dict[str, str]:
        if self._logos_cache is not None:
            return self._logos_cache
        cache = {}
        logos_path = os.path.join(os.path.dirname(__file__), "..", "data", "logos.json")
        if os.path.exists(logos_path):
            try:
                with open(logos_path, "r", encoding="utf-8") as f:
                    for k, v in json.load(f).items():
                        cache[str(k).upper()] = v
            except Exception as e:
                logging.warning("logos.json non caricato: %s", e)
        self._logos_cache = cache
        return cache

    def process_channels(self, channels: List[Dict[str, Any]], groups: Optional[List[str]] = None) -> List[Channel]:
        result, seen = [], set()
        logos = self._build_logos_cache()
        allowed = set(g.lower() for g in groups) if groups else None

        for ch in channels:
            name = (ch.get("name") or "").strip()
            url = (ch.get("url") or "").strip()
            if not name or not url:
                continue
            if allowed and (ch.get("group") or "").lower() not in allowed:
                continue
            key = (name.upper(), url)
            if key in seen:
                continue
            seen.add(key)
            logo = ch.get("logo") or logos.get(name.upper(), "")
            result.append(Channel(
                name=name, url=url, group=ch.get("group", "Italy"),
                logo=logo, priority=int(ch.get("priority", 0) or 0),
            ))
        result.sort(key=lambda c: (-c.priority, c.clean_name.upper()))
        return result

    def generate_m3u8(self, channels: List[Channel], output_path: str,
                      groups: Optional[List[str]] = None,
                      epg_url: str = "https://raw.githubusercontent.com/mich-de/vavoo-player/master/epg.xml") -> bool:
        """
        Scrive la playlist M3U8.
        `groups` è opzionale: se fornito, filtra i canali per gruppo.
        """
        filtered = channels
        if groups:
            allowed = set(g.lower() for g in groups)
            filtered = [c for c in channels if c.group.lower() in allowed]

        try:
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(f'#EXTM3U x-tvg-url="{epg_url}"\n')
                for ch in filtered:
                    f.write("#EXTVLCOPT:http-user-agent=okhttp/4.11.0\n")
                    f.write("#EXTVLCOPT:http-reconnect=true\n")
                    f.write("#EXTVLCOPT:network-caching=3000\n")
                    f.write(
                        f'#EXTINF:-1 tvg-id="{ch.tvg_id}" tvg-name="{ch.clean_name}" '
                        f'tvg-logo="{ch.logo_override or ch.logo}" '
                        f'channel="{ch.tvg_id}" group-title="{ch.group}",{ch.clean_name}\n'
                    )
                    f.write(f"{ch.url}\n")
            logging.info("Playlist scritta in %s (%d canali)", output_path, len(filtered))
            return True
        except Exception as e:
            logging.error("Errore scrittura playlist: %s", e)
            return False

# ------------------------------------------------------------------
# EPG mapping (channel name -> EPG ID). Populate if you want to filter
# the merged EPG to specific channels. Left empty for now.
# ------------------------------------------------------------------
EPG_MAP: Dict[str, str] = {}
