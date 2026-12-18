"""
database.py
Capa de acceso a datos SQLite para el sistema de aforo vehicular.

Tablas:
- cameras   : cámaras IP configuradas
- lines     : líneas virtuales de conteo por cámara
- counts    : registros históricos de cruces
- settings  : configuración global persistida

El acceso es thread-safe usando un lock y conexiones por operación
(check_same_thread=False), adecuado para el modelo multi-hilo de las cámaras.
"""

import sqlite3
import threading
from datetime import datetime, date
from typing import List, Dict, Optional, Any

import config

_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    """Crea las tablas si no existen."""
    with _lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cameras (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                name              TEXT NOT NULL,
                url               TEXT NOT NULL,
                active            INTEGER NOT NULL DEFAULT 1,
                created_at        TEXT NOT NULL,
                roi_points        TEXT,
                ptz_capable       INTEGER NOT NULL DEFAULT 0,
                control_protocol  TEXT NOT NULL DEFAULT 'none',
                control_config    TEXT
            );

            CREATE TABLE IF NOT EXISTS aforos (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_id      INTEGER NOT NULL,
                name           TEXT NOT NULL,
                interseccion   TEXT,
                tipo           TEXT,
                carriles       TEXT,
                anchos_via     TEXT,
                notas          TEXT,
                foto_path      TEXT,
                active         INTEGER NOT NULL DEFAULT 0,
                started_at     TEXT,
                ended_at       TEXT,
                created_at     TEXT NOT NULL,
                FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS lines (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_id   INTEGER NOT NULL,
                name        TEXT NOT NULL,
                x1          INTEGER NOT NULL,
                y1          INTEGER NOT NULL,
                x2          INTEGER NOT NULL,
                y2          INTEGER NOT NULL,
                movement    TEXT NOT NULL DEFAULT 'RECTO',
                count_side  TEXT NOT NULL DEFAULT 'AMBOS',
                source      TEXT NOT NULL DEFAULT 'manual',
                created_at  TEXT NOT NULL,
                FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS line_pairs (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_id      INTEGER NOT NULL,
                name           TEXT NOT NULL,
                movement       TEXT NOT NULL DEFAULT 'GIRO_IZQ',
                entry_line_id  INTEGER NOT NULL,
                exit_line_id   INTEGER NOT NULL,
                virtual_line_id INTEGER NOT NULL,
                max_seconds    INTEGER NOT NULL DEFAULT 15,
                created_at     TEXT NOT NULL,
                FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE CASCADE,
                FOREIGN KEY (entry_line_id) REFERENCES lines(id) ON DELETE CASCADE,
                FOREIGN KEY (exit_line_id) REFERENCES lines(id) ON DELETE CASCADE,
                FOREIGN KEY (virtual_line_id) REFERENCES lines(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS counts (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   TEXT NOT NULL,
                camera_id   INTEGER NOT NULL,
                line_id     INTEGER NOT NULL,
                class_name  TEXT NOT NULL,
                direction   TEXT NOT NULL,
                count       INTEGER NOT NULL DEFAULT 1,
                synced      INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_counts_ts ON counts(timestamp);
            CREATE INDEX IF NOT EXISTS idx_counts_cam ON counts(camera_id);
            CREATE INDEX IF NOT EXISTS idx_counts_synced ON counts(synced);

            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )
        try:
            conn.execute("ALTER TABLE counts ADD COLUMN synced INTEGER NOT NULL DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE cameras ADD COLUMN roi_points TEXT")
            conn.commit()
        except sqlite3.OperationalError:
            pass
        for ddl in (
            "ALTER TABLE cameras ADD COLUMN ptz_capable INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE cameras ADD COLUMN control_protocol TEXT NOT NULL DEFAULT 'none'",
            "ALTER TABLE cameras ADD COLUMN control_config TEXT",
            "ALTER TABLE lines ADD COLUMN count_side TEXT NOT NULL DEFAULT 'AMBOS'",
            "ALTER TABLE lines ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'",
            "ALTER TABLE lines ADD COLUMN aforo_id INTEGER",
            "ALTER TABLE counts ADD COLUMN aforo_id INTEGER",
            "ALTER TABLE counts ADD COLUMN line_name TEXT",
            "ALTER TABLE counts ADD COLUMN movement TEXT",
        ):
            try:
                conn.execute(ddl)
                conn.commit()
            except sqlite3.OperationalError:
                pass
        _migrate_aforos(conn)
    _load_settings()


def _migrate_aforos(conn: sqlite3.Connection) -> None:
    """Asigna líneas y conteos previos a un aforo por cámara y copia el
    nombre/movimiento de cada línea en sus conteos. Es idempotente."""
    now = datetime.now().isoformat()
    for cam in conn.execute("SELECT id, name FROM cameras").fetchall():
        cam_id = cam["id"]
        has_orphans = conn.execute(
            "SELECT 1 FROM lines WHERE camera_id = ? AND aforo_id IS NULL "
            "UNION ALL SELECT 1 FROM counts WHERE camera_id = ? AND aforo_id IS NULL LIMIT 1",
            (cam_id, cam_id),
        ).fetchone()
        if not has_orphans:
            continue
        has_active = conn.execute(
            "SELECT 1 FROM aforos WHERE camera_id = ? AND active = 1", (cam_id,)
        ).fetchone()
        cur = conn.execute(
            "INSERT INTO aforos(camera_id, name, active, started_at, created_at) "
            "VALUES(?, ?, ?, ?, ?)",
            (cam_id, f"{cam['name']} (datos anteriores)", 0 if has_active else 1, now, now),
        )
        aforo_id = cur.lastrowid
        conn.execute("UPDATE lines SET aforo_id = ? WHERE camera_id = ? AND aforo_id IS NULL",
                     (aforo_id, cam_id))
        conn.execute("UPDATE counts SET aforo_id = ? WHERE camera_id = ? AND aforo_id IS NULL",
                     (aforo_id, cam_id))
    conn.execute("""
        UPDATE counts SET
            line_name = (SELECT name FROM lines WHERE lines.id = counts.line_id),
            movement = (SELECT movement FROM lines WHERE lines.id = counts.line_id)
        WHERE line_name IS NULL
    """)
    conn.commit()


# ---------------------------------------------------------------------------
# Settings persistidos
# ---------------------------------------------------------------------------
def _load_settings() -> None:
    with _lock, _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    mapping = {r["key"]: r["value"] for r in rows}
    if not mapping:
        return

    def _as_int(key):
        return int(mapping[key]) if key in mapping and mapping[key] not in (None, "None", "") else None

    def _as_float(key):
        return float(mapping[key]) if key in mapping and mapping[key] not in (None, "None", "") else None

    import ast

    def _as_literal(key):
        if key not in mapping or mapping[key] in (None, "None", ""):
            return None
        try:
            return ast.literal_eval(mapping[key])
        except Exception:
            return None

    active_classes = None
    parsed = _as_literal("active_classes")
    if isinstance(parsed, (list, tuple)):
        active_classes = [int(x) for x in parsed]

    class_confidence = None
    parsed = _as_literal("class_confidence")
    if isinstance(parsed, dict):
        class_confidence = parsed

    config.settings.update(
        confidence=_as_float("confidence"),
        model_size=mapping.get("model_size"),
        target_fps=_as_int("target_fps"),
        device=mapping.get("device"),
        iou=_as_float("iou"),
        imgsz=_as_int("imgsz"),
        class_confidence=class_confidence,
        track_activation_threshold=_as_float("track_activation_threshold"),
        lost_track_buffer=_as_int("lost_track_buffer"),
        minimum_consecutive_frames=_as_int("minimum_consecutive_frames"),
        display_fps=_as_int("display_fps"),
        stream_quality=_as_int("stream_quality"),
        stream_resolution=mapping.get("stream_resolution"),
        reconnect_delay=_as_int("reconnect_delay"),
        data_retention_days=_as_int("data_retention_days"),
        active_classes=active_classes,
    )


def save_settings(data: Dict[str, Any]) -> None:
    with _lock, _connect() as conn:
        for key, value in data.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
        conn.commit()


# ---------------------------------------------------------------------------
# Cámaras
# ---------------------------------------------------------------------------
def get_cameras(only_active: bool = False) -> List[Dict]:
    q = "SELECT * FROM cameras"
    if only_active:
        q += " WHERE active = 1"
    q += " ORDER BY id"
    with _lock, _connect() as conn:
        rows = conn.execute(q).fetchall()
    return [dict(r) for r in rows]


def get_camera(camera_id: int) -> Optional[Dict]:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
    return dict(row) if row else None


def create_camera(name: str, url: str, active: bool = True,
                   ptz_capable: bool = False, control_protocol: str = "none",
                   control_config: Optional[str] = None) -> Dict:
    with _lock, _connect() as conn:
        cur = conn.execute(
            """INSERT INTO cameras(name, url, active, created_at, ptz_capable,
                                    control_protocol, control_config)
               VALUES(?, ?, ?, ?, ?, ?, ?)""",
            (name, url, 1 if active else 0, datetime.now().isoformat(),
             1 if ptz_capable else 0, control_protocol, control_config),
        )
        conn.commit()
        cid = cur.lastrowid
    return get_camera(cid)


def update_camera(camera_id: int, name: str = None, url: str = None,
                  active: bool = None, ptz_capable: bool = None,
                  control_protocol: str = None,
                  control_config: Optional[str] = None) -> Optional[Dict]:
    cam = get_camera(camera_id)
    if not cam:
        return None
    name = name if name is not None else cam["name"]
    url = url if url is not None else cam["url"]
    active = active if active is not None else bool(cam["active"])
    ptz_capable = ptz_capable if ptz_capable is not None else bool(cam["ptz_capable"])
    control_protocol = control_protocol if control_protocol is not None else cam["control_protocol"]
    control_config = control_config if control_config is not None else cam["control_config"]
    with _lock, _connect() as conn:
        conn.execute(
            """UPDATE cameras SET name=?, url=?, active=?, ptz_capable=?,
                                   control_protocol=?, control_config=?
               WHERE id=?""",
            (name, url, 1 if active else 0, 1 if ptz_capable else 0,
             control_protocol, control_config, camera_id),
        )
        conn.commit()
    return get_camera(camera_id)


def delete_camera(camera_id: int) -> bool:
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM lines WHERE camera_id = ?", (camera_id,))
        cur = conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
        conn.commit()
    return cur.rowcount > 0


def get_roi(camera_id: int) -> List[List[int]]:
    """Polígono de la zona de interés (ROI) de una cámara, o [] si no tiene."""
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT roi_points FROM cameras WHERE id = ?", (camera_id,)
        ).fetchone()
    if not row or not row["roi_points"]:
        return []
    try:
        import json
        return json.loads(row["roi_points"])
    except Exception:
        return []


def set_roi(camera_id: int, points: List[List[int]]) -> None:
    import json
    value = json.dumps(points) if points else None
    with _lock, _connect() as conn:
        conn.execute("UPDATE cameras SET roi_points = ? WHERE id = ?", (value, camera_id))
        conn.commit()


# ---------------------------------------------------------------------------
# Aforos (levantamientos por intersección)
# ---------------------------------------------------------------------------
AFORO_FIELDS = ("name", "interseccion", "tipo", "carriles", "anchos_via", "notas")


def get_aforos(camera_id: Optional[int] = None) -> List[Dict]:
    q = "SELECT * FROM aforos"
    params: List[Any] = []
    if camera_id is not None:
        q += " WHERE camera_id = ?"
        params.append(camera_id)
    q += " ORDER BY id DESC"
    with _lock, _connect() as conn:
        rows = conn.execute(q, params).fetchall()
    return [dict(r) for r in rows]


def get_aforo(aforo_id: int) -> Optional[Dict]:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM aforos WHERE id = ?", (aforo_id,)).fetchone()
    return dict(row) if row else None


def get_active_aforo(camera_id: int) -> Optional[Dict]:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM aforos WHERE camera_id = ? AND active = 1", (camera_id,)
        ).fetchone()
    return dict(row) if row else None


def create_aforo(camera_id: int, activate: bool = True, **fields) -> Dict:
    now = datetime.now().isoformat()
    values = {k: fields.get(k) for k in AFORO_FIELDS}
    with _lock, _connect() as conn:
        if activate:
            conn.execute(
                "UPDATE aforos SET active = 0, ended_at = COALESCE(ended_at, ?) "
                "WHERE camera_id = ? AND active = 1",
                (now, camera_id),
            )
        cur = conn.execute(
            "INSERT INTO aforos(camera_id, name, interseccion, tipo, carriles, anchos_via, "
            "notas, active, started_at, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (camera_id, values["name"], values["interseccion"], values["tipo"],
             values["carriles"], values["anchos_via"], values["notas"],
             1 if activate else 0, now if activate else None, now),
        )
        conn.commit()
        aid = cur.lastrowid
    return get_aforo(aid)


def update_aforo(aforo_id: int, **fields) -> Optional[Dict]:
    current = get_aforo(aforo_id)
    if not current:
        return None
    values = {k: fields[k] if k in fields else current[k] for k in AFORO_FIELDS}
    with _lock, _connect() as conn:
        conn.execute(
            "UPDATE aforos SET name=?, interseccion=?, tipo=?, carriles=?, anchos_via=?, notas=? "
            "WHERE id=?",
            (values["name"], values["interseccion"], values["tipo"], values["carriles"],
             values["anchos_via"], values["notas"], aforo_id),
        )
        conn.commit()
    return get_aforo(aforo_id)


def activate_aforo(aforo_id: int) -> Optional[Dict]:
    aforo = get_aforo(aforo_id)
    if not aforo:
        return None
    now = datetime.now().isoformat()
    with _lock, _connect() as conn:
        conn.execute(
            "UPDATE aforos SET active = 0, ended_at = COALESCE(ended_at, ?) "
            "WHERE camera_id = ? AND active = 1 AND id != ?",
            (now, aforo["camera_id"], aforo_id),
        )
        conn.execute(
            "UPDATE aforos SET active = 1, ended_at = NULL, "
            "started_at = COALESCE(started_at, ?) WHERE id = ?",
            (now, aforo_id),
        )
        conn.commit()
    return get_aforo(aforo_id)


def set_aforo_photo(aforo_id: int, path: str) -> None:
    with _lock, _connect() as conn:
        conn.execute("UPDATE aforos SET foto_path = ? WHERE id = ?", (path, aforo_id))
        conn.commit()


# ---------------------------------------------------------------------------
# Líneas
# ---------------------------------------------------------------------------
def get_lines(camera_id: int) -> List[Dict]:
    """Líneas "reales" (dibujadas a mano) de una cámara.

    Excluye las líneas virtuales que crea un line_pair para acumular sus
    conteos confirmados: no tienen geometría real, así que no deben
    evaluarse como sv.LineZone (magnitud cero) ni mostrarse en el editor.
    """
    active = get_active_aforo(camera_id)
    if not active:
        return []
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM lines WHERE camera_id = ? AND aforo_id = ? AND source != 'pair' "
            "ORDER BY id",
            (camera_id, active["id"]),
        ).fetchall()
    return [dict(r) for r in rows]


def get_line(line_id: int) -> Optional[Dict]:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM lines WHERE id = ?", (line_id,)).fetchone()
    return dict(row) if row else None


def create_line(camera_id: int, name: str, x1: int, y1: int, x2: int, y2: int,
                movement: str = "RECTO", count_side: str = "AMBOS",
                source: str = "manual") -> Dict:
    active = get_active_aforo(camera_id)
    if not active:
        raise ValueError("La cámara no tiene un aforo activo; crea un aforo antes de dibujar líneas")
    with _lock, _connect() as conn:
        cur = conn.execute(
            "INSERT INTO lines(camera_id, aforo_id, name, x1, y1, x2, y2, movement, count_side, source, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (camera_id, active["id"], name, x1, y1, x2, y2, movement, count_side, source,
             datetime.now().isoformat()),
        )
        conn.commit()
        lid = cur.lastrowid
    return get_line(lid)


def update_line(line_id: int, **kwargs) -> Optional[Dict]:
    line = get_line(line_id)
    if not line:
        return None
    fields = {}
    for key in ("name", "x1", "y1", "x2", "y2", "movement", "count_side"):
        fields[key] = kwargs[key] if kwargs.get(key) is not None else line[key]
    with _lock, _connect() as conn:
        conn.execute(
            "UPDATE lines SET name=?, x1=?, y1=?, x2=?, y2=?, movement=?, count_side=? WHERE id=?",
            (fields["name"], fields["x1"], fields["y1"], fields["x2"],
             fields["y2"], fields["movement"], fields["count_side"], line_id),
        )
        conn.commit()
    return get_line(line_id)


def delete_line(line_id: int) -> bool:
    # SQLite FK enforcement no está activado (PRAGMA foreign_keys off por
    # defecto, igual que el resto de FKs "documentales" de este esquema), así
    # que si esta línea es entrada/salida de algún par hay que borrar ese par
    # (y su línea virtual) a mano para no dejar un line_pairs huérfano.
    with _lock, _connect() as conn:
        dependent = conn.execute(
            "SELECT id FROM line_pairs WHERE entry_line_id = ? OR exit_line_id = ?",
            (line_id, line_id),
        ).fetchall()
    for row in dependent:
        delete_line_pair(row["id"])

    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM lines WHERE id = ?", (line_id,))
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Pares de líneas (entrada + salida) - giros confirmados por tracker_id
# ---------------------------------------------------------------------------
def get_line_pairs(camera_id: int) -> List[Dict]:
    active = get_active_aforo(camera_id)
    if not active:
        return []
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM line_pairs WHERE camera_id = ? AND entry_line_id IN "
            "(SELECT id FROM lines WHERE aforo_id = ?) ORDER BY id",
            (camera_id, active["id"]),
        ).fetchall()
    return [dict(r) for r in rows]


def get_line_pair(pair_id: int) -> Optional[Dict]:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM line_pairs WHERE id = ?", (pair_id,)).fetchone()
    return dict(row) if row else None


def create_line_pair(camera_id: int, name: str, movement: str,
                      entry_line_id: int, exit_line_id: int,
                      max_seconds: int = 15) -> Dict:
    """Crea el par y, junto con él, la línea virtual donde se acumulan sus
    conteos confirmados (sin geometría real: no se evalúa como sv.LineZone)."""
    with _lock, _connect() as conn:
        entry = conn.execute("SELECT camera_id FROM lines WHERE id = ?", (entry_line_id,)).fetchone()
        exitl = conn.execute("SELECT camera_id FROM lines WHERE id = ?", (exit_line_id,)).fetchone()
        if not entry or not exitl or entry["camera_id"] != camera_id or exitl["camera_id"] != camera_id:
            raise ValueError("entry_line_id/exit_line_id deben pertenecer a la misma cámara")
        cur = conn.execute(
            "INSERT INTO lines(camera_id, aforo_id, name, x1, y1, x2, y2, movement, count_side, source, created_at) "
            "VALUES(?, (SELECT aforo_id FROM lines WHERE id = ?), ?, 0, 0, 0, 0, ?, 'AMBOS', 'pair', ?)",
            (camera_id, entry_line_id, name, movement, datetime.now().isoformat()),
        )
        virtual_line_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO line_pairs(camera_id, name, movement, entry_line_id, exit_line_id, "
            "virtual_line_id, max_seconds, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (camera_id, name, movement, entry_line_id, exit_line_id, virtual_line_id,
             max_seconds, datetime.now().isoformat()),
        )
        conn.commit()
        pid = cur.lastrowid
    return get_line_pair(pid)


def delete_line_pair(pair_id: int) -> bool:
    pair = get_line_pair(pair_id)
    if not pair:
        return False
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM line_pairs WHERE id = ?", (pair_id,))
        # Borra también su línea virtual (y por cascada sus counts asociados
        # no se tocan: counts.line_id no tiene ON DELETE CASCADE, quedan como
        # historial con line_name resuelto vía LEFT JOIN al momento de leer).
        conn.execute("DELETE FROM lines WHERE id = ?", (pair["virtual_line_id"],))
        conn.commit()
    return True


# ---------------------------------------------------------------------------
# Conteos
# ---------------------------------------------------------------------------
def record_count(camera_id: int, line_id: int, class_name: str,
                 direction: str, count: int = 1,
                 timestamp: Optional[str] = None) -> None:
    ts = timestamp or datetime.now().isoformat()
    with _lock, _connect() as conn:
        line = conn.execute(
            "SELECT aforo_id, name, movement FROM lines WHERE id = ?", (line_id,)
        ).fetchone()
        conn.execute(
            "INSERT INTO counts(timestamp, camera_id, line_id, aforo_id, line_name, movement, "
            "class_name, direction, count) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, camera_id, line_id,
             line["aforo_id"] if line else None,
             line["name"] if line else None,
             line["movement"] if line else None,
             class_name, direction, count),
        )
        conn.commit()


def get_unsynced_counts(limit: int = 500) -> List[Dict]:
    """Cruces aún no enviados al servidor central, con datos de cámara/línea."""
    q = """
        SELECT c.*, cam.name AS camera_name,
               COALESCE(c.line_name, l.name) AS line_name,
               COALESCE(c.movement, l.movement) AS movement
        FROM counts c
        LEFT JOIN cameras cam ON cam.id = c.camera_id
        LEFT JOIN lines l ON l.id = c.line_id
        WHERE c.synced = 0
        ORDER BY c.id
        LIMIT ?
    """
    with _lock, _connect() as conn:
        rows = conn.execute(q, (limit,)).fetchall()
    return [dict(r) for r in rows]


def mark_synced(ids: List[int]) -> None:
    if not ids:
        return
    placeholders = ",".join("?" * len(ids))
    with _lock, _connect() as conn:
        conn.execute(f"UPDATE counts SET synced = 1 WHERE id IN ({placeholders})", ids)
        conn.commit()


def query_counts(camera_id: Optional[int] = None, line_id: Optional[int] = None,
                 class_name: Optional[str] = None, date_from: Optional[str] = None,
                 date_to: Optional[str] = None, limit: Optional[int] = None,
                 aforo_id: Optional[int] = None) -> List[Dict]:
    q = """
        SELECT c.*, cam.name AS camera_name,
               COALESCE(c.line_name, l.name) AS line_name,
               COALESCE(c.movement, l.movement) AS movement
        FROM counts c
        LEFT JOIN cameras cam ON cam.id = c.camera_id
        LEFT JOIN lines l ON l.id = c.line_id
        WHERE 1=1
    """
    params: List[Any] = []
    if camera_id is not None:
        q += " AND c.camera_id = ?"
        params.append(camera_id)
    if aforo_id is not None:
        q += " AND c.aforo_id = ?"
        params.append(aforo_id)
    if line_id is not None:
        q += " AND c.line_id = ?"
        params.append(line_id)
    if class_name:
        q += " AND c.class_name = ?"
        params.append(class_name)
    if date_from:
        q += " AND c.timestamp >= ?"
        params.append(date_from)
    if date_to:
        q += " AND c.timestamp <= ?"
        params.append(date_to)
    q += " ORDER BY c.timestamp DESC"
    if limit:
        q += " LIMIT ?"
        params.append(limit)
    with _lock, _connect() as conn:
        rows = conn.execute(q, params).fetchall()
    return [dict(r) for r in rows]


def summary_by_hour(camera_id: Optional[int] = None, date_from: Optional[str] = None,
                    date_to: Optional[str] = None, aforo_id: Optional[int] = None) -> List[Dict]:
    """Resumen agrupado por hora y clase."""
    q = """
        SELECT substr(c.timestamp, 1, 13) AS hour, c.class_name,
               SUM(c.count) AS total
        FROM counts c
        WHERE 1=1
    """
    params: List[Any] = []
    if camera_id is not None:
        q += " AND c.camera_id = ?"
        params.append(camera_id)
    if aforo_id is not None:
        q += " AND c.aforo_id = ?"
        params.append(aforo_id)
    if date_from:
        q += " AND c.timestamp >= ?"
        params.append(date_from)
    if date_to:
        q += " AND c.timestamp <= ?"
        params.append(date_to)
    q += " GROUP BY hour, c.class_name ORDER BY hour"
    with _lock, _connect() as conn:
        rows = conn.execute(q, params).fetchall()
    return [dict(r) for r in rows]


def totals_today(camera_id: Optional[int] = None) -> Dict[str, int]:
    """Totales por clase del día actual."""
    today = date.today().isoformat()
    q = """
        SELECT class_name, SUM(count) AS total
        FROM counts
        WHERE timestamp >= ?
    """
    params: List[Any] = [today + "T00:00:00"]
    if camera_id is not None:
        q += " AND camera_id = ?"
        params.append(camera_id)
    q += " GROUP BY class_name"
    with _lock, _connect() as conn:
        rows = conn.execute(q, params).fetchall()
    return {r["class_name"]: r["total"] for r in rows}


def counts_by_camera_class(camera_id: int) -> Dict[str, int]:
    """Totales del día por clase para una cámara concreta."""
    return totals_today(camera_id)


# ---------------------------------------------------------------------------
# Mantenimiento / estadísticas de la base de datos
# ---------------------------------------------------------------------------
def count_old_records(days: int) -> int:
    """Cuántos registros de 'counts' son más antiguos que 'days' días."""
    if not days or days <= 0:
        return 0
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM counts WHERE timestamp < ?", (cutoff,)
        ).fetchone()
    return int(row["n"]) if row else 0


def clean_old_counts(days: int) -> int:
    """Elimina registros de 'counts' más antiguos que N días. Devuelve cuántos borró."""
    if not days or days <= 0:
        return 0
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM counts WHERE timestamp < ?", (cutoff,))
        conn.commit()
        try:
            conn.execute("VACUUM;")
        except Exception:
            pass
    return cur.rowcount


def db_stats() -> Dict[str, Any]:
    """Estadísticas generales de la base de datos para la página de configuración."""
    import os as _os
    with _lock, _connect() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM counts").fetchone()["n"]
        oldest = conn.execute("SELECT MIN(timestamp) AS t FROM counts").fetchone()["t"]
        newest = conn.execute("SELECT MAX(timestamp) AS t FROM counts").fetchone()["t"]
        cameras = conn.execute("SELECT COUNT(*) AS n FROM cameras").fetchone()["n"]
        lines = conn.execute("SELECT COUNT(*) AS n FROM lines").fetchone()["n"]

    size_bytes = 0
    try:
        for suffix in ("", "-wal", "-shm"):
            p = config.DB_PATH + suffix
            if _os.path.exists(p):
                size_bytes += _os.path.getsize(p)
    except Exception:
        pass

    return {
        "total_records": int(total or 0),
        "oldest": oldest,
        "newest": newest,
        "cameras": int(cameras or 0),
        "lines": int(lines or 0),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }
