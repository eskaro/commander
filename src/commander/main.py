#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Коммандер — простой двухпанельный файловый менеджер (GTK4 + libadwaita).

Возможности (минимум, по просьбе):
  * две панели, навигация, копировать / вставить;
  * режим root (перезапуск через pkexec);
  * разархивировать / собрать zip / разбить файл на части;
  * просмотр документов, фото и видео;
  * стиль glass (CSS в style.css), крупные иконки на верхней панели.
"""
import os
import re
import sys
import json
import shutil
import zipfile
import tarfile
import threading
import subprocess
from pathlib import Path
from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, Gio, GLib, Gdk, Pango, GObject  # noqa: E402

APP_ID = "dev.hermes.Commander"
STATE_DIR = Path(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))) / "hermes-commander"
STATE_FILE = STATE_DIR / "state.json"

ARCHIVE_EXT = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar.zst")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".tif", ".tiff", ".avif")
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts", ".mpg", ".mpeg", ".3gp")
TEXT_EXT = (".txt", ".md", ".py", ".json", ".csv", ".log", ".conf", ".cfg", ".ini", ".nix", ".sh",
            ".html", ".css", ".js", ".xml", ".yaml", ".yml", ".toml", ".rst", ".desktop", ".service",
            ".lua", ".rasi", ".env", ".sql", ".c", ".h", ".cpp", ".rs", ".go")
DOC_EXT = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".rtf", ".epub")


def human_size(n):
    if n is None:
        return ""
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024 or unit == "ТБ":
            return ("%d %s" % (n, unit)) if unit == "Б" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return ""


def natural_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s.casefold())]


def icon_for(name, is_dir, mime=""):
    """Иконка из системной темы (Adwaita и т.п.), как в файловом менеджере ОС."""
    low = name.lower()
    if is_dir:
        return "folder"
    if mime:
        try:
            gicon = Gio.content_type_get_icon(mime)
            names = gicon.get_names() if hasattr(gicon, "get_names") else []
            if names:
                return names[0]
        except Exception:  # noqa: BLE001
            pass
    if low.endswith(ARCHIVE_EXT):
        return "package-x-generic"
    if low.endswith(IMAGE_EXT):
        return "image-x-generic"
    if low.endswith(VIDEO_EXT):
        return "video-x-generic"
    if low.endswith((".mp3", ".flac", ".ogg", ".wav", ".m4a", ".opus")):
        return "audio-x-generic"
    if low.endswith(".pdf"):
        return "application-pdf"
    if low.endswith(DOC_EXT):
        return "x-office-document"
    return "text-x-generic"


def find_asset(*parts):
    """Ищет файл в data/ или в установленном share/icons/."""
    base = Path(__file__).resolve().parent
    cands = []
    for up in (base, base.parent, base.parent.parent, base.parent.parent.parent):
        cands.append(up / "data" / "icons")
        cands.append(up / "share" / "icons" / "hicolor" / "scalable" / "apps")
    cands.append(Path("/root/workspace/проекты/коммандер/data/icons"))
    for c in cands:
        p = c.joinpath(*parts)
        if p.exists():
            return str(p)
    return None


class FileItem(GObject.Object):
    __gtype_name__ = "CommanderFileItem"

    def __init__(self, name, path, is_dir, size, mtime, mime=""):
        super().__init__()
        self.name = name
        self.path = path
        self.is_dir = is_dir
        self.size = size
        self.mtime = mtime
        self.mime = mime
        self.icon_name = icon_for(name, is_dir, mime)
        self.size_text = "—" if is_dir else human_size(size)
        self.date_text = datetime.fromtimestamp(mtime).strftime("%d.%m.%y %H:%M") if mtime else ""


class Row(Gtk.Box):
    """Строка списка файлов."""

    def __init__(self):
        super().__init__(spacing=10)
        self.add_css_class("row-item")
        self.icon = Gtk.Image()
        self.icon.set_pixel_size(22)
        self.name = Gtk.Label(xalign=0.0)
        self.name.set_hexpand(True)
        self.name.set_ellipsize(Pango.EllipsizeMode.END)
        self.name.add_css_class("row-name")
        self.size = Gtk.Label(xalign=1.0)
        self.size.add_css_class("row-size")
        self.append(self.icon)
        self.append(self.name)
        self.append(self.size)


class Tile(Gtk.Box):
    """Плитка (режим сетки)."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("tile-item")
        self.set_halign(Gtk.Align.CENTER)
        self.icon = Gtk.Image()
        self.icon.set_pixel_size(56)
        self.name = Gtk.Label()
        self.name.set_justify(Gtk.Justification.CENTER)
        self.name.set_wrap(True)
        self.name.set_max_width_chars(14)
        self.name.set_lines(2)
        self.name.set_ellipsize(Pango.EllipsizeMode.END)
        self.name.add_css_class("row-name")
        self.size = Gtk.Label()
        self.size.add_css_class("row-size")
        self.append(self.icon)
        self.append(self.name)
        self.append(self.size)


class Pane:
    """Одна панель: путь + список файлов + строка состояния."""

    def __init__(self, app, win, start_dir):
        self.app = app
        self.win = win
        self.dir = os.path.abspath(start_dir)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.box.add_css_class("pane")
        self.box.set_hexpand(True)

        hdr = Gtk.Box(spacing=4)
        hdr.add_css_class("pane-header")

        def small_btn(icon, tip, cb):
            b = Gtk.Button()
            b.set_child(Gtk.Image.new_from_icon_name(icon))
            b.set_tooltip_text(tip)
            b.add_css_class("pane-btn")
            b.connect("clicked", lambda *_: cb())
            return b

        self.up_btn = small_btn("go-up-symbolic", "Наверх (Backspace)", self.go_up)
        self.home_btn = small_btn("user-home-symbolic", "Домашний каталог", self.go_home)
        self.refresh_btn = small_btn("view-refresh-symbolic", "Обновить (F5)", self.reload)
        self.newfolder_btn = small_btn("folder-new-symbolic", "Создать папку", lambda: app.on_new_folder(self))
        self.newfile_btn = small_btn("document-new-symbolic", "Создать текстовый файл",
                                     lambda: app.on_new_textfile(self))
        self.term_btn = small_btn("utilities-terminal-symbolic", "Открыть терминал здесь (Ctrl+T)",
                                  lambda: app.open_terminal(self))
        self.search_btn = small_btn("system-search-symbolic", "Фильтр по имени (Ctrl+F)",
                                    self.focus_filter)
        self.bookmark_btn = small_btn("user-bookmarks-symbolic", "Закладки (Ctrl+1…9)",
                                      lambda: app.show_bookmarks_menu(self, self.bookmark_btn))
        self.entry = Gtk.Entry()
        self.entry.add_css_class("path-entry")
        self.entry.set_hexpand(True)
        self.entry.set_placeholder_text("Путь…")
        self.entry.connect("activate", self._on_entry_activate)

        self.target_chip = Gtk.Button(label="📥 Вставить сюда")
        self.target_chip.add_css_class("target-chip")
        self.target_chip.set_visible(False)
        self.target_chip.connect("clicked", lambda *_: app.on_paste(self))

        self.filter_entry = Gtk.SearchEntry()
        self.filter_entry.set_placeholder_text("Фильтр по имени…")
        self.filter_entry.set_visible(False)
        self.filter_entry.set_max_width_chars(26)
        self.filter_entry.connect("search-changed", lambda *_: self._apply_filter())
        fk = Gtk.EventControllerKey()
        fk.connect("key-pressed", self._on_filter_key)
        self.filter_entry.add_controller(fk)

        hdr.append(self.up_btn)
        hdr.append(self.home_btn)
        hdr.append(self.entry)
        hdr.append(self.target_chip)
        hdr.append(self.bookmark_btn)
        hdr.append(self.search_btn)
        hdr.append(self.filter_entry)
        hdr.append(self.newfolder_btn)
        hdr.append(self.newfile_btn)
        hdr.append(self.refresh_btn)
        hdr.append(self.term_btn)
        self._all_items = []

        self.store = Gio.ListStore.new(FileItem)
        self.sel_list = Gtk.MultiSelection(model=self.store)
        self.selection = self.sel_list
        self.view_mode = "list"
        self.listview = Gtk.ListView(model=self.sel_list)
        self.listview.add_css_class("file-list")
        self.listview.set_single_click_activate(False)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_setup)
        factory.connect("bind", self._on_bind)
        self.listview.set_factory(factory)
        self.listview.connect("activate", self._on_activate)

        # плитка (сетка)
        self.sel_grid = Gtk.MultiSelection(model=self.store)
        self.gridview = Gtk.GridView(model=self.sel_grid)
        self.gridview.add_css_class("file-grid")
        self.gridview.set_min_columns(2)
        self.gridview.set_max_columns(5)
        self.gridview.set_single_click_activate(False)
        gfac = Gtk.SignalListItemFactory()
        gfac.connect("setup", self._on_grid_setup)
        gfac.connect("bind", self._on_grid_bind)
        self.gridview.set_factory(gfac)
        self.gridview.connect("activate", self._on_activate)

        self.sw = Gtk.ScrolledWindow()
        self.sw.add_css_class("file-scroll")
        self.sw.set_vexpand(True)
        self.sw.set_hexpand(True)
        self.sw.set_child(self.listview)

        self.status = Gtk.Label(xalign=0.0)
        self.status.add_css_class("status-line")

        self._nd = 0
        self._nf = 0
        self._loading = False
        self.selection.connect("selection-changed", self._update_status)
        self.selection.connect("selection-changed", self._on_sel_changed)
        self.sel_grid.connect("selection-changed", self._update_status)
        self.sel_grid.connect("selection-changed", self._on_sel_changed)

        self.box.append(hdr)
        self.box.append(self.sw)
        self.box.append(self.status)

        click = Gtk.GestureClick()
        click.connect("released", lambda *_a: win.set_active(pane=self))
        self.box.add_controller(click)
        # клик по списку делает панель активной (источник копирования).
        # Фаза CAPTURE: строка списка забирает обычные клики себе, поэтому ловим раньше.
        lvclick = Gtk.GestureClick()
        lvclick.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        lvclick.connect("pressed", lambda *_a: win.set_active(pane=self))
        self.listview.add_controller(lvclick)
        # то же для плитки
        gclick = Gtk.GestureClick()
        gclick.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gclick.connect("pressed", lambda *_a: win.set_active(pane=self))
        self.gridview.add_controller(gclick)
        self.gridview.connect("notify::has-focus", self._on_focus)
        # фокус на списке/поле пути — тоже признак активной панели
        self.listview.connect("notify::has-focus", self._on_focus)
        self.entry.connect("notify::has-focus", self._on_focus)

    def _on_focus(self, widget, *_a):
        if widget.has_focus():
            self.win.set_active(pane=self)

    def _on_sel_changed(self, *_a):
        """Выделение файла в панели делает её активной (откуда копируем/вырезаем)."""
        if self._loading:
            return
        if self.selected_items():
            self.win.set_active(pane=self)

    # ---------- фильтр по имени ----------
    def focus_filter(self):
        self.filter_entry.set_visible(True)
        self.filter_entry.grab_focus()

    def _on_filter_key(self, _c, keyval, _k, _st):
        if keyval == Gdk.KEY_Escape:
            self.filter_entry.set_text("")
            self.filter_entry.set_visible(False)
            self.listview.grab_focus()
            return True
        return False

    def _apply_filter(self):
        items = getattr(self, "_all_items", [])
        txt = self.filter_entry.get_text().strip().lower() if hasattr(self, "filter_entry") else ""
        if txt:
            items = [i for i in items if txt in i.name.lower()]
        self._loading = True
        try:
            self.store.splice(0, self.store.get_n_items(), items)
        finally:
            self._loading = False
        nd = sum(1 for i in items if i.is_dir)
        self._nd = nd
        self._nf = len(items) - nd
        self._update_status()

    # ---------- фабрика строк ----------
    def _on_setup(self, _factory, list_item):
        list_item.set_child(Row())

    def _on_bind(self, _factory, list_item):
        row = list_item.get_child()
        item = list_item.get_item()
        row.icon.set_from_icon_name(item.icon_name)
        row.name.set_label(item.name)
        row.size.set_label(item.size_text)
        row.size.set_tooltip_text(item.date_text or None)

    def _on_grid_setup(self, _factory, list_item):
        list_item.set_child(Tile())

    def _on_grid_bind(self, _factory, list_item):
        tile = list_item.get_child()
        item = list_item.get_item()
        tile.icon.set_from_icon_name(item.icon_name)
        tile.name.set_label(item.name)
        tile.size.set_label(item.size_text)
        tile.set_tooltip_text(item.name)

    # ---------- вид: список / плитка ----------
    def set_view(self, mode):
        if mode not in ("list", "grid") or mode == self.view_mode:
            return
        # сохраняем выделение (индексы)
        bits = self.selection.get_selection()
        inds = [i for i in range(self.store.get_n_items()) if bits.contains(i)]
        self.view_mode = mode
        self.selection = self.sel_grid if mode == "grid" else self.sel_list
        self.sw.set_child(self.gridview if mode == "grid" else self.listview)
        self._loading = True
        try:
            self.selection.unselect_all()
            for i in inds:
                try:
                    self.selection.select_item(i, False)
                except Exception:  # noqa: BLE001
                    break
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._loading = False
        self._update_status()

    # ---------- навигация ----------
    def _on_entry_activate(self, entry):
        path = entry.get_text().strip()
        if path:
            self.load(os.path.expanduser(path))

    def load(self, path):
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            self.app.toast("Не каталог: %s" % path)
            self.entry.set_text(self.dir)
            return
        # чтение каталога — в фоне (медленные/сетевые ФС не подвешивают интерфейс)
        self._load_gen = getattr(self, "_load_gen", 0) + 1
        gen = self._load_gen
        self.entry.set_text(path)
        show_hidden = bool(getattr(self.app, "show_hidden", False))

        def worker():
            try:
                entries = list(os.scandir(path))
            except OSError as e:
                def fail():
                    if gen == self._load_gen:
                        self.app.toast("Нет доступа: %s" % e.strerror)
                        self.entry.set_text(self.dir)
                    return False
                GLib.idle_add(fail)
                return
            items = []
            for en in entries:
                if not show_hidden and en.name.startswith("."):
                    continue
                try:
                    st = en.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_dir = en.is_dir(follow_symlinks=True)
                size = 0 if is_dir else st.st_size
                try:
                    ct = Gio.content_type_guess(en.path, None)[0] if not is_dir else "inode/directory"
                except Exception:  # noqa: BLE001
                    ct = ""
                items.append(FileItem(en.name, en.path, is_dir, size, st.st_mtime, mime=ct))
            items.sort(key=lambda i: (not i.is_dir, natural_key(i.name)))

            def apply():
                if gen != self._load_gen:
                    return False
                self.dir = path
                self._all_items = items
                self._apply_filter()
                return False
            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True).start()

    def _update_status(self, *_a):
        base = "%d объектов · папок %d · файлов %d" % (self._nd + self._nf, self._nd, self._nf)
        items = self.selected_items()
        if len(items) == 1:
            kind = "папка" if items[0].is_dir else "файл"
            base += "  ·  выделено: %s (%s)" % (items[0].name, kind)
        elif len(items) > 1:
            base += "  ·  выделено файлов/папок: %d" % len(items)
        self.status.set_label(base)

    def reload(self):
        self.load(self.dir)

    def go_up(self):
        parent = os.path.dirname(self.dir.rstrip("/")) or "/"
        self.load(parent)

    def go_home(self):
        self.load(os.path.expanduser("~"))

    def selected_items(self):
        """Список выделенных элементов (поддерживается множественное выделение)."""
        if not hasattr(self.selection, "get_selection"):
            return []
        bits = self.selection.get_selection()
        out = []
        for i in range(self.store.get_n_items()):
            if bits.contains(i):
                it = self.store.get_item(i)
                if it is not None:
                    out.append(it)
        return out

    def selected_item(self):
        """Единственный выделенный элемент или None (для операций с одним файлом)."""
        items = self.selected_items()
        return items[0] if len(items) == 1 else None

    def _on_activate(self, _listview, position):
        item = self.store.get_item(position)
        if item is None:
            return
        if item.is_dir:
            self.load(item.path)
        else:
            self.app.open_preview(item.path)


# --------------------------------------------------------------------------
#                Окно просмотра (фото / видео / текст / документы)
# --------------------------------------------------------------------------
class PreviewWindow(Gtk.Window):
    def __init__(self, parent, path):
        super().__init__(title=os.path.basename(path), transient_for=parent, modal=False)
        self.set_default_size(1000, 720)
        self.add_css_class("preview-win")
        self.path = path

        hb = Gtk.HeaderBar()
        btn = Gtk.Button(label="Открыть снаружи")
        btn.connect("clicked", lambda *_: self._open_external())
        hb.pack_start(btn)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(hb)

        low = path.lower()
        if low.endswith(IMAGE_EXT) and not low.endswith(".svg"):
            pic = Gtk.Picture.new_for_filename(path)
            pic.set_can_shrink(True)
            pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            pic.set_vexpand(True)
            pic.set_hexpand(True)
            box.append(pic)
        elif low.endswith(".svg"):
            pic = Gtk.Picture.new_for_filename(path)
            pic.set_can_shrink(True)
            pic.set_vexpand(True)
            box.append(pic)
        elif low.endswith(VIDEO_EXT):
            video = Gtk.Video()
            video.set_vexpand(True)
            try:
                media = Gtk.MediaFile.new_for_filename(path)
                video.set_media_stream(media)
            except Exception as e:  # noqa: BLE001
                box.append(self._error_view("Видео не открылось", str(e)))
            box.append(video)
        elif low.endswith(TEXT_EXT) or self._looks_text(path):
            view = Gtk.TextView()
            view.set_editable(False)
            view.set_monospace(True)
            view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            try:
                with open(path, "rb") as f:
                    data = f.read(400_000)
                text = data.decode("utf-8", errors="replace")
            except OSError as e:  # noqa: BLE001
                text = "Ошибка чтения: %s" % e
            view.get_buffer().set_text(text)
            sw = Gtk.ScrolledWindow()
            sw.set_vexpand(True)
            sw.set_child(view)
            box.append(sw)
        else:
            # документы и прочее — крупная иконка и подсказка
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            inner.set_valign(Gtk.Align.CENTER)
            inner.set_halign(Gtk.Align.CENTER)
            img = Gtk.Image.new_from_icon_name(icon_for(path, False))
            img.set_pixel_size(96)
            inner.append(img)
            lbl = Gtk.Label(label=os.path.basename(path))
            lbl.set_wrap(True)
            inner.append(lbl)
            hint = Gtk.Label(label="Предпросмотр недоступен — нажмите «Открыть снаружи»")
            hint.add_css_class("status-line")
            inner.append(hint)
            box.append(inner)

        self.set_child(box)

    @staticmethod
    def _looks_text(path):
        try:
            with open(path, "rb") as f:
                chunk = f.read(2048)
        except OSError:
            return False
        if not chunk or b"\x00" in chunk:
            return False
        try:
            chunk.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return False  # сомнительные не текстовые — считаем «прочее»

    def _error_view(self, title, det):
        b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        b.set_valign(Gtk.Align.CENTER)
        b.append(Gtk.Label(label=title, css_classes=["title-3"]))
        l = Gtk.Label(label=det)
        l.set_wrap(True)
        b.append(l)
        return b

    def _open_external(self):
        try:
            subprocess.Popen(["xdg-open", self.path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            pass


# --------------------------------------------------------------------------
#                                  Окно
# --------------------------------------------------------------------------
class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app)
        self.app = app
        self.set_title("Коммандер")
        self.set_default_size(1460, 860)
        self.add_css_class("commander-win")
        self.is_root = (os.geteuid() == 0)
        if self.is_root:
            self.add_css_class("root-mode")
            self.set_title("Коммандер — ROOT (администратор)")

        self.toast_overlay = Adw.ToastOverlay()

        # ---- верхняя панель с крупными кнопками ----
        header = Adw.HeaderBar()
        header.add_css_class("tool-header")

        bar = Gtk.Box(spacing=2)
        bar.set_halign(Gtk.Align.CENTER)
        bar.add_css_class("toolbar-box")

        def big(icon_file, theme_fallback, label, cb, tip=None):
            return self._big_button(icon_file, theme_fallback, label, cb, tip)

        bar.append(big("tool-copy.svg", "edit-copy-symbolic", "Копировать", self.app.on_copy,
                       "Скопировать выбранное в другую панель (несколько — Ctrl+клик)"))
        bar.append(big("tool-move.svg", "go-next-symbolic", "Переместить", self.app.on_cut,
                       "Переместить выбранное в другую панель (несколько — Ctrl+клик)"))
        bar.append(big("tool-delete.svg", "user-trash-symbolic", "Удалить", self.app.on_delete,
                       "Удалить выбранное (несколько — Ctrl+клик, все — Ctrl+A)"))
        bar.append(big("tool-paste.svg", "edit-paste-symbolic", "Вставить", self.app.on_paste,
                       "Вставить скопированное сюда"))
        bar.append(big("tool-root.svg", "dialog-password-symbolic", "Под рутом", self.app.on_root,
                       "Перезапустить в режиме администратора"))
        bar.append(big("tool-extract.svg", "package-x-generic-symbolic", "Разархив.", self.app.on_extract,
                       "Распаковать архив (zip/tar)"))
        bar.append(big("tool-archive.svg", "document-save-symbolic", "В архив", self.app.on_archive,
                       "Собрать один zip-архив из выделенного (можно несколько файлов/папок)"))
        bar.append(big("tool-split.svg", "edit-cut-symbolic", "Разбить", self.app.on_split,
                       "Разбить файл на части заданного размера"))
        bar.append(big("tool-view.svg", "system-search-symbolic", "Просмотр", self.app.on_view,
                       "Просмотреть файл: фото, видео, текст"))
        self.hidden_btn = self._big_toggle("tool-hidden.svg", "view-conceal-symbolic", "Скрытые",
                                           self._on_toggle_hidden,
                                           "Показать/скрыть файлы, начинающиеся с точки")
        bar.append(self.hidden_btn)
        self.view_btn = self._big_toggle("tool-grid.svg", "view-grid-symbolic", "Плитка",
                                         self._on_toggle_view,
                                         "Переключить вид: список / плитка")
        bar.append(self.view_btn)

        header.set_title_widget(bar)

        # ---- содержимое: две панели (всегда ровно пополам) ----
        self.panes = []
        self.panes_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.panes_box.set_homogeneous(True)
        self.panes_box.set_vexpand(True)
        self.panes_box.set_hexpand(True)

        left_dir, right_dir = self._initial_dirs()
        p1 = Pane(app, self, left_dir)
        p2 = Pane(app, self, right_dir)
        self.panes = [p1, p2]
        self.panes_box.append(p1.box)
        self.panes_box.append(p2.box)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_box.add_css_class("glass-bg")

        # ---- плашка «что в буфере и куда вставится» ----
        self.clip_bar = Gtk.Box(spacing=8)
        self.clip_bar.add_css_class("clipboard-bar")
        self.clip_label = Gtk.Label(xalign=0.0)
        self.clip_label.add_css_class("clipboard-label")
        self.clip_label.set_wrap(True)
        self.clip_bar.append(self.clip_label)
        self.clip_revealer = Gtk.Revealer()
        self.clip_revealer.set_child(self.clip_bar)
        self.clip_revealer.set_reveal_child(False)

        if self.is_root:
            rb = Gtk.Label(label="⚠ РЕЖИМ АДМИНИСТРАТОРА (root) — файлы можно менять и удалять без ограничений")
            rb.add_css_class("root-banner")
            main_box.append(rb)

        main_box.append(self.clip_revealer)
        main_box.append(self.panes_box)
        self.toast_overlay.set_child(main_box)

        tv = Adw.ToolbarView()
        tv.add_top_bar(header)
        tv.set_content(self.toast_overlay)
        self.set_content(tv)

        self.active_pane = p1
        p1.load(left_dir)
        p2.load(right_dir)
        self.set_active(p1)
        if getattr(self.app, "show_hidden", False):
            self.hidden_btn.set_active(True)
        if getattr(self.app, "view_mode", "list") == "grid":
            self.view_btn.set_active(True)

        # ---- клик по любой панели делает её активной (откуда копируем/вырезаем) ----
        wc = Gtk.GestureClick()
        wc.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wc.connect("pressed", self._on_window_click)
        self.add_controller(wc)

        # клавиатура
        kc = Gtk.EventControllerKey()
        kc.connect("key-pressed", self._on_key)
        self.add_controller(kc)

        self.connect("close-request", self._on_close)

    # ---------- крупная кнопка ----------
    def _big_button(self, icon_file, theme_icon, label, cb, tip=None):
        b = Gtk.Button()
        b.add_css_class("tool-btn")
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        vb.set_halign(Gtk.Align.CENTER)
        vb.set_valign(Gtk.Align.CENTER)
        img = None
        f = find_asset("dev.hermes.Commander-" + icon_file) or find_asset(icon_file)
        if f:
            img = Gtk.Image.new_from_file(f)
            img.set_pixel_size(40)
        else:
            img = Gtk.Image.new_from_icon_name(theme_icon)
            img.set_pixel_size(40)
        lbl = Gtk.Label(label=label)
        lbl.add_css_class("tool-label")
        vb.append(img)
        vb.append(lbl)
        b.set_child(vb)
        b.set_tooltip_text(tip or label)
        b.connect("clicked", lambda *_: cb())
        return b

    def _big_toggle(self, icon_file, theme_icon, label, cb, tip=None):
        b = Gtk.ToggleButton()
        b.add_css_class("tool-btn")
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        vb.set_halign(Gtk.Align.CENTER)
        vb.set_valign(Gtk.Align.CENTER)
        f = find_asset("dev.hermes.Commander-" + icon_file) or find_asset(icon_file)
        if f:
            img = Gtk.Image.new_from_file(f)
            img.set_pixel_size(40)
        else:
            img = Gtk.Image.new_from_icon_name(theme_icon)
            img.set_pixel_size(40)
        lbl = Gtk.Label(label=label)
        lbl.add_css_class("tool-label")
        vb.append(img)
        vb.append(lbl)
        b.set_child(vb)
        b.set_tooltip_text(tip or label)
        b.connect("toggled", lambda btn: cb(btn.get_active()))
        return b

    def _on_toggle_hidden(self, active):
        self.app.show_hidden = bool(active)
        if getattr(self, "panes", None):
            for p in self.panes:
                p.reload()
        self.app.toast("Скрытые файлы: %s" % ("показаны" if active else "скрыты"))

    def _on_toggle_view(self, active):
        mode = "grid" if active else "list"
        self.app.view_mode = mode
        if getattr(self, "panes", None):
            for p in self.panes:
                p.set_view(mode)
        self.app.toast("Вид: %s" % ("плитка" if active else "список"))

    # ---------- состояние ----------
    def _initial_dirs(self):
        left = getattr(self.app, "left_arg", None)
        right = getattr(self.app, "right_arg", None)
        try:
            st = json.loads(STATE_FILE.read_text())
            left = left or st.get("left")
            right = right or st.get("right")
            self.app.show_hidden = bool(st.get("show_hidden", False))
            v = st.get("view", "list")
            if v in ("list", "grid"):
                self.app.view_mode = v
            self.app.bookmarks = list(st.get("bookmarks") or [])
        except Exception:  # noqa: BLE001
            pass
        home = os.path.expanduser("~")
        left = left if left and os.path.isdir(left) else home
        right = right if right and os.path.isdir(right) else home
        return left, right

    def set_active(self, pane=None):
        if pane is not None:
            self.active_pane = pane
        for p in self.panes:
            if p is self.active_pane:
                p.box.add_css_class("pane-active")
            else:
                p.box.remove_css_class("pane-active")
        self.update_clipboard_ui()

    def update_clipboard_ui(self):
        clip = self.app.clipboard
        if clip:
            names = ", ".join(os.path.basename(p) for p in clip)
            target = self.active_pane.dir
            self.clip_label.set_label("📋  В буфере: %s   →   нажмите «Вставить» (уйдёт в активную панель: %s) "
                                      "или кнопку «📥 Вставить сюда» на нужной панели"
                                      % (names, target))
            self.clip_revealer.set_reveal_child(True)
        else:
            self.clip_revealer.set_reveal_child(False)
        for p in self.panes:
            p.target_chip.set_visible(bool(clip))

    def _on_window_click(self, _gesture, _n, x, y):
        try:
            w = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        except Exception:  # noqa: BLE001
            w = None
        while w is not None:
            for p in self.panes:
                if w is p.box:
                    self.set_active(p)
                    return
            w = w.get_parent()

    def pane_by_dir(self, target):
        for p in self.panes:
            if os.path.realpath(p.dir) == os.path.realpath(target):
                return p
        return None

    def flash_pane(self, pane):
        """Короткая зелёная подсветка панели, куда приехал файл."""
        if pane is None:
            return
        pane.box.add_css_class("pane-flash")

        def _off():
            pane.box.remove_css_class("pane-flash")
            return False

        GLib.timeout_add(900, _off)

    def other_pane(self, pane):
        return self.panes[1] if pane is self.panes[0] else self.panes[0]

    def _on_key(self, _ctrl, keyval, _keycode, state):
        if keyval == Gdk.KEY_Tab:
            other = self.other_pane(self.active_pane)
            self.set_active(other)
            other.listview.grab_focus()
            return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_a, Gdk.KEY_A):
            sel = self.active_pane.selection
            if hasattr(sel, "select_all"):
                sel.select_all()
                return True
        if keyval == Gdk.KEY_F3:
            self.app.on_view()
            return True
        if keyval == Gdk.KEY_F5:
            self.active_pane.reload()
            return True
        if keyval == Gdk.KEY_BackSpace:
            self.active_pane.go_up()
            return True
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self.active_pane.focus_filter()
            return True
        if ctrl and keyval in (Gdk.KEY_t, Gdk.KEY_T):
            self.app.open_terminal(self.active_pane)
            return True
        if ctrl and keyval in (Gdk.KEY_z, Gdk.KEY_Z):
            self.app.undo_last()
            return True
        if ctrl and Gdk.KEY_1 <= keyval <= Gdk.KEY_9:
            idx = keyval - Gdk.KEY_1
            bms = getattr(self.app, "bookmarks", [])
            if idx < len(bms):
                path = bms[idx].get("path")
                if path and os.path.isdir(path):
                    self.active_pane.load(path)
                    return True
        return False

    def save_state(self):
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({
                "left": self.panes[0].dir,
                "right": self.panes[1].dir,
                "show_hidden": bool(getattr(self.app, "show_hidden", False)),
                "view": getattr(self.app, "view_mode", "list"),
                "bookmarks": list(getattr(self.app, "bookmarks", [])),
            }))
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self, *_a):
        self.save_state()
        return False


# --------------------------------------------------------------------------
#                           Приложение и операции
# --------------------------------------------------------------------------
class CommanderApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.win = None
        self.clipboard = []
        self._preview = None
        self.left_arg = None
        self.right_arg = None
        self.show_hidden = False
        self.view_mode = "list"
        self.last_trash = []
        self._busy_dlg = None
        self.bookmarks = []

    def do_activate(self):
        if self.win is None:
            load_css()
            self.win = MainWindow(self)
        self.win.present()

    # ---------- утилиты ----------
    def toast(self, msg):
        try:
            t = Adw.Toast.new(msg)
            t.set_timeout(4)
            self.win.toast_overlay.add_toast(t)
        except Exception:  # noqa: BLE001
            print(msg, file=sys.stderr)

    def active_pane(self):
        return self.win.active_pane

    def run_bg(self, fn, done_msg_prefix, on_done=None):
        """Выполняет fn() в потоке; после — тост и обновление панелей."""
        self.toast("Выполняется…")
        self._busy_start("Выполняется…")

        def worker():
            try:
                res = fn()
                err = None
            except Exception as e:  # noqa: BLE001
                res, err = None, str(e)

            def finish():
                self._busy_stop()
                if err:
                    self.toast("Ошибка: %s" % err)
                else:
                    self.toast("%s %s" % (done_msg_prefix, res or ""))
                    if on_done is not None:
                        on_done()
                for p in self.win.panes:
                    p.reload()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def confirm(self, title, detail, ok_label, on_ok):
        dlg = Adw.MessageDialog(transient_for=self.win, modal=True, heading=title, body=detail)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", ok_label)
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)

        def resp(_d, response):
            if response == "ok":
                on_ok()

        dlg.connect("response", resp)
        dlg.present()

    # ---------- копировать / вставить / переместить / удалить ----------
    @staticmethod
    def _fmt_paths(paths, limit=10):
        lines = list(paths[:limit])
        if len(paths) > limit:
            lines.append("… и ещё %d" % (len(paths) - limit))
        return "\n".join(lines)

    def _dir_line(self, pane):
        arrow = '<span foreground="#1e9e57" weight="bold" size="26000">→</span>'
        if pane is self.win.panes[0]:
            return "ЛЕВАЯ ПАНЕЛЬ   %s   ПРАВАЯ ПАНЕЛЬ" % arrow
        return "ПРАВАЯ ПАНЕЛЬ   %s   ЛЕВАЯ ПАНЕЛЬ" % arrow

    def _copy_body(self, pane, srcs, target):
        big = '<span foreground="#1e9e57" weight="bold" size="36000">↓</span>'
        return "%s\n\nОткуда:\n%s\n\n%s\n\nКуда:\n%s" % (
            self._dir_line(pane),
            GLib.markup_escape_text(self._fmt_paths(srcs)),
            big,
            GLib.markup_escape_text(target))

    def _what(self, items):
        if len(items) == 1:
            return "папку" if items[0].is_dir else "файл"
        return "%d объектов" % len(items)

    def on_copy(self):
        pane = self.active_pane()
        items = pane.selected_items()
        if not items:
            self.toast("Сначала выделите файл(ы) в панели (Ctrl+клик — несколько)")
            return
        other = self.win.other_pane(pane)
        target = other.dir
        srcs = [it.path for it in items]
        dlg = Adw.MessageDialog(
            transient_for=self.win, modal=True,
            heading="Копировать %s?" % self._what(items),
            body=self._copy_body(pane, srcs, target))
        dlg.set_body_use_markup(True)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Копировать")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def resp(_d, r):
            if r != "ok":
                return
            self.win.set_active(other)
            self.clipboard = list(srcs)
            self.win.update_clipboard_ui()
            existing = [os.path.join(target, os.path.basename(s)) for s in srcs
                        if os.path.exists(os.path.join(target, os.path.basename(s)))]
            if existing:
                self.confirm("Заменить?", "В папке назначения уже есть:\n%s" % self._fmt_paths(existing),
                             "Заменить", lambda: self._paste_now(srcs, target))
            else:
                self._paste_now(srcs, target)

        dlg.connect("response", resp)
        dlg.present()

    def on_cut(self):
        pane = self.active_pane()
        items = pane.selected_items()
        if not items:
            self.toast("Сначала выделите файл(ы) в панели (Ctrl+клик — несколько)")
            return
        other = self.win.other_pane(pane)
        target = other.dir
        srcs = [it.path for it in items
                if os.path.realpath(os.path.dirname(it.path.rstrip("/"))) != os.path.realpath(target)]
        if not srcs:
            self.toast("Уже в этой папке — перемещать некуда")
            return
        dlg = Adw.MessageDialog(
            transient_for=self.win, modal=True,
            heading="Переместить %s?" % self._what(items),
            body=self._copy_body(pane, srcs, target))
        dlg.set_body_use_markup(True)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Переместить")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def resp(_d, r):
            if r != "ok":
                return
            self.win.set_active(other)
            existing = [os.path.join(target, os.path.basename(s)) for s in srcs
                        if os.path.exists(os.path.join(target, os.path.basename(s)))]
            if existing:
                self.confirm("Заменить?", "В папке назначения уже есть:\n%s" % self._fmt_paths(existing),
                             "Заменить", lambda: self._move_now(srcs, target))
            else:
                self._move_now(srcs, target)

        dlg.connect("response", resp)
        dlg.present()

    def on_delete(self):
        pane = self.active_pane()
        items = pane.selected_items()
        if not items:
            self.toast("Сначала выделите файл(ы) в панели (Ctrl+клик — несколько)")
            return
        srcs = [it.path for it in items]
        if len(items) == 1:
            heading = "Удалить %s?" % ("папку" if items[0].is_dir else "файл")
        else:
            heading = "Удалить %d объектов?" % len(items)
        dlg = Adw.MessageDialog(
            transient_for=self.win, modal=True,
            heading=heading.replace("Удалить", "В корзину?"),
            body="Будет перемещено в корзину (Ctrl+Z — вернуть):\n%s" % self._fmt_paths(srcs))
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "В корзину")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)

        def resp(_d, r):
            if r == "ok":
                self._delete_paths(srcs)

        dlg.connect("response", resp)
        dlg.present()

    def _delete_paths(self, paths):
        def work():
            out = self._run_ops("trash", *paths)
            entries = json.loads(out) if out else []
            self.last_trash = entries
            return "%d шт. (в корзине)" % len(entries)
        self.run_bg(work, "Перемещено:")

    def undo_last(self):
        """Ctrl+Z — вернуть последнее из корзины."""
        if not self.last_trash:
            self.toast("Нечего отменять (последнее удаление не в этой сессии)")
            return
        entries = json.dumps(self.last_trash, ensure_ascii=False)
        self.last_trash = []

        def work():
            n = int(self._run_ops("restore", entries) or 0)
            return "%d шт." % n
        self.run_bg(work, "Возвращено из корзины:")

    def show_bookmarks_menu(self, pane, widget):
        pop = Gtk.Popover()
        pop.set_parent(widget)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(8); box.set_margin_bottom(8)
        box.set_margin_start(8); box.set_margin_end(8)

        bms = getattr(self, "bookmarks", [])
        if bms:
            for i, bm in enumerate(bms[:9], start=1):
                row = Gtk.Box(spacing=6)
                go = Gtk.Button(label="%d.  %s" % (i, bm.get("name") or bm.get("path")))
                go.add_css_class("flat")
                go.set_halign(Gtk.Align.FILL)
                go.set_hexpand(True)

                def _go(_b, path=bm.get("path")):
                    pop.popdown()
                    if path and os.path.isdir(path):
                        pane.load(path)
                    else:
                        self.toast("Папка не найдена: %s" % path)
                go.connect("clicked", _go)
                rm = Gtk.Button(label="✕")
                rm.add_css_class("flat")
                rm.set_tooltip_text("Убрать закладку")

                def _rm(_b, item=bm):
                    self.bookmarks = [x for x in self.bookmarks if x is not item and x != item]
                    self.win.save_state()
                    pop.popdown()
                    self.toast("Закладка удалена")
                rm.connect("clicked", _rm)
                row.append(go)
                row.append(rm)
                box.append(row)
        else:
            lbl = Gtk.Label(label="Закладок пока нет")
            lbl.add_css_class("dim-label")
            box.append(lbl)

        sep = Gtk.Separator()
        box.append(sep)
        add = Gtk.Button(label="＋ Добавить текущую папку…")
        add.add_css_class("flat")

        def _add(_b):
            pop.popdown()

            def on_ok(name):
                if len(self.bookmarks) >= 9:
                    self.toast("Максимум 9 закладок")
                    return
                self.bookmarks.append({"name": name, "path": pane.dir})
                self.win.save_state()
                self.toast("Закладка: %s → %s" % (name, pane.dir))
            self.ask_name("Добавить закладку", "Название", os.path.basename(pane.dir.rstrip("/")) or pane.dir,
                          "Добавить", on_ok)
        add.connect("clicked", _add)
        box.append(add)

        pop.set_child(box)
        pop.popup()

    def open_terminal(self, pane):
        term = shutil.which("kitty") or shutil.which("xterm") or "/run/current-system/sw/bin/kitty"
        try:
            subprocess.Popen([term], cwd=pane.dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.toast("Терминал открыт: %s" % pane.dir)
        except OSError as e:
            self.toast("Не удалось открыть терминал: %s" % e)

    # ---------- индикатор выполнения ----------
    def _busy_start(self, text="Выполняется…"):
        try:
            dlg = Adw.MessageDialog(transient_for=self.win, modal=False,
                                    heading="Подождите", body=text)
            bar = Gtk.ProgressBar()
            bar.set_pulse_step(0.08)
            bar.set_margin_top(6)
            bar.set_margin_bottom(6)
            bar.set_hexpand(True)
            dlg.set_extra_child(bar)
            dlg.present()
            self._busy_dlg = dlg

            def pulse():
                if self._busy_dlg is dlg:
                    bar.pulse()
                    return True
                return False
            GLib.timeout_add(120, pulse)
        except Exception:  # noqa: BLE001
            self._busy_dlg = None

    def _busy_stop(self):
        dlg, self._busy_dlg = self._busy_dlg, None
        if dlg is not None:
            try:
                dlg.close()
            except Exception:  # noqa: BLE001
                pass

    def _move_now(self, srcs, target):
        def work():
            n = 0
            for s in srcs:
                dst = os.path.join(target, os.path.basename(s))
                if os.path.realpath(s) == os.path.realpath(dst):
                    continue
                if os.path.exists(dst):
                    if os.path.isdir(dst) and not os.path.islink(dst):
                        shutil.rmtree(dst)
                    else:
                        os.remove(dst)
                shutil.move(s, dst)
                n += 1
            return n
        tp = self.win.pane_by_dir(target)
        self.run_bg(work, "Перемещено:", on_done=lambda: self.win.flash_pane(tp))

    def _clear_clipboard(self):
        self.clipboard = []
        self.win.update_clipboard_ui()

    def on_paste(self, pane=None):
        if not self.clipboard:
            self.toast("Буфер пуст — нажмите «Копировать»")
            return
        pane = pane or self.active_pane()
        target = pane.dir
        srcs = [p for p in self.clipboard if os.path.exists(p)]
        if not srcs:
            self.toast("Источник уже не существует")
            return
        existing = [os.path.basename(p) for p in srcs
                    if os.path.exists(os.path.join(target, os.path.basename(p)))]
        if existing:
            self.confirm("Заменить файлы?",
                        "В папке назначения уже есть: %s" % ", ".join(existing[:5]),
                        "Заменить", lambda: self._paste_now(srcs, target))
        else:
            self._paste_now(srcs, target)

    def _paste_now(self, srcs, target):
        def work():
            n = 0
            for s in srcs:
                dst = os.path.join(target, os.path.basename(s))
                if os.path.realpath(s) == os.path.realpath(dst):
                    continue
                if os.path.isdir(s):
                    shutil.copytree(s, dst, dirs_exist_ok=True)
                else:
                    if os.path.exists(dst):
                        os.remove(dst)
                    shutil.copy2(s, dst)
                n += 1
            return n
        tp = self.win.pane_by_dir(target)

        def _done():
            self.win.flash_pane(tp)
            self._clear_clipboard()

        self.run_bg(work, "Скопировано:", on_done=_done)

    # ---------- root ----------
    def on_root(self):
        if os.geteuid() == 0:
            self.toast("Уже работаем под root")
            return
        exe = shutil.which("commander") or os.path.abspath(sys.argv[0])
        env = os.environ
        rt = env.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
        wd = env.get("WAYLAND_DISPLAY", "wayland-1")
        dp = env.get("DISPLAY", ":0")
        rofi = shutil.which("rofi") or "/run/current-system/sw/bin/rofi"
        # helper для sudo -A: спрашивает пароль через rofi
        helper = STATE_DIR / "askpass.sh"
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            helper.write_text(
                "#!/bin/sh\n"
                "export XDG_RUNTIME_DIR='%s' WAYLAND_DISPLAY='%s' DISPLAY='%s'\n"
                "exec '%s' -dmenu -password -p 'Пароль администратора (sudo)'\n" % (rt, wd, dp, rofi))
            helper.chmod(0o700)
        except OSError:
            pass
        e = dict(env)
        e["SUDO_ASKPASS"] = str(helper)
        args = ["sudo", "-A", "env",
                "XDG_RUNTIME_DIR=%s" % rt,
                "WAYLAND_DISPLAY=%s" % wd,
                "DISPLAY=%s" % dp,
                "PATH=%s" % env.get("PATH", "/run/current-system/sw/bin:/usr/bin:/bin"),
                "HOME=/root",
                exe,
                "--left", self.win.panes[0].dir,
                "--right", self.win.panes[1].dir]
        try:
            subprocess.Popen(args, env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.toast("Введите пароль администратора в окне rofi")
        except OSError as e2:
            self.toast("Не удалось запустить sudo: %s" % e2)

    # ---------- создание папок и файлов ----------
    def ask_name(self, title, placeholder, default, ok_label, on_ok):
        dlg = Adw.MessageDialog(transient_for=self.win, modal=True, heading=title, body="")
        entry = Gtk.Entry(text=default, placeholder_text=placeholder, activates_default=True)
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", ok_label)
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def resp(_d, r):
            if r == "ok":
                name = entry.get_text().strip()
                if name:
                    on_ok(name)

        dlg.connect("response", resp)
        dlg.present()

    def on_new_folder(self, pane=None):
        pane = pane or self.active_pane()

        def ok(name):
            path = os.path.join(pane.dir, name)
            try:
                os.makedirs(path, exist_ok=False)
            except FileExistsError:
                self.toast("Уже есть: %s" % name)
                return
            except OSError as e:
                self.toast("Ошибка: %s" % e)
                return
            pane.reload()
            self.toast("Папка создана: %s" % name)

        self.ask_name("Новая папка", "Имя папки", "Новая папка", "Создать", ok)

    def on_new_textfile(self, pane=None):
        pane = pane or self.active_pane()

        def ok(name):
            if "." not in name:
                name += ".txt"
            path = os.path.join(pane.dir, name)
            if os.path.exists(path):
                self.toast("Уже есть: %s" % name)
                return
            try:
                with open(path, "w", encoding="utf-8"):
                    pass
            except OSError as e:
                self.toast("Ошибка: %s" % e)
                return
            pane.reload()
            self.toast("Файл создан: %s" % name)

        self.ask_name("Новый текстовый файл", "Имя файла", "новый.txt", "Создать", ok)

    # ---------- архивы ----------
    def _run_ops(self, *args):
        """Запускает тяжёлую операцию отдельным процессом (не тормозит UI)."""
        import subprocess
        cmd = [sys.executable, "-m", "commander.ops"] + [str(a) for a in args]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            msg = (res.stderr or res.stdout or "").strip().splitlines()
            raise RuntimeError(msg[-1] if msg else "ошибка операции")
        return res.stdout.strip()

    def on_extract(self):
        pane = self.active_pane()
        item = pane.selected_item()
        if item is None or item.is_dir or not item.name.lower().endswith(ARCHIVE_EXT):
            self.toast("Выберите архив (.zip / .tar.gz …)")
            return
        path = item.path
        target = pane.dir

        def work():
            return self._run_ops("extract", path, target)

        self.run_bg(work, "Распаковано:")

    def on_archive(self):
        pane = self.active_pane()
        items = pane.selected_items()
        if not items:
            self.toast("Выберите файл или папку для архива")
            return
        srcs = [i.path for i in items]
        if len(items) == 1:
            it = items[0]
            stem = os.path.splitext(it.name)[0] if not it.is_dir else it.name
        else:
            stem = "архив"
        zip_path = os.path.join(pane.dir, stem + ".zip")

        def do_zip():
            return self._run_ops("archive", zip_path, *srcs)

        if os.path.exists(zip_path):
            self.confirm("Заменить архив?", "Файл уже есть: %s" % os.path.basename(zip_path),
                         "Заменить", lambda: self.run_bg(do_zip, "Архив создан:"))
        else:
            self.run_bg(do_zip, "Архив создан:")

    @staticmethod
    def _make_zip(srcs, zip_path):
        if isinstance(srcs, str):
            srcs = [srcs]
        tmp = zip_path + ".tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for src in srcs:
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

    # ---------- разбить на части ----------
    def on_split(self):
        pane = self.active_pane()
        item = pane.selected_item()
        if item is None or item.is_dir:
            self.toast("Выберите файл (например, zip) для разбития на части")
            return
        size_mb = max(1, os.path.getsize(item.path) // (1024 * 1024) + 1)
        dlg = Adw.MessageDialog(transient_for=self.win, modal=True,
                                heading="Разбить файл на части",
                                body="%s\n\nРазмер одной части, МБ:" % item.name)
        spin = Gtk.SpinButton.new_with_range(1, 100000, 50)
        spin.set_value(min(500, size_mb))
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_halign(Gtk.Align.CENTER)
        box.append(Gtk.Label(label="МБ"))
        box.append(spin)
        dlg.set_extra_child(box)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Разбить")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def resp(_d, r):
            if r != "ok":
                return
            mb = int(spin.get_value())
            path = item.path
            self.run_bg(lambda: self._split(path, mb), "Разбито:")

        dlg.connect("response", resp)
        dlg.present()

    @staticmethod
    def _split(path, mb):
        chunk = mb * 1024 * 1024
        total = os.path.getsize(path)
        n = (total + chunk - 1) // chunk
        base = os.path.basename(path)
        with open(path, "rb") as f:
            for i in range(n):
                part = "%s.part%03d" % (path, i + 1)
                with open(part, "wb") as out:
                    left = chunk
                    while left > 0:
                        buf = f.read(min(1024 * 1024, left))
                        if not buf:
                            break
                        out.write(buf)
                        left -= len(buf)
        return "%s на %d частей (.part001 …)" % (base, n)

    # ---------- просмотр ----------
    def on_view(self):
        pane = self.active_pane()
        item = pane.selected_item()
        if item is None:
            self.toast("Выберите файл для просмотра")
            return
        if item.is_dir:
            self.toast("Папка: откройте её двойным щелчком. Просмотр — для файлов")
            return
        self.open_preview(item.path)

    def open_preview(self, path):
        if not os.path.isfile(path):
            return
        if self._preview is not None:
            try:
                self._preview.destroy()
            except Exception:  # noqa: BLE001
                pass
        w = PreviewWindow(self.win, path)
        self._preview = w
        w.present()


def parse_args(argv):
    left = right = None
    i = 0
    while i < len(argv):
        if argv[i] == "--left" and i + 1 < len(argv):
            left = argv[i + 1]
            i += 2
        elif argv[i] == "--right" and i + 1 < len(argv):
            right = argv[i + 1]
            i += 2
        else:
            i += 1
    return left, right


def load_css():
    try:
        css_file = Path(__file__).resolve().parent / "style.css"
        if css_file.exists():
            css = css_file.read_text(encoding="utf-8")
            provider = Gtk.CssProvider()
            if hasattr(provider, "load_from_string"):
                provider.load_from_string(css)
            else:
                provider.load_from_data(css.encode("utf-8"))
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    except Exception as e:  # noqa: BLE001
        print("CSS:", e, file=sys.stderr)


def main():
    left, right = parse_args(sys.argv[1:])
    app = CommanderApp()
    app.left_arg = left
    app.right_arg = right
    return app.run(None)


if __name__ == "__main__":
    sys.exit(main())
