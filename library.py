"""Local, read-only document catalogue. Each thread owns its SQLite connection."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

IGNORED = re.compile(r"[\s\u200b\u200c\u200d\ufeff\u00ad]+")
FORMATS = ("PDF", "CDR", "AI", "PSD")
EXTENSIONS = tuple("." + name.lower() for name in FORMATS)


def norm(text):
    return IGNORED.sub("", unicodedata.normalize("NFKC", text).casefold())


def terms(query):
    return list(dict.fromkeys(s for part in query.split() if (s := norm(part))))


def connect(path):
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=NORMAL")
    return db


def initialize(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS customers (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, search_name TEXT UNIQUE NOT NULL
        );
        CREATE TABLE IF NOT EXISTS roots (
          id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
          scanned INTEGER, error TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS files (
          id INTEGER PRIMARY KEY, root INTEGER NOT NULL REFERENCES roots ON DELETE CASCADE,
          path TEXT NOT NULL, key TEXT NOT NULL UNIQUE, folder TEXT NOT NULL, name TEXT NOT NULL,
          kind TEXT NOT NULL, modified INTEGER NOT NULL, size INTEGER NOT NULL,
          state TEXT NOT NULL DEFAULT 'pending', note TEXT NOT NULL DEFAULT '',
          path_text TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS contents (
          file_id INTEGER PRIMARY KEY REFERENCES files ON DELETE CASCADE,
          body TEXT NOT NULL, pages TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS visuals (
          file_id INTEGER NOT NULL REFERENCES files ON DELETE CASCADE,
          page INTEGER NOT NULL, feature BLOB NOT NULL, PRIMARY KEY(file_id,page)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS artwork (
          file_id INTEGER NOT NULL REFERENCES files ON DELETE CASCADE, page INTEGER NOT NULL,
          part INTEGER NOT NULL, bounds TEXT NOT NULL, feature BLOB NOT NULL, raw TEXT NOT NULL,
          PRIMARY KEY(file_id,page,part)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS inspection (
          file_id INTEGER PRIMARY KEY REFERENCES files ON DELETE CASCADE, source TEXT NOT NULL,
          checked INTEGER NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS discard_art AFTER UPDATE OF modified,size,path ON files
        BEGIN
          DELETE FROM artwork WHERE file_id=NEW.id;
          DELETE FROM inspection WHERE file_id=NEW.id;
        END;
        CREATE INDEX IF NOT EXISTS by_root ON files(root);
        CREATE INDEX IF NOT EXISTS by_date ON files(modified DESC);
        CREATE INDEX IF NOT EXISTS by_kind ON files(kind);
        CREATE INDEX IF NOT EXISTS by_state ON files(state);
        CREATE TRIGGER IF NOT EXISTS file_changed AFTER UPDATE OF modified,size,path ON files
        BEGIN
          DELETE FROM contents WHERE file_id=NEW.id;
        END;
        CREATE TRIGGER IF NOT EXISTS pages_changed AFTER UPDATE OF modified,size,path ON files
        BEGIN
          DELETE FROM visuals WHERE file_id=NEW.id;
        END;
    """)
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        with db:
            db.execute("UPDATE files SET state='pending' WHERE state!='pending'")
            db.execute("PRAGMA user_version=1")
    with db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(roots)")}
        if "customer_id" not in columns:
            db.execute("ALTER TABLE roots ADD COLUMN customer_id INTEGER REFERENCES customers(id) ON DELETE CASCADE")
        if "synced" not in columns:
            db.execute("ALTER TABLE roots ADD COLUMN synced INTEGER")
        for root in db.execute("SELECT * FROM roots WHERE customer_id IS NULL").fetchall():
            name = unique_name(db, root["path"])
            cid = db.execute("INSERT INTO customers(name,search_name) VALUES(?,?)", (name,norm(name))).lastrowid
            db.execute("UPDATE roots SET customer_id=? WHERE id=?", (cid, root["id"]))
        db.execute("CREATE INDEX IF NOT EXISTS by_customer ON roots(customer_id)")
        db.execute("PRAGMA user_version=2")
    return db


def unique_name(db, path):
    base = (os.path.basename(path) or path)[:60]
    name, i = base, 1
    while db.execute("SELECT 1 FROM customers WHERE search_name=?", (norm(name),)).fetchone():
        i += 1
        name = f"{base} ({i})"
    return name


def save_customer(db, name, folders, customer_id=None):
    """Validate the complete selection first. Unchanged folders keep their page indexes."""
    name = name.strip()
    if not norm(name) or len(name) > 100:
        raise ValueError("请填写 1 到 100 个字符的客户名称。")
    existing = db.execute("SELECT id FROM customers WHERE search_name=?", (norm(name),)).fetchone()
    if existing and existing[0] != customer_id:
        raise ValueError("已有同名客户，请使用其他名称或编辑该客户。")
    if customer_id is not None and not db.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone():
        raise ValueError("该客户已被移除。")
    old = {os.path.normcase(r["path"]): r for r in db.execute("SELECT * FROM roots WHERE customer_id=?", (customer_id,))}
    reserved = [r[0] for r in db.execute("SELECT path FROM roots WHERE customer_id IS NOT ?", (customer_id,))]
    chosen = {}
    for folder in folders:
        if not folder:
            raise ValueError("请选择有效的文件夹。")
        path = os.path.abspath(folder)
        if os.path.normcase(path) not in old:
            path = os.path.realpath(path)
            if not os.path.isdir(path):
                raise ValueError("无法访问文件夹，请检查磁盘和访问权限。\n" + path)
        key = os.path.normcase(path)
        for other in reserved:
            alt = os.path.normcase(other)
            left, right = (s.rstrip(os.sep)+os.sep for s in (key, alt))
            if left.startswith(right) or right.startswith(left):
                raise ValueError("文件夹重复或互相包含，请调整选择。\n" + path + "\n" + other)
        chosen[key] = path
        reserved.append(path)
    if not chosen:
        raise ValueError("请至少选择一个文件夹。")
    with db:
        if customer_id is None:
            customer_id = db.execute("INSERT INTO customers(name,search_name) VALUES(?,?)",
                                     (name, norm(name))).lastrowid
        else:
            db.execute("UPDATE customers SET name=?,search_name=? WHERE id=?", (name,norm(name),customer_id))
        for key, row in old.items():
            if key not in chosen:
                db.execute("DELETE FROM roots WHERE id=?", (row["id"],))
        for key, path in chosen.items():
            if key not in old:
                db.execute("INSERT INTO roots(customer_id,path) VALUES(?,?)", (customer_id,path))
    return customer_id


def remove_customer(db, customer_id):
    with db:
        db.execute("DELETE FROM customers WHERE id=?", (customer_id,))


def add_root(db, folder):
    cid = save_customer(db, unique_name(db, os.path.abspath(folder)), [folder])
    return db.execute("SELECT id FROM roots WHERE customer_id=?", (cid,)).fetchone()[0]


def forget(db, root_id):
    with db:
        db.execute("DELETE FROM roots WHERE id=?", (root_id,))
        db.execute("DELETE FROM customers WHERE NOT EXISTS (SELECT 1 FROM roots WHERE customer_id=customers.id)")


def _scope(root_id=None, customer_id=None):
    if root_id is not None and customer_id is not None:
        return " AND root=? AND root IN (SELECT id FROM roots WHERE customer_id=?)", (root_id, customer_id)
    if root_id is not None:
        return " AND root=?", (root_id,)
    if customer_id is not None:
        return " AND root IN (SELECT id FROM roots WHERE customer_id=?)", (customer_id,)
    return "", ()


def retry(db, file_id=None, root_id=None, customer_id=None):
    with db:
        if file_id is not None:
            db.execute("UPDATE files SET state='pending', note='' WHERE id=?", (file_id,))
        else:
            clause, params = _scope(root_id, customer_id)
            db.execute("UPDATE files SET state='pending', note='' WHERE state='warn'"+clause, params)


def counts(db, root_id=None, customer_id=None):
    clause, params = _scope(root_id, customer_id)
    return db.execute("""
        SELECT count(*) total, count(*) FILTER(WHERE kind='PDF') pdf,
         count(*) FILTER(WHERE kind='AI') ai, count(*) FILTER(WHERE kind='PSD') psd,
         count(*) FILTER(WHERE kind='CDR') cdr, count(*) FILTER(WHERE state='warn') warn,
         count(*) FILTER(WHERE state='pending') pending FROM files WHERE 1
    """ + clause, params).fetchone()


def discover(db, root, cancelled, report):
    """Publish paths in batches before extracting. Only a complete traversal can prune."""
    rid, base = root["id"], root["path"]
    errors = []
    total = 0

    def problem(exc):
        if len(errors) < 3:
            errors.append(str(exc)[:240])

    db.execute("CREATE TEMP TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY) WITHOUT ROWID")
    db.execute("DELETE FROM seen")
    batch = []

    def flush():
        if batch:
            with db:
                db.executemany("INSERT OR IGNORE INTO seen VALUES(?)", [(item[2],) for item in batch])
                db.executemany("""
                   INSERT INTO files(root,path,key,folder,name,kind,modified,size,path_text)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET path=excluded.path, name=excluded.name,
                    folder=excluded.folder, path_text=excluded.path_text, size=excluded.size,
                    modified=excluded.modified, state='pending', note=''
                   WHERE files.modified!=excluded.modified OR files.size!=excluded.size
                      OR files.path!=excluded.path
                """, batch)
            batch.clear()
            report("正在查找文件", total, 0, base)

    report("正在查找文件", 0, 0, base)
    for parent, dirs, names in os.walk(base, onerror=problem):
        if cancelled.is_set():
            return False
        dirs[:] = [d for d in dirs if d.casefold() not in ("$recycle.bin", "system volume information")
                   and not os.path.isjunction(os.path.join(parent, d))
                   and not os.path.islink(os.path.join(parent, d))]
        for name in names:
            if cancelled.is_set():
                return False
            if not name.lower().endswith(EXTENSIONS) or name.startswith("~$"):
                continue
            path = os.path.join(parent, name)
            try:
                if os.path.islink(path):
                    continue
                stat = os.stat(path)
            except OSError as exc:
                problem(exc)
                continue
            batch.append((rid, path, os.path.normcase(path), parent, name, name.rsplit(".",1)[-1].upper(),
                          stat.st_mtime_ns, stat.st_size, norm(path)))
            total += 1
            if len(batch) >= 500:
                flush()
    flush()
    if cancelled.is_set():
        return False
    if not os.path.isdir(base) and not errors:
        errors.append("无法连接该目录，已保留上次的记录。")
    with db:
        if not errors:
            db.execute("DELETE FROM files WHERE root=? AND NOT EXISTS "
                       "(SELECT 1 FROM seen WHERE seen.key=files.key)", (rid,))
        db.execute("UPDATE roots SET scanned=?, error=? WHERE id=?",
                   (int(time.time()), "\n".join(errors), rid))
    return not errors


def save_pages(db, row, pages, note, images=(), details=None):
    """Discard the result if the source changed while we were reading it."""
    try:
        stat = os.stat(row["path"])
        if (row["modified"], row["size"]) != (stat.st_mtime_ns, stat.st_size):
            return
    except OSError:
        return
    pages = [(n, s.strip()) for n, s in pages if s and s.strip()]
    if not pages and not note:
        note = "未识别到正文，仍可按图片查找。" if images else "未识别到正文，仍可按文件名和路径查找。"
    with db:
        db.execute("INSERT OR REPLACE INTO contents(file_id,body,pages) VALUES(?,?,?)",
                   (row["id"], "\n".join(norm(s) for n, s in pages),
                    json.dumps(pages, ensure_ascii=False)))
        db.execute("UPDATE files SET state=?, note=? WHERE id=?",
                   ("warn" if note else "ok", note, row["id"]))
        db.execute("DELETE FROM visuals WHERE file_id=?", (row["id"],))
        db.executemany("INSERT OR REPLACE INTO visuals VALUES(?,?,?)",
                       [(row["id"], n, f) for n, f in images])
        db.execute("DELETE FROM artwork WHERE file_id=?", (row["id"],))
        db.execute("DELETE FROM inspection WHERE file_id=?", (row["id"],))
        if details:
            db.execute("INSERT OR REPLACE INTO inspection VALUES(?,?,?)",
                       (row["id"],details["source"],int(time.time())))
            db.executemany("INSERT OR REPLACE INTO artwork VALUES(?,?,?,?,?,?)",
                           [(row["id"], n, i, json.dumps(bounds), f, text)
                            for n,i,bounds,f,text in details["parts"]])


@dataclass
class Hit:
    data: dict
    page: int = 1
    snippet: str = ""
    source: str = ""
    matches: int = 1
    score: float | None = None
    part: int = 0


def snippet(raw, term):
    text = " ".join(raw.split())
    pos = norm(text).find(term)
    if pos < 0:
        return text[:140]
    # Translate the match in compacted text back to the spaced display string.
    offset = 0
    start = 0
    for start, char in enumerate(text):
        offset += len(norm(char))
        if offset > pos:
            break
    left, right = max(0, start - 24), start + len(term) + 58
    return ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")


def describe(db, row, words, content_only):
    hit = Hit(dict(row), matches=row["matches"])
    if "score" in row.keys():
        hit.score, hit.page, hit.part = row["score"], row["best_page"], row["best_part"]
        return hit
    if not words:
        return hit
    # Prefer a matching page, even when the customer name also appears in the path.
    packed = db.execute("SELECT pages FROM contents WHERE file_id=?", (row["id"],)).fetchone()
    if packed:
        best = None
        score = 0
        for number, raw in json.loads(packed[0]):
            compact = norm(raw)
            found = [w for w in words if w in compact]
            points = sum(1 if w in row["path_text"] else len(words)+1 for w in found)
            # PSD page 1 also contains text from all artboards. Prefer a
            # specific board on an equal match to open the actual design.
            board_match = (row["kind"] == "PSD" and number > 1 and best and best[0] == 1
                           and points == score and points > 0)
            if points > score or board_match:
                word = next((w for w in found if w not in row["path_text"]), found[0])
                best = number, raw, word
                score = points
            if len(found) == len(words) and not (row["kind"] == "PSD" and number == 1):
                break
        if best:
            number, raw, word = best
            where = f"内嵌图 {number}" if row["render_source"] == "embedded" else f"第 {number} 页"
            hit.page, hit.snippet, hit.source = number, snippet(raw, word), where
            if row["kind"] in ("CDR","AI","PSD"):
                pieces = db.execute("SELECT part,raw FROM artwork WHERE file_id=? AND page=?",
                                    (row["id"], number))
                inside = [(sum(w in norm(s) for w in words), -i, s) for i,s in pieces if word in norm(s)]
                if inside:
                    _, index, text = max(inside)
                    hit.part = -index
                    hit.source += f" · 分稿 {hit.part}"
                    hit.snippet = snippet(text, word)
            return hit
    if not content_only:
        if any(w in norm(row["name"]) for w in words):
            hit.source = "文件名"
        elif any(w in norm(row["customer_name"]) for w in words):
            hit.source = "客户"
        else:
            hit.source = "目录"
    return hit


class VisualRanking:
    """Only the query thread owns this in-memory ranking. Compare each page once per query."""
    def __init__(self):
        self.source = self.version = self.query = None

    def update(self, db, image, cancelled):
        if not image:
            if self.source:
                self.source = self.version = self.query = None
                db.execute("DROP TABLE IF EXISTS temp.ranked")
            return
        from visual import feature, rank
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if image == self.source and self.version == version:
            return
        target = self.query if image == self.source else feature(image)
        best = {}
        cursor = db.execute("SELECT file_id, page, feature, 0 FROM visuals UNION ALL "
                            "SELECT file_id, page, feature, part FROM artwork")
        while items := cursor.fetchmany(256):
            if cancelled():
                raise InterruptedError("已切换搜索")
            scores = rank(target, [r[2] for r in items])
            for (fid, page, _, part), score in zip(items, scores, strict=True):
                if fid not in best or score > best[fid][1]:
                    best[fid] = (page, float(score), part)
        with db:
            db.execute("CREATE TEMP TABLE IF NOT EXISTS ranked("
                       "fid INTEGER PRIMARY KEY, best_page INTEGER, score REAL, best_part INTEGER)")
            db.execute("DELETE FROM ranked")
            db.executemany("INSERT INTO ranked VALUES(?,?,?,?)",
                           ((fid, *values) for fid, values in best.items()))
        self.source, self.version, self.query = image, version, target


def search(db, query="", kind="", root_id=None, grouped=False, sort=0, offset=0, limit=60,
           content_only=False, visual=False, customer_id=None):
    words, filters, params = terms(query), [], []
    if root_id is not None:
        filters.append("root=?")
        params.append(root_id)
    if customer_id is not None:
        filters.append("rt.customer_id=?")
        params.append(customer_id)
    if kind in FORMATS:
        filters.append("kind=?")
        params.append(kind)
    elif kind == "warn":
        filters.append("state='warn'")
    elif kind == "pending":
        filters.append("state='pending'")
    for word in words:
        if content_only:
            filters.append("instr(c.body,?)>0")
            params.append(word)
        else:
            filters.append("(instr(f.path_text,?)>0 OR instr(c.body,?)>0 OR instr(cu.search_name,?)>0)")
            params.extend((word, word, word))
    join = " LEFT JOIN contents c ON c.file_id=f.id" if words else ""
    condition = " WHERE " + " AND ".join(filters) if filters else ""
    order = ("modified DESC, id DESC", "modified, id", "name COLLATE NOCASE, id")[sort]
    fields = "f.*,cu.name customer_name,inspection.source render_source"
    join += " LEFT JOIN inspection ON inspection.file_id=f.id"
    join += " JOIN roots rt ON rt.id=f.root JOIN customers cu ON cu.id=rt.customer_id"
    if visual:
        order = "score DESC, modified DESC, id DESC"
        join += " JOIN temp.ranked r ON r.fid=f.id"
        fields += ", r.score, r.best_page, r.best_part"
    match_sql = "SELECT " + fields + " FROM files f" + join + condition
    if grouped:
        match_sql = f"""SELECT * FROM (SELECT t.*, COUNT(*) OVER(PARTITION BY folder) matches,
          ROW_NUMBER() OVER(PARTITION BY folder ORDER BY {order}) rn FROM ({match_sql}) t)
          WHERE rn=1"""
    else:
        match_sql = "SELECT t.*, 1 matches FROM (" + match_sql + ") t"
    sql = f"SELECT *, COUNT(*) OVER() total FROM ({match_sql}) ORDER BY {order} LIMIT ? OFFSET ?"
    rows = db.execute(sql, (*params, limit, offset)).fetchall()
    hits = [describe(db, row, words, content_only) for row in rows]
    return hits, rows[0]["total"] if rows else 0
