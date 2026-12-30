"""Тяжёлые файловые операции — запускаются отдельным процессом,
чтобы не блокировать интерфейс (GIL, медленные сетевые ФС)."""
import os
import shutil
import sys
import tarfile
import zipfile


def _safe_join(base, name):
    p = os.path.normpath(os.path.join(base, name))
    b = os.path.normpath(base)
    if p != b and not p.startswith(b + os.sep):
        raise ValueError("небезопасный путь в архиве: " + name)
    return p


def _fix_name(name, flag):
    """ZIP из Windows без UTF-8 флага: cp437 -> cp866 (кириллица)."""
    if flag & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except Exception:
        return name
    for enc in ("cp866", "utf-8"):
        try:
            d = raw.decode(enc)
            if "\ufffd" in d:
                continue
            if any(ord(ch) > 127 for ch in d):
                return d
        except Exception:
            continue
    return name


def extract(path, target):
    os.makedirs(target, exist_ok=True)
    if path.lower().endswith(".zip"):
        count = 0
        with zipfile.ZipFile(path) as z:
            for zi in z.infolist():
                name = _fix_name(zi.filename, zi.flag_bits)
                if zi.is_dir() or name.endswith("/"):
                    os.makedirs(_safe_join(target, name), exist_ok=True)
                    continue
                dest = _safe_join(target, name)
                os.makedirs(os.path.dirname(dest) or target, exist_ok=True)
                with z.open(zi) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                try:
                    mode = (zi.external_attr >> 16) & 0o777
                    if mode:
                        os.chmod(dest, mode)
                except OSError:
                    pass
                count += 1
        return "%s (%d файлов)" % (os.path.basename(path), count)
    with tarfile.open(path) as t:
        names = t.getnames()
        try:
            t.extractall(target, filter="data")
        except TypeError:
            t.extractall(target)
    return "%s (%d файлов)" % (os.path.basename(path), len(names))


def archive(paths, zip_path):
    tmp = zip_path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for src in paths:
            if os.path.isdir(src):
                base = os.path.dirname(src.rstrip("/"))
                for root, dirs, files in os.walk(src):
                    rel = os.path.relpath(root, base)
                    z.write(root, rel + "/")
                    for f in files:
                        full = os.path.join(root, f)
                        try:
                            z.write(full, os.path.relpath(full, base))
                        except OSError:
                            continue
            else:
                z.write(src, os.path.basename(src))
    os.replace(tmp, zip_path)
    return "%s (%d объект.)" % (os.path.basename(zip_path), len(paths))


def main(argv):
    cmd = argv[1]
    if cmd == "extract":
        print(extract(argv[2], argv[3]))
    elif cmd == "archive":
        print(archive(argv[3:], argv[2]))
    elif cmd == "trash":
        import json
        from .trash import trash as _trash
        print(json.dumps(_trash(argv[2:]), ensure_ascii=False))
    elif cmd == "restore":
        import json
        from .trash import restore as _restore
        print(str(_restore(json.loads(argv[2]))))
    else:
        raise SystemExit("неизвестная команда: " + cmd)


if __name__ == "__main__":
    main(sys.argv)
