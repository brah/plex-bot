"""A local copy of the Plex library's metadata, refreshed from Tautulli in the background and saved
under cache/. Title autocomplete, /plex random and /plex recommend read from it."""

import asyncio
import contextlib
import json
import logging
import random
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from plexbot.tautulli_wrapper import TMDB, Tautulli
from plexbot.ui.format import plural
from plexbot.utilities import write_safely

logger = logging.getLogger("plexbot.media_cache")

_RETRY_UNREADABLE = 24 * 3600  # seconds before a title Tautulli couldn't describe is retried
_RETRY_FAILED = 300  # seconds after a failed update before reads start another (Refresh now still can)


class _VersionedItems(dict):
    """A dict that bumps `version` whenever mutated in place, so derived indexes never go stale."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.version = 0

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.version += 1

    def __delitem__(self, key):
        super().__delitem__(key)
        self.version += 1

    def clear(self):
        super().clear()
        self.version += 1

    def pop(self, *args):
        value = super().pop(*args)
        self.version += 1
        return value

    def popitem(self):
        pair = super().popitem()
        self.version += 1
        return pair

    def setdefault(self, key, default=None):
        existed = key in self
        value = super().setdefault(key, default)
        if not existed:
            self.version += 1
        return value

    def update(self, *args, **kwargs):
        super().update(*args, **kwargs)
        self.version += 1


@dataclass
class _CacheIndex:
    version: int
    # Pre-sorted by title_lower: [(title_lower, media_type_lower, item), ...]
    sorted_items: List[Tuple[str, str, Dict]]
    # (media_type, tmdb_id) -> item (first entry wins if duplicated across libraries)
    by_tmdb: Dict[Tuple[str, int], Dict]
    # Memoized genre frequency lists per frozenset of media types
    genres_by_types: Dict[FrozenSet[str], List[str]]


class MediaCache:
    """Centralized cache of Plex media metadata for autocomplete, random picks and recommendations."""

    def __init__(
        self,
        tautulli_client,
        cache_file_path: str = "cache/media_cache.json",
        update_interval: int = 3600,
    ):
        self.tautulli = tautulli_client
        self.update_interval = update_interval
        self.cache_file_path = Path(cache_file_path)
        self._media_items = _VersionedItems()
        self._index_cache: Optional[_CacheIndex] = None
        self.last_updated: Optional[datetime] = None
        self.cache_lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(10)  # Limit concurrent API requests
        self._refresh: Optional[asyncio.Task] = None  # a background update_cache, while it runs
        self._updating: Optional[asyncio.Task] = None  # whichever task is inside update_cache
        self._closed = False  # set by close(): no update starts once the bot is shutting down
        # rating key -> when Tautulli last refused to describe it (removed from Plex, still listed)
        self._unreadable: Dict[str, float] = {}
        self._failed_at: Optional[float] = None  # time.monotonic() of the last failed update

    @property
    def media_items(self) -> Dict[str, Dict]:
        return self._media_items

    @media_items.setter
    def media_items(self, items: Dict[str, Dict]) -> None:
        next_version = self._media_items.version + 1
        wrapped = _VersionedItems(items)
        wrapped.version = next_version
        self._media_items = wrapped
        self._index_cache = None

    def _index(self) -> _CacheIndex:
        version = self._media_items.version
        if self._index_cache is not None and self._index_cache.version == version:
            return self._index_cache
        entries = [
            (
                (item.get("title") or "").lower(),
                (item.get("media_type") or "unknown").lower(),
                item,
            )
            for item in self._media_items.values()
        ]
        entries.sort(key=lambda row: row[0])
        by_tmdb: Dict[Tuple[str, int], Dict] = {}
        for item in self._media_items.values():
            media_type = item.get("media_type")
            tmdb_id = item.get("tmdb_id")
            if media_type and tmdb_id is not None:
                by_tmdb[(media_type, tmdb_id)] = item
        self._index_cache = _CacheIndex(version, entries, by_tmdb, {})
        return self._index_cache

    async def initialize(self) -> None:
        """Initialize the cache by loading from disk and updating if needed."""
        self.cache_file_path.parent.mkdir(parents=True, exist_ok=True)
        await self.load_cache_from_disk()

        if self.media_items:
            logger.info(f"Media cache loaded with {len(self.media_items)} items")
            if any("tmdb_id" not in item for item in self.media_items.values()):
                # Cached titles keep their metadata between updates, so only a full one adds the ids.
                logger.info("Reading every title again once, to add TMDB ids")
                self._refresh = asyncio.create_task(self.update_cache(full=True))
        else:
            # A first fill reads the whole library (minutes on a big one): don't hold up Discord login.
            logger.info("Cache is empty, filling it in the background")
            self._refresh = asyncio.create_task(self.update_cache())

    def is_cache_valid(self) -> bool:
        """Check if the cache is still valid based on the update interval and content."""
        if not self.media_items or not self.last_updated:
            return False
        elapsed = (datetime.now() - self.last_updated).total_seconds()
        return elapsed < self.update_interval

    async def ensure_cache_valid(self) -> None:
        """Refresh a stale cache. Callers only wait when there's nothing to serve yet."""
        if self.is_cache_valid() or self._recently_failed():
            return
        if not self.media_items:
            await self.update_cache()
        else:
            self._refresh_in_background()

    def _recently_failed(self) -> bool:
        """An update failed moments ago, so keystrokes and commands don't each start another."""
        return self._failed_at is not None and time.monotonic() - self._failed_at < _RETRY_FAILED

    def _refresh_in_background(self) -> None:
        """Start update_cache without waiting for it, unless one is running or just failed."""
        if (self._refresh is None or self._refresh.done()) and not self._recently_failed():
            self._refresh = asyncio.create_task(self.update_cache())

    async def wait_for_refresh(self) -> None:
        """Wait for a background refresh under way (like the startup fill), if there is one."""
        if self._refresh is not None and not self._refresh.done():
            await asyncio.wait({self._refresh})

    async def close(self) -> None:
        """Stop any update so it doesn't outlive the Tautulli session it uses."""
        self._closed = True
        for task in {self._refresh, self._updating}:
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def update_cache(self, full: bool = False, rebuild: bool = False) -> bool:
        """Update the media cache from Tautulli: the title list, plus metadata for new titles.
        Returns whether the cache is now fresh.

        full also fetches metadata again for every title already cached (genres or summaries
        changed in Plex), even when the cache is fresh; that's one call per title.
        rebuild has Tautulli re-read each library from Plex first.
        """
        async with self.cache_lock:
            if self._closed:
                return False
            if not full and self.is_cache_valid():
                return True  # another task updated the cache while this one waited for the lock

            logger.info("Updating media cache...")
            self._updating = asyncio.current_task()
            try:
                test_response = await self.tautulli.get_server_info()
                if not Tautulli.check_response(test_response):
                    logger.error("Tautulli connection test failed")
                    self._failed_at = time.monotonic()
                    return False

                new_items = await self._fetch_all_media_items(full, rebuild)
                if new_items:
                    self.media_items = {str(item["rating_key"]): item for item in new_items}
                    self.last_updated = datetime.now()

                    items_snapshot = list(self.media_items.values())
                    await self._write_items_to_disk(items_snapshot)
                    logger.info(f"Media cache updated with {len(self.media_items)} items")
                    self._failed_at = None
                    return True
                logger.warning("No media items found during update")
            except Exception as e:
                logger.error(f"Failed to update media cache: {e}")
            finally:
                self._updating = None
            self._failed_at = time.monotonic()
            return False

    async def get_items(
        self,
        media_type: Optional[str] = None,
        genres: Optional[List[str]] = None,
        exclude_rating_keys: Optional[Set[str]] = None,
        limit: Optional[int] = None,
        random_sort: bool = False,
    ) -> List[Dict]:
        """Get filtered media items from the cache."""
        await self.ensure_cache_valid()

        types = self._types_for(media_type)
        genres_set = {genre.lower() for genre in genres} if genres else None
        exclude_keys = {str(key) for key in exclude_rating_keys} if exclude_rating_keys else None

        items = []
        for item in self.media_items.values():
            if types and (item.get("media_type") or "unknown").lower() not in types:
                continue
            if exclude_keys and str(item.get("rating_key")) in exclude_keys:
                continue
            if genres_set and not any(g.lower() in genres_set for g in item.get("genres") or ()):
                continue
            items.append(item)

        if random_sort:
            if limit is not None and limit < len(items):
                return random.sample(items, max(0, limit))
            random.shuffle(items)
        return items[:limit]

    def _read_disk_cache(self) -> dict:
        return json.loads(self.cache_file_path.read_text(encoding="utf-8"))

    async def load_cache_from_disk(self) -> None:
        """Load the media cache from disk."""
        if not self.cache_file_path.exists():
            logger.info("No media cache file found. Starting with an empty cache.")
            self.media_items = {}
            return

        try:
            data = await asyncio.to_thread(self._read_disk_cache)
            # Restoring the real timestamp lets cache freshness (update_interval) survive a restart.
            items = data["items"]
            self.last_updated = self._parse_timestamp(data.get("updated_at"))
            self.media_items = {str(item["rating_key"]): item for item in items}
            logger.info(
                f"Media cache loaded from {self.cache_file_path} with {len(self.media_items)} items"
            )
        except Exception as e:
            logger.error(f"Failed to load media cache from disk: {e}")
            self.media_items = {}

    @staticmethod
    def _parse_timestamp(value) -> Optional[datetime]:
        """Parse an ISO-8601 timestamp string, or return None if absent/invalid."""
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except (ValueError, TypeError):
            return None

    async def _write_items_to_disk(self, items_list: List[Dict]) -> None:
        """Write a snapshot of media items to disk, atomically.

        Takes no lock, so update_cache can call it while holding cache_lock.
        """
        if not items_list:
            logger.warning("Attempted to write empty cache to disk")
            return
        data = {"updated_at": (self.last_updated or datetime.now()).isoformat(), "items": items_list}
        try:
            await asyncio.to_thread(self._save_json, data)
            logger.info(f"Media cache saved to {self.cache_file_path}")
        except Exception as e:
            logger.error(f"Failed to save media cache to disk: {e}")

    def _save_json(self, data: dict) -> None:
        write_safely(self.cache_file_path, json.dumps(data, ensure_ascii=False))

    async def _fetch_all_media_items(self, full: bool = False, rebuild: bool = False) -> List[Dict]:
        """Fetch all media items from Tautulli and gather their metadata."""
        all_media_items = []
        libraries = await self._get_libraries()
        logger.info(f"Starting to fetch media items from {len(libraries)} libraries.")

        results = await asyncio.gather(
            *(self._process_library(lib, full, rebuild) for lib in libraries),
            return_exceptions=True,
        )

        failed = set()
        for library, result in zip(libraries, results, strict=True):
            if isinstance(result, list):
                all_media_items.extend(result)
            else:
                failed.add(str(library["section_id"]))
                suffix = f": {result}" if isinstance(result, Exception) else ""
                logger.error(f"Library {library['section_name']} couldn't be read{suffix}")
        if failed and len(failed) == len(libraries):
            return []  # nothing new at all: update_cache keeps the old cache and stays stale
        if failed:
            # Keep the titles we had for libraries that couldn't be read, rather than dropping them.
            # Items cached before section_id was recorded count as belonging to a failed library.
            fresh = {str(item["rating_key"]) for item in all_media_items}
            kept = [
                item
                for key, item in self.media_items.items()
                if key not in fresh
                and (item.get("section_id") is None or str(item["section_id"]) in failed)
            ]
            logger.info(f"Kept {len(kept)} cached titles from {len(failed)} unreadable libraries")
            all_media_items.extend(kept)

        filtered_items = self._filter_quality_items(all_media_items)
        items_filtered = len(all_media_items) - len(filtered_items)
        if items_filtered > 0:
            logger.info(f"Filtered out {items_filtered} low-quality media items")

        by_type = dict(Counter(item.get("media_type", "unknown") for item in filtered_items))
        logger.info(f"Fetched a total of {len(filtered_items)} quality media items: {by_type}")
        return filtered_items

    def _filter_quality_items(self, items: List[Dict]) -> List[Dict]:
        """Filter out low-quality or empty media items."""
        filtered_items = []
        for item in items:
            if (
                item.get("title") == "Unknown Title"
                and not item.get("genres")
                and not item.get("year")
                and not item.get("play_count")
                and not item.get("summary")
                and not item.get("rating")
            ):
                continue
            if item.get("media_type") == "unknown" and not item.get("genres"):
                continue
            filtered_items.append(item)
        return filtered_items

    async def _process_library(
        self, library: Dict, full: bool = False, rebuild: bool = False
    ) -> Optional[List[Dict]]:
        """A library's items (metadata fetched for new titles, or all when full); None on failure."""
        library_items = []
        section_id = str(library["section_id"])
        try:
            logger.info(
                f"Fetching media items for library: {library['section_name']} (ID: {library['section_id']})"
            )

            media_items = await self.tautulli.get_library_media_rows(
                library["section_id"], refresh=rebuild
            )
            if media_items is None:
                logger.error(f"Failed to fetch media info for library {library['section_id']}")
                return None

            if not media_items:
                # Tautulli answers "success" with no rows when Plex couldn't list the library.
                # shortcut: a library emptied in Plex keeps its old titles; ask Plex if needed.
                if any(str(item.get("section_id")) == section_id for item in self.media_items.values()):
                    return None
                logger.info(f"No media items found in library {library['section_name']}")
                return library_items

            logger.info(f"Processing {len(media_items)} items from library '{library['section_name']}'")

            rating_keys = []
            now = time.monotonic()
            for row in media_items:
                key = str(row["rating_key"])
                cached = None if full else self.media_items.get(key)
                if cached and "tmdb_id" in cached:
                    library_items.append({**cached, "section_id": section_id})
                elif full or now - self._unreadable.get(key, float("-inf")) > _RETRY_UNREADABLE:
                    rating_keys.append(key)
            skipped = len(media_items) - len(library_items) - len(rating_keys)
            if skipped:
                logger.info(
                    f"Skipped {plural(skipped, 'title')} in '{library['section_name']}' that Tautulli "
                    "couldn't describe in the last day; Refresh now asks again at once"
                )

            results = await asyncio.gather(*(self._fetch_item_metadata(key) for key in rating_keys))
            refused = sum(result == {} for result in results)
            if refused:
                logger.info(
                    f"Tautulli couldn't describe {plural(refused, 'title')} in "
                    f"'{library['section_name']}', usually because Plex removed them"
                )
            for key, result in zip(rating_keys, results, strict=True):
                if result == {} and key not in self.media_items:
                    self._unreadable[key] = now
                else:
                    self._unreadable.pop(key, None)
                item = self.media_items.get(key) if result is None else result
                if item:
                    library_items.append({**item, "section_id": section_id})

            logger.info(
                f"Completed processing library '{library['section_name']}' with {len(library_items)} items"
            )
            return library_items

        except Exception as e:
            logger.error(f"Error processing library {library.get('section_name', 'unknown')}: {e}")
            return None

    @staticmethod
    def _types_for(media_type: Optional[str]) -> FrozenSet[str]:
        if not media_type:
            return frozenset()
        lowered = media_type.lower()
        if lowered == "tv":
            return frozenset({"show", "episode"})
        if lowered == "movie":
            return frozenset({"movie"})
        return frozenset({lowered})

    def by_tmdb_ids(self, media_type: str, tmdb_ids: Iterable[int]) -> List[Dict]:
        """Cached titles of one media type with these TMDB ids, in the ids' order, each once."""
        by_tmdb = self._index().by_tmdb
        found = []
        for tmdb_id in dict.fromkeys(tmdb_ids):
            item = by_tmdb.get((media_type, tmdb_id))
            if item is not None:
                found.append(item)
        return found

    def suggest(self, query: str, media_type: Optional[str] = None, limit: int = 25) -> List[Dict]:
        """Titles for autocomplete: prefix matches first, then titles containing the query.

        Reads the pre-sorted index without waiting or logging: autocomplete runs on every keystroke,
        and Discord drops an answer taking longer than three seconds.
        """
        if not self.is_cache_valid():
            self._refresh_in_background()
        needle = (query or "").strip().lower()
        types = self._types_for(media_type)
        prefix: List[Dict] = []
        inner: List[Dict] = []
        for title_lower, item_type, item in self._index().sorted_items:
            if types and item_type not in types:
                continue
            if title_lower.startswith(needle):
                prefix.append(item)
                if len(prefix) >= limit:
                    return prefix[:limit]
            elif len(inner) < limit and needle in title_lower:
                # sorted_items is already ordered by title_lower, so inner stays sorted too.
                inner.append(item)
        return (prefix + inner)[:limit]

    def genres(self, media_type: Optional[str] = None) -> List[str]:
        """Every genre in the cache (lower-case), most common first."""
        types = self._types_for(media_type)
        index = self._index()
        cached = index.genres_by_types.get(types)
        if cached is None:
            counts = Counter(
                genre
                for _title, item_type, item in index.sorted_items
                if not types or item_type in types
                for genre in item.get("genres") or ()
            )
            cached = [genre for genre, _count in counts.most_common()]
            index.genres_by_types[types] = cached
        return list(cached)

    async def refresh(self) -> bool:
        """Fetch the whole library again now, even if the cache is still fresh."""
        return await self.update_cache(full=True, rebuild=True)

    async def _fetch_item_metadata(self, rating_key: str) -> Optional[Dict]:
        """A title's cache entry; {} when Tautulli refused (Plex removed it), None on no answer."""
        async with self.semaphore:
            try:
                metadata_response = await self.tautulli.get_metadata(rating_key=rating_key)

                if not metadata_response:
                    logger.error(f"No response for metadata request on rating_key {rating_key}")
                    return None

                if Tautulli.check_response(metadata_response):
                    metadata = Tautulli.get_response_data(metadata_response, {})
                    genres = [genre.lower() for genre in metadata.get("genres", [])]
                    return {
                        "rating_key": rating_key,
                        "title": metadata.get("title") or "Unknown Title",
                        "media_type": (metadata.get("media_type") or "unknown").lower(),
                        "genres": genres,
                        "thumb": metadata.get("thumb"),
                        "year": metadata.get("year"),
                        "play_count": metadata.get("play_count", 0),
                        "last_played": metadata.get("last_played"),
                        "summary": metadata.get("summary", ""),
                        "rating": metadata.get("rating", ""),
                        "parent_rating_key": metadata.get("parent_rating_key"),
                        "grandparent_rating_key": metadata.get("grandparent_rating_key"),
                        "tmdb_id": TMDB.id_from_guids(metadata.get("guids")),
                    }
                return {}
            except Exception as e:
                logger.error(f"Exception while fetching metadata for {rating_key}: {e}")
                return None

    async def _get_libraries(self) -> List[Dict]:
        """Fetch all movie and TV libraries from Tautulli."""
        response = await self.tautulli.get_libraries()
        if not Tautulli.check_response(response):
            logger.error("Failed to fetch libraries from Tautulli")
            return []
        libraries = Tautulli.get_response_data(response, [])
        return [lib for lib in libraries if lib["section_type"] in ("movie", "show")]
