"""Immutable, disk-backed query snapshots. Source files are never inspected."""
import fnmatch
import csv
import io
import json
import re
import secrets
import sqlite3
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from .sources import query_indexes

CATEGORIES = {
    "video": "mp4 mkv avi mov webm m4v mpg mpeg wmv flv f4v rm rmvb mts m2ts vob ogv 3gp",
    "audio": "mp3 flac wav aac m4a ogg opus wma aiff ape alac mid midi",
    "image": "jpg jpeg png webp gif heic heif avif bmp tif tiff svg ico raw dng",
    "document": "pdf doc docx xls xlsx ppt pptx txt md rtf odt ods odp epub mobi csv",
    "archive": "zip 7z rar tar gz bz2 xz zst tgz cab iso",
    "program": "apk apks xapk exe msi msix appx bat cmd ps1 com sh",
}
CATEGORIES = {k: frozenset(v.split()) for k, v in CATEGORIES.items()}


def selection_ranges(selection, total):
    """Half-open ranges; all=true means the ranges are exclusions."""
    if not isinstance(selection, dict) or type(selection.get("all")) is not bool:
        raise ValueError("选择状态无效")
    source = selection.get("ranges", [])
    if not isinstance(source, list) or len(source) > 20000:
        raise ValueError("选择区间过多，请缩小搜索范围")
    ranges = []
    for pair in source:
        if not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int for n in pair):
            raise ValueError("选择区间无效")
        a, b = pair
        if not 0 <= a < b <= total:
            raise ValueError("选择不属于当前结果，请重新搜索")
        ranges.append((a, b))
    merged = []
    for a, b in sorted(ranges):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    if not selection["all"]:
        return merged
    included, start = [], 0
    for a, b in merged:
        if start < a:
            included.append((start, a))
        start = b
    if start < total:
        included.append((start, total))
    return included


class Snapshot:
    def __init__(self, directory, owner):
        self.id = secrets.token_urlsafe(24)
        self.path = directory / (self.id + ".sqlite")
        self.owner = owner
        self.touched = time.monotonic()
        self.count = 0
        self.complete = False
        self.error = None
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.process = None
        self.milliseconds = 0
        self.generation = None
        self.lock = threading.RLock()
        self.pins = 0
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE results (id INTEGER PRIMARY KEY, path TEXT NOT NULL, directory INTEGER NOT NULL)")

    def info(self):
        with self.lock:
            return {"id": self.id, "total": self.count, "complete": self.complete,
                    "error": self.error, "milliseconds": self.milliseconds, "generation": self.generation}

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()


class QueryUnavailable(ValueError):
    pass


class Queries:
    DOWNLOAD_TTL = 15 * 60
    MAX_SNAPSHOTS = 24
    MAX_BYTES = 2 * 1024 ** 3

    def __init__(self, engine):
        self.engine = engine
        # This directory contains only disposable query data on the system SSD.
        root = engine.state / "queries"
        root.mkdir(exist_ok=True)
        for pattern in ("*.sqlite", "*.db", "*.txt", "*.csv"):
            for old in root.glob(pattern):
                old.unlink(missing_ok=True)
        self.directory = root
        self.jobs = {}
        self.downloads = {}
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="query")
        self.stopping = threading.Event()
        self.cleaner = threading.Thread(target=self._clean_loop, daemon=True)
        self.cleaner.start()

    def _clean_loop(self):
        while not self.stopping.wait(60):
            with self.lock:
                self._evict()
                self._prune_downloads()

    def _evict(self, reserve=0):
        sizes = {job.id: job.path.stat().st_size for job in self.jobs.values()}
        size = sum(sizes.values())
        if len(self.jobs) + reserve <= self.MAX_SNAPSHOTS and size <= self.MAX_BYTES:
            return True
        finished = sorted((job for job in self.jobs.values() if job.finished.is_set() and not job.pins),
                          key=lambda job: job.touched)
        for job in finished:
            job.path.unlink(missing_ok=True)
            del self.jobs[job.id]
            size -= sizes[job.id]
            if len(self.jobs) + reserve <= self.MAX_SNAPSHOTS and size <= self.MAX_BYTES:
                return True
        return False

    def _prune_downloads(self):
        now = time.monotonic()
        for key, (owner, path, created) in list(self.downloads.items()):
            if now - created > self.DOWNLOAD_TTL:
                path.unlink(missing_ok=True)
                del self.downloads[key]

    def create(self, owner, data):
        query = data.get("query", "")
        scope = self.engine.scope.relative_scope(data.get("scope", ""))
        extension = data.get("extension", "")
        if not isinstance(extension, str):
            raise ValueError("扩展名格式无效")
        extension = extension.lower().lstrip(".")
        category = data.get("category", "all")
        match_path = data.get("match_path", False)
        recursive = data.get("recursive", True)
        if not isinstance(query, str) or len(query) > 300 or type(match_path) is not bool or type(recursive) is not bool:
            raise ValueError("搜索条件无效")
        if not isinstance(category, str) or category not in {"all", "folder", *CATEGORIES}:
            raise ValueError("文件类型无效")
        if extension and not re.fullmatch(r"[a-z0-9_-]{1,16}", extension):
            raise ValueError("扩展名格式无效")
        terms = [quoted or word for quoted, word in re.findall(r'"([^"]+)"|(\S+)', query)]
        if len(terms) > 12:
            raise ValueError("请减少关键词数量")
        with self.lock:
            # Cancel only unfinished work. Completed selections remain valid for exports.
            for old in self.jobs.values():
                if old.owner == owner and not old.finished.is_set():
                    old.cancel()
            if not self._evict(reserve=1):
                raise ValueError("正在处理的查询较多，请稍后重试")
            job = Snapshot(self.directory, owner)
            self.jobs[job.id] = job
            self.pool.submit(self._build, job, terms, scope, extension, category, match_path, recursive)
        return job.info()

    def directories(self, scope="", offset=0):
        scope = self.engine.scope.relative_scope(scope)
        offset = int(offset)
        if offset < 0:
            raise ValueError("分页参数无效")
        with self.engine.lock:
            directories = self.engine.index_dirs
        paths = sorted(p for p in directories if p != "." and p.rpartition("/")[0] == scope and not self.engine.scope.excluded(p))
        return {"total": len(paths), "paths": paths[offset:offset + 200]}

    def _records(self, job, indexes, terms, match_path):
        deadline = time.monotonic() + 120
        for index in indexes:
            command = [self.engine.config["plocate"], "-d", str(index["database"]), "-i", "-0"]
            # Multi-source roots are synthetic folders; emit them from metadata.
            source = index["prefix"]
            if source:
                yield source, True
            if not match_path:
                command += ["-b"]
            command += ["--", *((terms if not match_path else []) or [""])]
            with tempfile.TemporaryFile() as errors:
                with job.lock:
                    job.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors)
                    if job.cancelled.is_set():
                        job.process.kill()
                timer = threading.Timer(max(0, deadline - time.monotonic()), job.process.kill)
                timer.start()
                try:
                    buffer = b""
                    prefix = index["root"] + "/"
                    while True:
                        chunk = job.process.stdout.read(65536)
                        if not chunk:
                            break
                        buffer += chunk
                        parts = buffer.split(b"\0")
                        buffer = parts.pop()
                        for raw in parts:
                            if job.cancelled.is_set():
                                raise ValueError("查询已取消")
                            path = raw.decode("utf-8", errors="replace")
                            if path.startswith(prefix):
                                relative = path[len(prefix):]
                                yield (source + "/" if source else "") + relative, relative in index["directories"]
                    code = job.process.wait()
                    errors.seek(0)
                    if job.cancelled.is_set():
                        raise ValueError("查询已取消")
                    if code not in (0, 1) or errors.read(1) or buffer:
                        raise ValueError("查询未能完整完成，请重新查询或缩小范围")
                finally:
                    timer.cancel()
                    with job.lock:
                        if job.process.poll() is None:
                            job.process.kill()
                        job.process.wait()
                        job.process.stdout.close()
                        job.process = None

    def _build(self, job, terms, scope, extension, category, match_path, recursive=True):
        started = time.monotonic()
        try:
            if job.cancelled.is_set():
                raise ValueError("查询已取消")
            with query_indexes(self.engine, job.path, scope) as indexes, closing(sqlite3.connect(job.path)) as db, db:
                job.generation = max((index["generation"] or 0 for index in indexes), default=0)
                db.execute("PRAGMA journal_mode=MEMORY")
                db.execute("PRAGMA synchronous=OFF")
                batch, count = [], 0
                records = self._records(job, indexes, terms, match_path)
                try:
                    for path, directory in records:
                        if self.engine.scope.excluded(path) or (scope and not path.startswith(scope + "/")):
                            continue
                        if not recursive and path.rpartition("/")[0] != scope:
                            continue
                        if not all(self._matches(path if match_path else path.rsplit("/", 1)[-1], term, match_path) for term in terms):
                            continue
                        suffix = path.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
                        if category == "folder" and not directory:
                            continue
                        if category in CATEGORIES and (directory or suffix not in CATEGORIES[category]):
                            continue
                        if extension and (directory or suffix != extension):
                            continue
                        batch.append((count, path, int(directory)))
                        count += 1
                        if len(batch) >= 500:
                            db.executemany("INSERT INTO results VALUES (?, ?, ?)", batch)
                            db.commit()
                            batch.clear()
                            with job.lock:
                                job.count = count
                            if job.path.stat().st_size > 512 * 1024 ** 2:
                                raise ValueError("查询快照超过资源额度，请缩小范围后重试；当前结果不完整")
                    db.executemany("INSERT INTO results VALUES (?, ?, ?)", batch)
                    db.commit()
                    with job.lock:
                        job.count = count
                        job.complete = True
                finally:
                    records.close()
        except Exception as exc:
            with job.lock:
                job.error = str(exc)
        finally:
            with job.lock:
                job.milliseconds = round((time.monotonic() - started) * 1000)
            job.finished.set()

    @staticmethod
    def _matches(path, term, match_path=True):
        path, term = path.lower(), term.lower()
        if match_path:
            term = term.replace("\\", "/")
        return fnmatch.fnmatchcase(path, term) if any(c in term for c in "*?[") else term in path

    def get(self, owner, key):
        with self.lock:
            if not isinstance(key, str):
                raise ValueError("查询标识无效")
            job = self.jobs.get(key)
            if not job or job.owner != owner:
                raise QueryUnavailable("无法读取这次搜索的结果，请重新搜索")
            job.touched = time.monotonic()
            return job

    def page(self, owner, key, offset=0, limit=500):
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 500:
            raise ValueError("分页参数无效")
        with self.lock:
            job = self.get(owner, key)
            info = job.info()
            with closing(sqlite3.connect(job.path)) as db, db:
                rows = db.execute("SELECT id,path,directory FROM results WHERE id>=? AND id<? ORDER BY id", (offset, min(offset + limit, info["total"]))).fetchall()
        return {**info, "offset": offset, "results": [{"index": i, "path": p, "name": p.rsplit("/", 1)[-1], "directory": bool(d)} for i, p, d in rows]}

    def selected(self, owner, data):
        with self.lock:
            job = self.get(owner, data.get("id"))
            if not job.complete or job.error:
                raise ValueError("查询尚未完整完成，不能复制或导出不完整结果")
            ranges = selection_ranges(data.get("selection"), job.count)
            cursor = data.get("cursor", 0)
            if type(cursor) is not int or cursor < 0 or cursor > job.count:
                raise ValueError("读取位置无效")
            rows = []
            with closing(sqlite3.connect(job.path)) as db, db:
                for a, b in ranges:
                    if b <= cursor:
                        continue
                    rows.extend(db.execute("SELECT id,path FROM results WHERE id>=? AND id<? ORDER BY id LIMIT ?", (max(a, cursor), b, 500 - len(rows))).fetchall())
                    if len(rows) == 500:
                        break
            next_cursor = rows[-1][0] + 1 if rows else job.count
            done = not ranges or next_cursor >= ranges[-1][1]
            return {"paths": [p for _, p in rows], "next_cursor": next_cursor, "done": done,
                    "selected_total": sum(b - a for a, b in ranges)}

    def cancel(self, owner, key):
        self.get(owner, key).cancel()

    def prepare_export(self, owner, data):
        with self.lock:
            job = self.get(owner, data.get("id"))
            if not job.complete or job.error:
                raise ValueError("结果未完整完成，不能导出")
            job.pins += 1
        token = secrets.token_urlsafe(24)
        csv_mode = data.get("format") == "csv"
        path = self.directory / (token + (".csv" if csv_mode else ".txt"))
        count, cursor, size = 0, 0, 0
        try:
            with path.open("wb") as stream:
                if csv_mode:
                    stream.write("\ufeffWindows样式路径,NAS相对路径\r\n".encode("utf-8"))
                while True:
                    batch = self.selected(owner, {**data, "cursor": cursor})
                    for relative in batch["paths"]:
                        if not csv_mode and any(c in relative for c in "\r\n\0\\"):
                            raise ValueError("部分名称包含换行或反斜杠，请改用 CSV 完整清单")
                        line = self.engine.scope.unc(relative)
                        if csv_mode:
                            buffer = io.StringIO(newline="")
                            csv.writer(buffer).writerow([line, "./" + relative])
                            raw = buffer.getvalue().encode("utf-8")
                        elif data.get("quoted"):
                            line = '"' + line + '"'
                            raw = (line + "\r\n").encode("utf-8")
                        else:
                            raw = (line + "\r\n").encode("utf-8")
                        size += len(raw)
                        if size > 512 * 1024 ** 2:
                            raise ValueError("导出超过 512 MiB 资源额度，请缩小选择")
                        stream.write(raw)
                        count += 1
                    if batch["done"]:
                        break
                    cursor = batch["next_cursor"]
            with self.lock:
                # Keep at most four prepared web downloads; desktop exports stream locally.
                while len(self.downloads) >= 4:
                    old = min(self.downloads, key=lambda key: self.downloads[key][2])
                    self.downloads.pop(old)[1].unlink(missing_ok=True)
                self.downloads[token] = (owner, path, time.monotonic())
            return {"url": "/api/query/download?token=" + token, "count": count}
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            with self.lock:
                job.pins -= 1

    def download(self, owner, token):
        with self.lock:
            item = self.downloads.get(token)
            if not item or item[0] != owner:
                raise ValueError("导出文件已过期，请重新导出")
            return item[1].open("rb")

    def close(self):
        self.stopping.set()
        self.cleaner.join()
        for job in self.jobs.values():
            job.cancel()
        self.pool.shutdown(wait=True)
        for job in self.jobs.values():
            job.path.unlink(missing_ok=True)
        for _, path, _ in self.downloads.values():
            path.unlink(missing_ok=True)
