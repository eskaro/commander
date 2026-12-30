"""Корзина по спецификации freedesktop.org (без внешних команд)."""
import os
import shutil
import time
import urllib.parse


def _trash_dir():
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    d = os.path.join(base, "Trash")
    os.makedirs(os.path.join(d, "files"), exist_ok=True)
    os.makedirs(os.path.join(d, "info"), exist_ok=True)
    return d


def _unique(name, files_dir):
    base, ext = os.path.splitext(name)
    cand, n = name, 1
    while os.path.exists(os.path.join(files_dir, cand)):
        cand = "%s.%d%s" % (base, n, ext)
        n += 1
    return cand


def trash(paths):
    """Переместить пути в корзину. Возвращает список записей для отмены (JSON-сериализуемо)."""
    d = _trash_dir()
    files_dir, info_dir = os.path.join(d, "files"), os.path.join(d, "info")
    out = []
    for p in paths:
        if not os.path.lexists(p):
            continue
        name = _unique(os.path.basename(p.rstrip("/")), files_dir)
        dest = os.path.join(files_dir, name)
        shutil.move(p, dest)
        info = os.path.join(info_dir, name + ".trashinfo")
        with open(info, "w", encoding="utf-8") as f:
            f.write("[Trash Info]\nPath=%s\nDeletionDate=%s\n" % (
                urllib.parse.quote(os.path.abspath(p), safe="/"), time.strftime("%Y-%m-%dT%H:%M:%S")))
        out.append({"src": p, "dest": dest, "info": info})
    return out


def restore(entries):
    """Вернуть из корзины записи, сохранённые в trash()."""
    restored = 0
    for e in entries or []:
        src, dest, info = e.get("src"), e.get("dest"), e.get("info")
        if not dest or not os.path.lexists(dest):
            continue
        try:
            os.makedirs(os.path.dirname(src), exist_ok=True)
            if os.path.lexists(src):
                base, ext = os.path.splitext(src)
                n = 1
                while os.path.lexists("%s (восстановлено %d)%s" % (base, n, ext)):
                    n += 1
                src = "%s (восстановлено %d)%s" % (base, n, ext)
            shutil.move(dest, src)
            if info and os.path.exists(info):
                os.remove(info)
            restored += 1
        except OSError:
            continue
    return restored
