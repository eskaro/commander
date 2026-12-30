# Коммандер

Двухпанельный файловый менеджер в стиле Total Commander для Linux (GTK4 + libadwaita, Python).

## Возможности
- Две равные панели, навигация, путь в строке ввода
- Копирование / перемещение / удаление (в т.ч. несколько файлов: Ctrl+клик, Ctrl+A)
- Диалог подтверждения «Откуда → Куда» со стрелками
- Zip-архивы (одного или нескольких выделенных), распаковка zip/tar, разбиение файла на части
- Просмотр текста, картинок и видео (GStreamer)
- Вид «список» и «плитка», системные иконки темы
- Скрытые файлы (toggle), подсветка активной панели и вспышка панели-получателя
- Режим администратора («Под рутом» — только в сборке для NixOS; в Flatpak недоступен)
- Создание папок и текстовых файлов

## Установка

### Flatpak (любой дистрибутив Linux)
```bash
flatpak remote-add --if-not-exists --user flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user -y flathub org.gnome.Platform//50
flatpak install --user ./dev.hermes.Commander-v0.1.0-x86_64.flatpak
flatpak run dev.hermes.Commander
```
После установки приложение появляется в меню (раздел «Система»).

### NixOS
```nix
# configuration.nix
environment.systemPackages = [ (pkgs.callPackage ./commander.nix { }) ];
```

### Из исходников
```bash
python3 -m commander.main   # PYTHONPATH должен указывать на каталог с пакетом commander
```

## Сборка Flatpak
```bash
flatpak-builder --user --force-clean --repo=repo --default-branch=stable build-dir packaging/flatpak/dev.hermes.Commander.yaml
flatpak build-bundle repo dev.hermes.Commander-v0.1.0-x86_64.flatpak dev.hermes.Commander stable
```

## Структура
```
src/commander/   main.py, style.css
data/            иконки, .desktop, metainfo.xml
packaging/flatpak/  манифест Flatpak
commander.nix    пакет NixOS
.github/workflows/flatpak.yml  автосборка по тегу
```

## Лицензия
MIT — см. LICENSE
