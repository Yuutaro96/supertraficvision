import database


def test_renamed_line_keeps_original_name_in_old_counts(temp_db):
    cam = database.create_camera("Cam 1", "rtsp://x")
    aforo = database.create_aforo(cam["id"], name="Sitio A")
    line = database.create_line(cam["id"], "Carril Norte", 0, 0, 10, 10, movement="NORTE")
    database.record_count(cam["id"], line["id"], "Auto", "IN")

    database.update_line(line["id"], name="Carril Renombrado")

    rows = database.query_counts(camera_id=cam["id"], aforo_id=aforo["id"])
    assert rows[0]["line_name"] == "Carril Norte"
    assert rows[0]["movement"] == "NORTE"


def test_new_aforo_starts_without_previous_lines(temp_db):
    cam = database.create_camera("Cam 1", "rtsp://x")
    database.create_aforo(cam["id"], name="Sitio A")
    database.create_line(cam["id"], "Vieja", 0, 0, 10, 10)
    assert len(database.get_lines(cam["id"])) == 1

    database.create_aforo(cam["id"], name="Sitio B")

    assert database.get_lines(cam["id"]) == []


def test_activating_aforo_restores_its_lines_and_ends_previous(temp_db):
    cam = database.create_camera("Cam 1", "rtsp://x")
    a = database.create_aforo(cam["id"], name="Sitio A")
    database.create_line(cam["id"], "Linea A", 0, 0, 10, 10)
    b = database.create_aforo(cam["id"], name="Sitio B")

    database.activate_aforo(a["id"])

    assert [l["name"] for l in database.get_lines(cam["id"])] == ["Linea A"]
    assert database.get_aforo(b["id"])["active"] == 0
    assert database.get_aforo(b["id"])["ended_at"] is not None


def test_create_line_requires_active_aforo(temp_db):
    cam = database.create_camera("Cam 1", "rtsp://x")
    try:
        database.create_line(cam["id"], "Sin aforo", 0, 0, 10, 10)
    except ValueError:
        return
    raise AssertionError("debió fallar sin aforo activo")


def test_migration_assigns_legacy_data_to_an_aforo(temp_db):
    import sqlite3
    cam = database.create_camera("Cam 1", "rtsp://x")
    conn = sqlite3.connect(temp_db)
    conn.execute("INSERT INTO lines(camera_id, name, x1, y1, x2, y2, movement, count_side, "
                 "source, created_at, aforo_id) VALUES(?, 'Legacy', 0, 0, 5, 5, 'NORTE', "
                 "'AMBOS', 'manual', '2026-01-01', NULL)", (cam["id"],))
    conn.execute("INSERT INTO counts(timestamp, camera_id, line_id, class_name, direction, count) "
                 "VALUES('2026-01-01T10:00', ?, 1, 'Auto', 'IN', 1)", (cam["id"],))
    conn.commit()
    conn.close()

    database.init_db()

    aforos = database.get_aforos(cam["id"])
    assert len(aforos) == 1
    rows = database.query_counts(camera_id=cam["id"])
    assert rows[0]["line_name"] == "Legacy"
    assert rows[0]["aforo_id"] == aforos[0]["id"]
