"""mhydps 数据获取、缓存、排名和筛选服务。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import random
import math
from email.utils import parsedate_to_datetime
from datetime import datetime
from pathlib import Path
from typing import Any

API_HEADERS = {
    "User-Agent": "mhydps-dps-plugin/1.0.0",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.mhydps.cn/",
    "Origin": "https://www.mhydps.cn",
}



def is_admin(user_id: Any, allowed: Any) -> bool:
    if not isinstance(allowed, (list, tuple)):
        return False
    user = str(user_id or "").strip()
    return bool(user and user.isascii() and user.isdigit() and user in {str(x).strip() for x in allowed})


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"true", "1", "yes", "y", "是"}


def normalize_payload(payload: Any) -> list[dict]:
    """把接口响应规范化为队伍列表；兼容直接数组和常见 data/teams 包装。"""
    if isinstance(payload, dict):
        for key in ("data", "teams", "result", "list"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                payload = candidate
                break

    if not isinstance(payload, list):
        raise ValueError("接口返回格式不是队伍数组")

    records: list[dict] = []
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        if not raw.get("id"):
            continue

        members = raw.get("members")
        if not isinstance(members, list):
            members = []

        clean_members = []
        for member in members:
            if not isinstance(member, dict):
                continue
            clean_members.append({
                "charId": str(member.get("charId") or "未知角色"),
                "constellation": _safe_int(member.get("constellation"), 0),
            })

        tags = raw.get("tags")
        if not isinstance(tags, list):
            tags = []

        record = dict(raw)
        record["id"] = str(raw["id"])
        record["members"] = clean_members
        record["damage"] = _safe_int(raw.get("damage"), 0)
        record["cost"] = _safe_int(raw.get("cost"), 0)
        record["limitcost"] = _safe_int(raw.get("limitcost"), 0)
        record["normalcost"] = _safe_int(raw.get("normalcost"), 0)
        record["clean"] = _safe_bool(raw.get("clean"))
        record["lvl"] = _safe_bool(raw.get("lvl"))
        record["confirm"] = _safe_bool(raw.get("confirm"))
        record["tags"] = [str(tag) for tag in tags if tag is not None]
        record["video_url"] = str(raw.get("video_url") or "")
        record["info"] = str(raw.get("info") or "")
        records.append(record)

    # 保留原始字段，同时统一按 DPS 降序，稳定排序。
    records.sort(key=lambda item: item.get("damage", 0), reverse=True)
    return records


def calculate_digest(records: list[dict]) -> str:
    packed = json.dumps(
        records, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(packed).hexdigest()


def rank_records(
    records: list[dict],
    exclude_macro: bool = True,
    macro_tag: str = "宏",
) -> list[dict]:
    """生成榜单全局名次；排名按 DPS 降序，默认排除宏标签。"""
    selected = []
    for item in records:
        tags = item.get("tags") or []
        if any("宏" in str(tag) for tag in tags):
            continue
        selected.append(item)

    selected.sort(key=lambda item: _safe_int(item.get("damage"), 0), reverse=True)
    ranked = []
    for rank, item in enumerate(selected, start=1):
        row = dict(item)
        row["_rank"] = rank
        ranked.append(row)
    return ranked


class DPSService:
    def __init__(
        self,
        data_dir: Path,
        seed_path: Path,
        api_url: str = "https://www.mhydps.cn/api/teams",
        refresh_interval_minutes: int = 180,
        timeout_seconds: int = 25,
        exclude_macro: bool = True,
        macro_tag: str = "宏",
    ):
        self.data_dir = Path(data_dir)
        self.seed_path = Path(seed_path)
        self.api_url = api_url
        self.refresh_interval = max(60, _safe_int(refresh_interval_minutes, 180)) * 60
        self.timeout_seconds = max(5, _safe_int(timeout_seconds, 25))
        self.exclude_macro = True
        self.macro_tag = "宏"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_dir = self.data_dir / "snapshots"
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.cache_path = self.data_dir / "teams_cache.json"
        self.meta_path = self.data_dir / "sync_meta.json"

        self.records: list[dict] = []
        self.digest = ""
        self.last_check_at = 0.0
        self.last_success_at = 0.0
        self.last_error = ""
        self.last_changed_count = 0
        self.next_sync_at = 0.0
        self.blocked_until = 0.0
        self.failures = 0
        self.validators = {}
        self.validator_url = ""
        self._lock = asyncio.Lock()
        self._load_local_data()
        if not self.next_sync_at:
            self.next_sync_at = max(time.time(), self.last_check_at + self.refresh_interval) + random.uniform(0, 600)
            self._save_meta()

    def _load_local_data(self) -> None:
        if self.meta_path.exists():
            try:
                meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
                self.last_check_at = float(meta.get("last_check_at") or 0)
                self.last_success_at = float(meta.get("last_success_at") or 0)
                self.last_error = str(meta.get("last_error") or "")
                self.digest = str(meta.get("digest") or "")
                self.next_sync_at = float(meta.get("next_sync_at") or 0)
                if meta.get("refresh_interval") != self.refresh_interval:
                    self.next_sync_at = 0
                self.blocked_until = float(meta.get("blocked_until") or 0)
                self.failures = max(0, _safe_int(meta.get("failures")))
                self.validators = {k: v for k, v in (meta.get("validators") or {}).items()
                                   if k in {"If-None-Match", "If-Modified-Since"} and isinstance(v, str)}
                self.validator_url = str(meta.get("validator_url") or "")
            except Exception:
                pass

        source = self.cache_path if self.cache_path.exists() else self.seed_path
        if source.exists():
            try:
                payload = json.loads(source.read_text(encoding="utf-8"))
                self.records = normalize_payload(payload)
                actual_digest = calculate_digest(self.records)
                if source != self.cache_path or actual_digest != self.digest:
                    self.validators = {}
                self.digest = actual_digest
                if source == self.seed_path:
                    self._write_json_atomic(self.cache_path, self.records)
            except Exception as exc:
                self.records = []
                self.last_error = f"本地缓存读取失败：{exc}"

    @staticmethod
    def _write_json_atomic(path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(path.suffix + ".tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temp_path.replace(path)

    def _save_meta(self) -> None:
        meta = {
            "last_check_at": self.last_check_at,
            "last_success_at": self.last_success_at,
            "last_error": self.last_error,
            "digest": self.digest,
            "record_count": len(self.records),
            "refresh_interval": self.refresh_interval,
            "next_sync_at": self.next_sync_at,
            "blocked_until": self.blocked_until,
            "failures": self.failures,
            "validators": self.validators,
            "validator_url": self.validator_url,
        }
        self._write_json_atomic(self.meta_path, meta)

    @staticmethod
    def _changed_count(old_records: list[dict], new_records: list[dict]) -> int:
        old_map = {str(row.get("id")): row for row in old_records}
        new_map = {str(row.get("id")): row for row in new_records}
        changed = set(old_map) ^ set(new_map)
        for key in set(old_map) & set(new_map):
            old_text = json.dumps(old_map[key], ensure_ascii=False, sort_keys=True)
            new_text = json.dumps(new_map[key], ensure_ascii=False, sort_keys=True)
            if old_text != new_text:
                changed.add(key)
        return len(changed)

    def _save_snapshot(self, records: list[dict], digest: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.snapshot_dir / f"teams_{stamp}_{digest[:10]}.json"
        if not path.exists():
            self._write_json_atomic(path, records)

    @staticmethod
    def retry_after(value: str | None) -> float:
        if not value:
            return 0
        try:
            seconds = float(value)
        except ValueError:
            try:
                seconds = parsedate_to_datetime(value).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                return 0
        return max(0, seconds) if math.isfinite(seconds) else 0

    async def _fetch_remote(self) -> list[dict]:
        import aiohttp
        headers = dict(API_HEADERS)
        if self.records and self.validator_url == self.api_url:
            headers.update(self.validators)
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        # One HTTP attempt per sync; never retry immediately on failure.
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(self.api_url, allow_redirects=False) as response:
                if response.status in (403, 429, 503):
                    wait = self.retry_after(response.headers.get("Retry-After"))
                    if response.status == 403:
                        wait = max(wait, 6 * 3600)
                    self.blocked_until = max(self.blocked_until, time.time() + wait)
                if response.status == 304 and self.records and self.validator_url == self.api_url and self.validators:
                    return self.records
                if response.status != 200:
                    raise RuntimeError(f"接口 HTTP {response.status}")
                try:
                    payload = json.loads(await response.text())
                except json.JSONDecodeError as exc:
                    raise RuntimeError("接口返回的内容不是 JSON") from exc
                records = normalize_payload(payload)
                if not records or len({r["id"] for r in records}) != len(records):
                    raise ValueError("接口返回空数据或重复 ID，拒绝覆盖缓存")
                if len(records) < len(self.records) * 0.5:
                    raise ValueError("接口数据量异常减少超过一半，保留缓存")
                self.validators = {target: response.headers[source] for source, target in
                    (("ETag", "If-None-Match"), ("Last-Modified", "If-Modified-Since"))
                    if response.headers.get(source)}
                self.validator_url = self.api_url
                return records

    def due_at(self, force: bool = False) -> float:
        floor = self.last_check_at + 3600 if self.last_check_at else 0
        return max(floor, self.blocked_until, 0 if force else self.next_sync_at)

    def configure_interval(self, minutes: int) -> None:
        new_interval = max(60, _safe_int(minutes, 180)) * 60
        if new_interval != self.refresh_interval:
            self.refresh_interval = new_interval
            if self.last_check_at:
                self.next_sync_at = self.last_check_at + new_interval + random.uniform(0, 600)
            self._save_meta()

    async def ensure_data(self, force: bool = False) -> list[dict]:
        # Only the periodic worker and the authorized manual command call this.
        async with self._lock:
            now = time.time()
            if now < self.due_at(force):
                return self.records
            self.last_check_at = now
            self.next_sync_at = now + self.refresh_interval + random.uniform(0, 600)
            # Persist before network I/O, including cancellation/restart protection.
            self._save_meta()
            old_records, old_digest = self.records, self.digest
            old_validators, old_url = self.validators.copy(), self.validator_url
            try:
                new_records = await self._fetch_remote()
                new_digest = calculate_digest(new_records)
                self.last_changed_count = self._changed_count(old_records, new_records)
                if new_digest != old_digest:
                    self._save_snapshot(new_records, new_digest)
                    self._write_json_atomic(self.cache_path, new_records)
                    self.records, self.digest = new_records, new_digest
                self.last_success_at = time.time()
                self.last_error = ""
                self.failures = 0
                self.blocked_until = 0
                self._save_meta()
            except Exception as exc:
                self.validators, self.validator_url = old_validators, old_url
                self.last_changed_count = 0
                self.last_error = str(exc)[:500]
                self.failures += 1
                backoff = min(24 * 3600, self.refresh_interval * 2 ** min(self.failures - 1, 5))
                self.blocked_until = max(self.blocked_until, now + backoff)
                self._save_meta()
                if not self.records:
                    raise
            return self.records

    def ranked(self) -> list[dict]:
        return rank_records(
            self.records,
            exclude_macro=self.exclude_macro,
            macro_tag=self.macro_tag,
        )

    def search(self, **params):
        from .query import search
        return search(self.records, **params)

    def status_text(self) -> str:
        if self.last_error:
            return "接口暂不可用，使用本地缓存" if self.records else "没有可用数据"
        if self.last_success_at:
            return "已从网站同步"
        return "使用随插件附带的初始数据"

    def stats(self) -> dict:
        ranked = self.ranked()
        return {
            "total": len(self.records),
            "rankable": len(ranked),
            "green": sum(1 for row in self.records if row.get("clean")),
            "red": sum(1 for row in self.records if not row.get("clean")),
            "life_star": sum(1 for row in self.records if row.get("lvl")),
            "no_life_star": sum(1 for row in self.records if not row.get("lvl")),
            "incomplete": sum(
                1 for row in self.records if len(row.get("members") or []) != 4
            ),
        }

    def history(self, limit: int = 5) -> list[Path]:
        files = sorted(
            self.snapshot_dir.glob("teams_*.json"),
            key=lambda path: path.name,
            reverse=True,
        )
        return files[:max(1, min(limit, 20))]
