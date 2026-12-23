"""
Playlist Manager - Vavoo/Geil/Kool multi-source con fallback su indice /live2/index
Generates M3U8 playlists with fallback logic and retry.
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

# Add parent dir to sys.path to resolve data_manager if needed
sys.path.append(os.path.join(os.path.dirname(__file__), ".."))

# Disable SSL warnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- CONSTANTS ---
USER_AGENT = "okhttp/4.11.0"

PING_URLS = [
    "https://www.vavoo.tv/api/app/ping",
    "https://www.vypn.net/api/app/ping",
]

# Lista di fallback per l'API del catalogo classico: (URL, richiede_token)
# Geil non richiede token; Vavoo e Kool sì.
# I mirror vavoo.net e voltop.net sono stati aggiunti come ulteriori tentativi.
CATALOG_URLS = [
    ("https://geil.to/mediahubmx-catalog.json", False),
    ("https://vavoo.to/mediahubmx-catalog.json", True),
    ("https://vavoo.net/mediahubmx-catalog.json", True),
    ("https://voltop.net/mediahubmx-catalog.json", True),
    ("https://kool.to/mediahubmx-catalog.json", True),
]

# Mirror per l'endpoint indice /live2/index (non richiede token)
# Mirror per l'endpoint indice /live2/index (non richiede token)
# Domini allineati a quelli usati dal plugin Enigma2 (PR #74)
VAVOO_INDEX_SITES = [
    "https://vavoo.to",
    "https://vavoo.net",
    "https://voltop.net",
]

GROUPS = ["Italy"]

# Reusable session for connection pooling
_http_session = requests.Session()
_http_session.headers.update({"User-Agent": USER_AGENT})


@dataclass
class Channel:
    """Rappresentazione di un canale IPTV."""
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
        n = re.sub(r"\s+", " ", n).strip()
        return n

    @staticmethod
    def _derive_tvg_id(name: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9]+", "", name).lower()
        return slug or "unknown"


class PlaylistGenerator:
    """Handles fetching channels from Vavoo API and generating M3U8 playlists."""

    def __init__(self):
        self._auth_cache: Dict[str, Any] = {
            "sig": None,
            "timestamp": 0.0,
        }
        self._logos_cache: Optional[Dict[str, str]] = None
        try:
            from src.data_manager import DataManager  # type: ignore
            self.dm = DataManager()
        except Exception:
            self.dm = None

    # ------------------------------------------------------------------
    # AUTH
    # ------------------------------------------------------------------
    def _get_auth_signature(self) -> Optional[str]:
        """Get authentication signature using updated VYPN endpoints."""
        current_timestamp = int(time.time() * 1000)
        unique_id = str(uuid.uuid4())
        data = {
            "token": "",
            "reason": "app-focus",
            "locale": "it",
            "theme": "dark",
            "metadata": {
                "device": {"type": "phone", "uniqueId": unique_id},
                "os": {"name": "android", "version": "14", "abis": ["arm64-v8a"], "host": "android"},
                "app": {"platform": "android"},
                "version": {"package": "net.vypn.app", "binary": "1.4.1", "js": "1.4.1"},
            },
            "appFocusTime": 0,
            "playerActive": False,
            "playDuration": 0,
            "devMode": False,
            "hasAddon": True,
            "castConnected": False,
            "package": "net.vypn.app",
            "version": "1.4.1",
            "process": "app",
            "firstAppStart": current_timestamp - 86400000,
            "lastAppStart": current_timestamp,
            "ipLocation": None,
            "adblockEnabled": True,
            "migrationApplied": False,
            "migrationTargetInstalled": False,
            "proxy": {"supported": ["ss"], "engine": "Mu", "ssVersion": "2022", "enabled": False, "autoServer": True, "id": ""},
            "iap": {"supported": False, "error": ""},
        }
        headers = {
            "user-agent": USER_AGENT,
            "accept": "application/json",
            "content-type": "application/json; charset=utf-8",
            "accept-encoding": "gzip",
        }

        logging.info("Requesting authentication signature...")
        for url in PING_URLS:
            try:
                logging.info("Trying authentication endpoint: %s", url)
                response = _http_session.post(url, json=data, headers=headers, timeout=15)
                response.raise_for_status()
                result = response.json()
                sig = result.get("addonSig") or result.get("mhub")
                if sig:
                    self._auth_cache["sig"] = sig
                    self._auth_cache["timestamp"] = time.time()
                    logging.info("Authentication signature received successfully.")
                    return sig
                logging.warning("No signature returned by %s", url)
            except requests.exceptions.RequestException as e:
                logging.warning("Authentication endpoint failed: %s", e)
            except ValueError as e:
                logging.warning("Invalid authentication response: %s", e)

        logging.error("All authentication endpoints failed.")
        return None

    def get_signature(self, max_age_seconds: int = 3600) -> Optional[str]:
        """Get cached signature or fetch a new one."""
        if self._auth_cache["sig"] and (time.time() - self._auth_cache["timestamp"] < max_age_seconds):
            return self._auth_cache["sig"]
        return self._get_auth_signature()

    # ------------------------------------------------------------------
    # HTTP WITH RETRY/BACKOFF
    # ------------------------------------------------------------------
    def _post_catalog_request(
        self,
        url: str,
        data: Dict[str, Any],
        headers: Dict[str, str],
        max_retries: int = 3,
        initial_delay: int = 5,
    ) -> requests.Response:
        """
        Esegue una richiesta POST al catalogo con retry e backoff esponenziale.
        Solleva l'ultima eccezione se tutti i tentativi falliscono.
        """
        delay = initial_delay
        last_exc: Optional[Exception] = None

        for attempt in range(max_retries):
            try:
                r = _http_session.post(url, json=data, headers=headers, timeout=15, verify=False)
                r.raise_for_status()
                return r
            except Exception as e:
                last_exc = e
                logging.warning("Tentativo %d/%d fallito per %s: %s", attempt + 1, max_retries, url, e)
                if attempt < max_retries - 1:
                    logging.info("Riprovo tra %d secondi...", delay)
                    time.sleep(delay)
                    delay *= 2
                else:
                    logging.error("Tutti i %d tentativi falliti per %s", max_retries, url)

        if last_exc:
            raise last_exc
        raise RuntimeError(f"Richiesta fallita senza eccezione: {url}")

    # ------------------------------------------------------------------
    # FETCH DA CATALOGO CLASSICO
    # ------------------------------------------------------------------
    def _query_catalog(
        self,
        catalog_url: str,
        requires_token: bool,
        group: str,
        search: str = "",
        max_retries: int = 3,
    ) -> List[Dict[str, Any]]:
        sig = None
        if requires_token:
            sig = self.get_signature()
            if not sig:
                logging.warning("Token non disponibile, salto %s per il gruppo %s", catalog_url, group)
                return []

        items_out: List[Dict[str, Any]] = []
        cursor: Any = 0

        while True:
            data = {
                "language": "en",
                "region": "US",
                "catalogId": "iptv",
                "id": "iptv",
                "adult": False,
                "search": search,
                "sort": "name",
                "filter": {"group": group},
                "cursor": cursor,
                "clientVersion": "3.0.2",
            }
            headers = {
                "user-agent": USER_AGENT,
                "accept": "application/json",
                "content-type": "application/json; charset=utf-8",
            }
            if requires_token and sig:
                headers["mediahubmx-signature"] = sig

            try:
                r = self._post_catalog_request(catalog_url, data, headers, max_retries=max_retries)
                res = r.json()
            except Exception as e:
                logging.error("Errore con %s per %s: %s", catalog_url, group, e)
                return items_out

            items = res.get("items", []) or []
            if not items:
                break
            items_out.extend(items)
            cursor = res.get("nextCursor")
            if cursor is None:
                break

        return items_out

    # ------------------------------------------------------------------
    # FETCH DA INDICE /live2/index (FALLBACK FINALE)
    # ------------------------------------------------------------------
    def _fetch_from_vavoo_index(self, group: str) -> List[Dict[str, Any]]:
        """
        Fallback finale: usa l'endpoint indice /live2/index di Vavoo.
        Non richiede token. Restituisce una lista di canali nel formato interno.
        """
        logging.info("Tentativo di fallback con indice /live2/index per il gruppo %s...", group)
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

            # La risposta può essere una lista di canali o un dict con una lista annidata.
            # Adattiamo il parsing in base alla struttura osservata.
            raw_items = data if isinstance(data, list) else data.get("channels") or data.get("items") or []
            if not raw_items:
                logging.warning("Indice %s non ha restituito canali.", url)
                continue

            channels: List[Dict[str, Any]] = []
            for it in raw_items:
                name = it.get("name") or it.get("title")
                stream_url = it.get("url") or it.get("stream")
                if not name or not stream_url:
                    continue
                # L'indice può includere il paese; filtriamo per il gruppo richiesto se presente.
                country = (it.get("country") or "").lower()
                if group.lower() not in ("all", "") and country and country != group.lower():
                    continue

                channels.append({
                    "name": name,
                    "url": stream_url,
                    "group": group,
                    "logo": it.get("logo", ""),
                    "priority": 0,
                })

            if channels:
                logging.info("Indice %s ha fornito %d canali per %s.", url, len(channels), group)
                return channels

        logging.error("Nessun mirror dell'indice /live2/index ha risposto per il gruppo %s.", group)
        return []

    # ------------------------------------------------------------------
    # FETCH ALL (CATALOGO + FALLBACK INDICE)
    # ------------------------------------------------------------------
    def fetch_all_channels(self, target_groups: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        if target_groups is None:
            target_groups = GROUPS

        all_channels: List[Dict[str, Any]] = []
        seen_keys: set = set()

        for group in target_groups:
            logging.info("Fetching group: %s...", group)
            group_channels: List[Dict[str, Any]] = []

            # 1) Prova l'API del catalogo classico (Geil, Vavoo, mirror, Kool)
            for catalog_url, requires_token in CATALOG_URLS:
                logging.info("Tentativo con fonte: %s (token: %s) per gruppo %s", catalog_url, requires_token, group)
                items = self._query_catalog(catalog_url, requires_token, group)
                temp_group_items: List[Dict[str, Any]] = []

                for item in items:
                    url = item.get("url")
                    name = item.get("name")
                    if not url or not name:
                        continue
                    key = (name, url)
                    if key in seen_keys:
                        continue
                    temp_group_items.append({
                        "name": name,
                        "url": url,
                        "group": group,
                        "logo": item.get("logo", ""),
                        "priority": 0,
                    })
                    seen_keys.add(key)

                if temp_group_items:
                    logging.info(" > Trovati %d canali in %s da %s", len(temp_group_items), group, catalog_url)
                    group_channels = temp_group_items
                    break
                else:
                    logging.warning(" > Nessun canale trovato in %s da %s, provo la fonte successiva...", group, catalog_url)

            # 2) Se il catalogo classico ha fallito per tutti, prova l'indice /live2/index
            if not group_channels:
                logging.warning("Catalogo classico fallito per %s. Passo all'indice /live2/index.", group)
                group_channels = self._fetch_from_vavoo_index(group)
                # Aggiorna seen_keys per evitare duplicati
                for ch in group_channels:
                    seen_keys.add((ch["name"], ch["url"]))

            if not group_channels:
                logging.error("Impossibile recuperare i canali per il gruppo %s da tutte le fonti disponibili.", group)
            else:
                all_channels.extend(group_channels)

        # Ricerca mirata RSI (usa la stessa logica di fallback)
        rsi_channels = self.brute_force_search_rsi()
        for rsi_ch in rsi_channels:
            key = (rsi_ch["name"], rsi_ch["url"])
            if key not in seen_keys:
                all_channels.append(rsi_ch)
                seen_keys.add(key)

        return all_channels

    def brute_force_search_rsi(self) -> List[Dict[str, Any]]:
        target_names = ["RSI LA 1", "RSI LA 2", "RSI LA1", "RSI LA2"]
        found: List[Dict[str, Any]] = []
        search_groups = ["Italy", "Germany", "Vavoo", "Switzerland", "Swiss", "Other"]
        search_queries = ["RSI LA", "RSI LA 1", "RSI LA 2", "RSI", "LA 1", "LA 2"]

        logging.info("Attempting targeted search for RSI channels...")
        seen_urls_rsi: set = set()

        for group in search_groups:
            for query in search_queries:
                # Prova prima il catalogo classico
                for catalog_url, requires_token in CATALOG_URLS:
                    items = self._query_catalog(catalog_url, requires_token, group, search=query, max_retries=2)
                    if not items:
                        continue
                    for item in items:
                        name = item.get("name", "") or ""
                        url = item.get("url")
                        if not url or url in seen_urls_rsi:
                            continue
                        if any(tn.upper() in name.upper() for tn in target_names):
                            found.append({
                                "name": name,
                                "url": url,
                                "group": "Switzerland",
                                "logo": item.get("logo", ""),
                                "priority": 100,
                            })
                            seen_urls_rsi.add(url)
                    if found:
                        break
                if found:
                    break
            if found:
                break

        # Se il catalogo classico non ha trovato nulla, prova l'indice
        if not found:
            logging.info("Ricerca RSI: provo con indice /live2/index...")
            idx_channels = self._fetch_from_vavoo_index("all")
            for ch in idx_channels:
                name = ch.get("name", "")
                url = ch.get("url")
                if url and url not in seen_urls_rsi and any(tn.upper() in name.upper() for tn in target_names):
                    found.append(ch)
                    seen_urls_rsi.add(url)

        return found

    # ------------------------------------------------------------------
    # CHANNEL PROCESSING
    # ------------------------------------------------------------------
    def _build_logos_cache(self) -> Dict[str, str]:
        if self._logos_cache is not None:
            return self._logos_cache
        cache: Dict[str, str] = {}
        logos_path = os.path.join(os.path.dirname(__file__), "..", "data", "logos.json")
        if os.path.exists(logos_path):
            try:
                with open(logos_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for k, v in data.items():
                    cache[str(k).upper()] = v
            except Exception as e:
                logging.warning("Failed to load logos cache: %s", e)
        self._logos_cache = cache
        return cache

    def process_channels(self, channels: List[Dict[str, Any]]) -> List[Channel]:
        result: List[Channel] = []
        seen: set = set()
        logos = self._build_logos_cache()
        for ch in channels:
            name = (ch.get("name") or "").strip()
            url = (ch.get("url") or "").strip()
            if not name or not url:
                continue
            key = (name.upper(), url)
            if key in seen:
                continue
            seen.add(key)
            logo = ch.get("logo") or logos.get(name.upper(), "")
            result.append(Channel(
                name=name,
                url=url,
                group=ch.get("group", "Italy"),
                logo=logo,
                priority=int(ch.get("priority", 0) or 0),
            ))
        result.sort(key=lambda c: (-c.priority, c.clean_name.upper()))
        return result

    # ------------------------------------------------------------------
    # M3U GENERATION
    # ------------------------------------------------------------------
    def generate_m3u8(
        self,
        channels: List[Channel],
        output_path: str,
        epg_url: str = "https://raw.githubusercontent.com/mich-de/vavoo-player/master/epg.xml",
    ) -> bool:
        try:
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(f'#EXTM3U x-tvg-url="{epg_url}"\n')
                for ch in channels:
                    f.write("#EXTVLCOPT:http-user-agent=okhttp/4.11.0\n")
                    f.write("#EXTVLCOPT:http-reconnect=true\n")
                    f.write("#EXTVLCOPT:network-caching=3000\n")
                    f.write(
                        f'#EXTINF:-1 tvg-id="{ch.tvg_id}" tvg-name="{ch.clean_name}" '
                        f'tvg-logo="{ch.logo_override or ch.logo}" '
                        f'channel="{ch.tvg_id}" group-title="{ch.group}",{ch.clean_name}\n'
                    )
                    f.write(f"{ch.url}\n")
            logging.info("Successfully wrote playlist to %s", output_path)
            return True
        except Exception as e:
            logging.error("Failed to write playlist: %s", e)
            return False
