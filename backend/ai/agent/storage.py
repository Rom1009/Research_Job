"""
Lớp lưu trữ SQLite (một file, không cần cài server). Gồm 4 việc:
  1. Profile theo hash CV      -> CV không đổi thì khỏi trích và khỏi hỏi xác nhận lại
  2. JD + thời điểm scrape     -> JD còn mới (<= 7 ngày) thì dùng lại; JD đã extract thì không extract lại
  3. Embedding của JD          -> không encode lại cùng một đoạn văn bản
  4. Điểm rubric               -> cache sống qua các lần chạy
Mỗi thao tác mở một kết nối riêng nên dùng được từ nhiều luồng (asyncio.to_thread).
Chuyển sang Postgres sau này: giữ nguyên tên hàm của lớp Store, chỉ viết lại phần bên trong.
"""
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np

DEFAULT_LOCATION = "Vietnam"

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS cv_versions(
  user_id TEXT, cv_hash TEXT, cv_text TEXT, created_at REAL, PRIMARY KEY(user_id, cv_hash));
CREATE TABLE IF NOT EXISTS profiles(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, cv_hash TEXT, profile_json TEXT, created_at REAL);
CREATE INDEX IF NOT EXISTS idx_profiles_user_cv ON profiles(user_id, cv_hash);
CREATE TABLE IF NOT EXISTS user_titles(
  user_id TEXT PRIMARY KEY, titles_json TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS title_suggestions(
  user_id TEXT, profile_id INTEGER, suggestions_json TEXT, PRIMARY KEY(user_id, profile_id));
CREATE TABLE IF NOT EXISTS jobs(
  job_id TEXT PRIMARY KEY, source TEXT, url TEXT, title TEXT, company TEXT, location TEXT,
  description TEXT, content_hash TEXT, first_seen REAL, last_seen REAL);
CREATE TABLE IF NOT EXISTS title_scrapes(
  scrape_key TEXT PRIMARY KEY, title TEXT, location TEXT, scraped_at REAL, n_jobs INTEGER);
CREATE TABLE IF NOT EXISTS job_titles(
  scrape_key TEXT, job_id TEXT, PRIMARY KEY(scrape_key, job_id));
CREATE TABLE IF NOT EXISTS jds(
  job_id TEXT, content_hash TEXT, version TEXT, extracted_json TEXT, created_at REAL,
  PRIMARY KEY(job_id, content_hash, version));
CREATE TABLE IF NOT EXISTS embeddings(
  text_hash TEXT, model TEXT, dim INTEGER, vector BLOB, PRIMARY KEY(text_hash, model));
CREATE TABLE IF NOT EXISTS rubric_cache(
  key TEXT PRIMARY KEY, user_id TEXT, result_json TEXT, created_at REAL);
"""


def content_hash(text: str) -> str:
    """Hash nội dung, bỏ qua khác biệt về khoảng trắng."""
    return hashlib.sha256(" ".join((text or "").split()).encode()).hexdigest()[:16]


def _nt(s: str) -> str:
    return " ".join((s or "").split()).casefold()


def scrape_key(title: str, location: str | None) -> str:
    """JD phụ thuộc vào (title, địa điểm); không phân biệt hoa thường."""
    return f"{_nt(title)}|{_nt(location or DEFAULT_LOCATION)}"


class Store:
    def __init__(self, path: str = "data/app.db"):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    # ------------------------------------------------------------ 1) CV và profile
    def save_cv(self, user_id: str, cv_text: str) -> str:
        h = content_hash(cv_text)
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO cv_versions VALUES(?,?,?,?)", (user_id, h, cv_text, time.time()))
        return h

    def get_profile(self, user_id: str, cv_hash: str):
        """Trả về (profile_id, profile) mới nhất của CV này, hoặc None."""
        with self._conn() as c:
            r = c.execute("SELECT id, profile_json FROM profiles WHERE user_id=? AND cv_hash=? ORDER BY id DESC LIMIT 1",
                          (user_id, cv_hash)).fetchone()
        return (r["id"], json.loads(r["profile_json"])) if r else None

    def save_profile(self, user_id: str, cv_hash: str, profile: dict) -> int:
        """Trả về profile_id (dùng làm profile_version). Nội dung không đổi thì giữ nguyên id để điểm cũ còn dùng được."""
        dumped = json.dumps(profile, ensure_ascii=False, sort_keys=True)
        with self._conn() as c:
            r = c.execute("SELECT id, profile_json FROM profiles WHERE user_id=? AND cv_hash=? ORDER BY id DESC LIMIT 1",
                          (user_id, cv_hash)).fetchone()
            if r and json.dumps(json.loads(r["profile_json"]), ensure_ascii=False, sort_keys=True) == dumped:
                return r["id"]
            cur = c.execute("INSERT INTO profiles(user_id, cv_hash, profile_json, created_at) VALUES(?,?,?,?)",
                            (user_id, cv_hash, dumped, time.time()))
            return cur.lastrowid

    # ------------------------------------------------------------ titles
    def get_titles(self, user_id: str):
        with self._conn() as c:
            r = c.execute("SELECT titles_json FROM user_titles WHERE user_id=?", (user_id,)).fetchone()
        return json.loads(r["titles_json"]) if r else None

    def save_titles(self, user_id: str, titles: list[str]) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO user_titles VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                      "titles_json=excluded.titles_json, updated_at=excluded.updated_at",
                      (user_id, json.dumps(titles, ensure_ascii=False), time.time()))

    def get_suggestions(self, user_id: str, profile_id: int):
        with self._conn() as c:
            r = c.execute("SELECT suggestions_json FROM title_suggestions WHERE user_id=? AND profile_id=?",
                          (user_id, profile_id)).fetchone()
        return json.loads(r["suggestions_json"]) if r else None

    def save_suggestions(self, user_id: str, profile_id: int, suggestions: list[dict]) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO title_suggestions VALUES(?,?,?)",
                      (user_id, profile_id, json.dumps(suggestions, ensure_ascii=False)))

    # ------------------------------------------------------------ 2) JD
    def title_fresh(self, title: str, location: str | None, days: float = 7) -> bool:
        with self._conn() as c:
            r = c.execute("SELECT scraped_at, n_jobs FROM title_scrapes WHERE scrape_key=?",
                          (scrape_key(title, location),)).fetchone()
        return bool(r and r["n_jobs"] > 0 and time.time() - r["scraped_at"] < days * 86400)

    def save_scrape(self, title: str, location: str | None, jobs: list[dict]) -> bool:
        """Lưu kết quả scrape một (title, location). Kết quả RỖNG không được coi là 'đã làm mới'
        (thường do bị chặn), nên không ghi đè dữ liệu cũ. Trả về True nếu đã lưu."""
        if not jobs:
            return False
        key, now = scrape_key(title, location), time.time()
        with self._conn() as c:
            for j in jobs:
                c.execute(
                    "INSERT INTO jobs(job_id,source,url,title,company,location,description,content_hash,first_seen,last_seen) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET url=excluded.url, title=excluded.title, "
                    "company=excluded.company, location=excluded.location, description=excluded.description, "
                    "content_hash=excluded.content_hash, last_seen=excluded.last_seen",
                    (j["job_id"], j.get("source", "linkedin"), j.get("url"), j.get("title"), j.get("company"),
                     j.get("location"), j["description"], content_hash(j["description"]), now, now))
            c.execute("DELETE FROM job_titles WHERE scrape_key=?", (key,))         # danh sách JD hiện tại của title này
            c.executemany("INSERT OR IGNORE INTO job_titles VALUES(?,?)", [(key, j["job_id"]) for j in jobs])
            c.execute("INSERT INTO title_scrapes VALUES(?,?,?,?,?) ON CONFLICT(scrape_key) DO UPDATE SET "
                      "scraped_at=excluded.scraped_at, n_jobs=excluded.n_jobs",
                      (key, title, location or DEFAULT_LOCATION, now, len(jobs)))
        return True

    def jobs_for_titles(self, titles: list[str], location: str | None) -> list[dict]:
        """JD đã lưu cho các title. Mỗi JD kèm search_titles (các title nó thuộc về)."""
        keys = {scrape_key(t, location): t for t in titles}
        if not keys:
            return []
        marks = ",".join("?" * len(keys))
        with self._conn() as c:
            rows = c.execute(
                "SELECT j.job_id, j.source, j.url, j.title, j.company, j.location, j.description, j.content_hash, jt.scrape_key "
                f"FROM job_titles jt JOIN jobs j ON j.job_id = jt.job_id WHERE jt.scrape_key IN ({marks}) ORDER BY jt.rowid",
                list(keys)).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            d = dict(r)
            t = keys[d.pop("scrape_key")]
            job = out.setdefault(d["job_id"], {**d, "search_titles": []})
            if t not in job["search_titles"]:
                job["search_titles"].append(t)
        for job in out.values():
            job["search_title"] = job["search_titles"][0]
        return list(out.values())

    def get_jd(self, job_id: str, jd_hash: str, version: str):
        with self._conn() as c:
            r = c.execute("SELECT extracted_json FROM jds WHERE job_id=? AND content_hash=? AND version=?",
                          (job_id, jd_hash, version)).fetchone()
        return json.loads(r["extracted_json"]) if r else None

    def save_jd(self, job_id: str, jd_hash: str, version: str, extracted: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO jds VALUES(?,?,?,?,?)",
                      (job_id, jd_hash, version, json.dumps(extracted, ensure_ascii=False), time.time()))

    def pairs_to_refresh(self, older_than_days: float = 7) -> list[tuple[str, str]]:
        """(title, location) đang có người chọn và đã quá hạn, cho cron hàng tuần."""
        with self._conn() as c:
            chosen = {_nt(t) for r in c.execute("SELECT titles_json FROM user_titles") for t in json.loads(r["titles_json"])}
            rows = c.execute("SELECT title, location, scraped_at FROM title_scrapes").fetchall()
        cutoff = time.time() - older_than_days * 86400
        return [(r["title"], r["location"]) for r in rows if _nt(r["title"]) in chosen and r["scraped_at"] < cutoff]

    # ------------------------------------------------------------ 3) embedding
    def encode_with_cache(self, texts: list[str], encode_fn, model: str) -> np.ndarray:
        """encode_fn(list[str]) -> mảng vector. Chỉ gọi cho những đoạn văn bản chưa có trong cache."""
        hashes = [content_hash(t) for t in texts]
        found: dict[str, np.ndarray] = {}
        with self._conn() as c:
            for h in set(hashes):
                r = c.execute("SELECT vector FROM embeddings WHERE text_hash=? AND model=?", (h, model)).fetchone()
                if r:
                    found[h] = np.frombuffer(r["vector"], dtype=np.float32)
        missing = {h: t for h, t in zip(hashes, texts) if h not in found}
        if missing:
            vecs = np.asarray(encode_fn(list(missing.values())), dtype=np.float32)
            with self._conn() as c:
                for h, v in zip(missing, vecs):
                    c.execute("INSERT OR REPLACE INTO embeddings VALUES(?,?,?,?)", (h, model, len(v), v.tobytes()))
                    found[h] = v
        return np.vstack([found[h] for h in hashes])

    # ------------------------------------------------------------ 4) điểm rubric
    def rubric_get(self, key: str):
        with self._conn() as c:
            r = c.execute("SELECT result_json FROM rubric_cache WHERE key=?", (key,)).fetchone()
        return json.loads(r["result_json"]) if r else None

    def rubric_put(self, key: str, value: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO rubric_cache VALUES(?,?,?,?)",
                      (key, key.split(":", 1)[0], json.dumps(value, ensure_ascii=False), time.time()))

    # ------------------------------------------------------------ quyền riêng tư
    def delete_user(self, user_id: str) -> dict:
        """Xóa mọi dữ liệu cá nhân của một người dùng (CV, profile, title, điểm). JD là dữ liệu công khai nên giữ lại."""
        counts = {}
        with self._conn() as c:
            for table in ("cv_versions", "profiles", "user_titles", "title_suggestions", "rubric_cache"):
                counts[table] = c.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,)).rowcount
        return counts



