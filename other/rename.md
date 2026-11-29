# Журнал переименования: FFprog → FFMW

Задание: `other/task.txt`, пункт 1.

**FFMW** — FFmpeg Media Wizard. Новое имя проекта, докер-образа, deb-пакета и
команды запуска. Старое имя — **FFprog**.

Журнал составлен по фактическому содержимому проекта (проверено `grep -rn -i ffprog`),
а не по предположениям.

---

## 0. Правило замены

Замена механическая, регистр сохраняется по трём правилам:

| Было | Стало | Где встречается |
|---|---|---|
| `ffprog` (нижний регистр) | `ffmw` | имена пакетов, образов, команд, файлов, путей, префиксы temp-каталогов |
| `FFprog` (смешанный регистр) | `FFMW` | названия в текстах, заголовках, комментариях, `Name=` в .desktop |
| `FFPROG` (верхний регистр) | `FFMW` | только переменные окружения: `FFPROG_APP_DIR`, `FFPROG_STAGE`, `FFPROG_IMAGE` |

Порядок применения: сначала `FFPROG`, затем `FFprog`, затем `ffprog` — иначе
`FFPROG_STAGE` после первой замены превратился бы в `ffmw_STAGE`.

**Исключение из правила:** в `build_deb.py` есть `HOMEPAGE` с ником автора
`galiyanakex-prog` — это имя пользователя GitHub, а не имя проекта. Меняется
только хвост `/ffprog` → `/ffmw`.

Всего вхождений старого имени: **532** в **21** файле (без `.git/`, `__pycache__/`).

---

## 1. Переименование файлов и папок

| Было | Стало | Комментарий |
|---|---|---|
| `app.py` | `main.py` | Точка входа проекта (требование задания). Ссылки на файл — в 9 местах, см. §2 |
| `ffprog.svg` | `ffmw.svg` | Иконка приложения: используется в `build_deb.py`, `Dockerfile`, `install_shortcut.sh`, README |
| `run-ffprog.sh` | `run-ffmw.sh` | Обёртка запуска Docker-образа: используется в `build_image.py`, `.dockerignore`, документации |
| `FFprog/` | `FFMW/` | Каталог проекта (выполняется последним, см. §8) |

Внутри `.git/` ничего не меняется: папка переезжает целиком, история коммитов
сохраняется.

---

## 2. Код и сборка

### 2.1 `app.py` → `main.py`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 730 | `APP_DIR для deb-установки — это /usr/lib/ffprog` | `/usr/lib/ffmw` | Комментарий в docstring `_home_dir()`: поясняет, где лежит код при deb-установке |

Больше в файле имя проекта не встречается. Имя файла меняется целиком
(`mv app.py main.py`), содержимое — только строка 730.

### 2.2 `build_deb.py` — сборщик deb-пакета

Главное: почти все пути пакета строятся из одной переменной `PKG`.
Поменяли `PKG` — поменялись `/usr/lib/…`, `/usr/bin/…`, имена `.desktop`,
`.svg`, `Package:` в control и каталог документации.

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `"""Сборка deb-пакета ffprog.` | `ffmw` | Docstring модуля |
| 9 | `deb/ffprog_<VERSION>_all.deb` | `deb/ffmw_<VERSION>_all.deb` | Пример запуска в docstring |
| **27** | `PKG = "ffprog"` | `PKG = "ffmw"` | **Ключевая переменная**: имя пакета, каталога кода, бинарника, ярлыка, иконки, документации |
| **28** | `VERSION = "1.2.0-1"` | `VERSION = "1.3.0-1"` | Версия пакета: сменилось имя, для apt это новый пакет, а не обновление |
| 30 | `HOMEPAGE = ".../galiyanakex-prog/ffprog"` | `.../ffmw` | Ссылка на репозиторий (ник автора не трогаем) |
| 44 | `RUNTIME_FILES = ("app.py", "ffmpeg_engine.py")` | `("main.py", ...)` | Состав рантайма пакета |
| 95 | `"""/usr/bin/ffprog — тот же wrapper…` | `/usr/bin/ffmw` | Docstring `write_launcher()` |
| 97 | `Старый лаунчер вызывал python3 app.py` | `python3 main.py` | Docstring: описание истории лаунчера |
| 105 | `log("написан usr/bin/ffprog")` | `usr/bin/ffmw` | Лог-сообщение сборки |
| 117 | `src = PROJECT_ROOT / "ffprog.svg"` | `ffmw.svg` | Исходник иконки |
| 122 | `shutil.copy2(src, dst / "ffprog.svg")` | `ffmw.svg` | Имя иконки внутри пакета |
| 265 | `# dpkg ставит /usr/lib/ffprog…` | `/usr/lib/ffmw` | Комментарий про `--root-owner-group` |
| 300 | `f"./usr/lib/{PKG}/app.py"` | `main.py` | Ожидаемый состав архива в `verify()` |
| 309 | `"/usr/bin/ffprog не исполняемый…"` | `ffmw` | Текст ошибки приёмки пакета |
| 362 | `# FFprog (deb-пакет).` | `FFMW` | Комментарий в шапке лаунчера `LAUNCHER_SH` |
| 367 | `echo "FFprog: для запуска нужен bash…"` | `FFMW` | Сообщение об ошибке лаунчера |
| 372 | `APP_DIR=/usr/lib/ffprog` | `/usr/lib/ffmw` | Каталог кода в лаунчере |
| 382 | `printf 'FFprog: %s\n'` | `FFMW` | Префикс ошибок лаунчера |
| 390 | `[ -f "$APP_DIR/app.py" ]` | `main.py` | Проверка целостности пакета |
| 391 | `fail "не найден $APP_DIR/app.py"` | `main.py` | Текст ошибки |
| 404 | `DISPLAY=:1 ffprog` | `ffmw` | Подсказка при отсутствии DISPLAY |
| 414 | `exec "$PYTHON" "$APP_DIR/app.py"` | `main.py` | Запуск программы из лаунчера |
| 419 | `Name=FFprog` | `Name=FFMW` | Имя в `.desktop` (меню приложений) |
| 422 | `Exec=ffprog %U` | `ffmw %U` | Команда запуска из меню |
| 423 | `Icon=ffprog` | `ffmw` | Имя иконки в `.desktop` |
| 432 | `Upstream-Name: ffprog` | `ffmw` | Поле в `copyright` |
| 482 | `rm -rf "/var/lib/ffprog"` | `ffmw` | Очистка в `POSTRM` при purge |
| 499 | `description="Собрать deb-пакет ffprog"` | `ffmw` | Описание argparse |

### 2.3 `build_image.py` — сборщик Docker-образа

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `"""Автоматическая сборка образа FFprog.` | `FFMW` | Docstring модуля |
| 14 | `--tag my/ffprog:latest` | `my/ffmw:latest` | Пример в docstring |
| **33** | `IMAGE_NAME = "ffprog"` | `IMAGE_NAME = "ffmw"` | **Ключевая переменная**: имя образа |
| 153 | `print("  ./run-ffprog.sh")` | `./run-ffmw.sh` | Подсказка после сборки |
| 167 | `docker save ... > ffprog.tar.gz` | `ffmw.tar.gz` | Подсказка переноса образа |
| 168 | `docker load < ffprog.tar.gz` | `ffmw.tar.gz` | Подсказка на целевом ПК |
| 176 | `description="...образа FFprog."` | `FFMW` | Описание argparse |
| 182 | `--tag my/ffprog:1.0` | `my/ffmw:1.0` | Пример в epilog |

### 2.4 `Dockerfile`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 1 | `# FFprog — самодостаточный образ…` | `FFMW` | Комментарий-заголовок |
| 7 | `ARG APP_DIR=/opt/ffprog` | `/opt/ffmw` | Каталог кода внутри контейнера |
| 41 | `# Пользователь ffprog.` | `ffmw` | Комментарий |
| 44 | `useradd ... ffprog` | `ffmw` | Непривилегированный пользователь контейнера |
| 48 | `COPY app.py ffmpeg_engine.py ffprog.svg ${APP_DIR}/` | `main.py ... ffmw.svg` | Копирование кода и иконки |
| 51 | `COPY ... /usr/local/bin/ffprog-entrypoint` | `ffmw-entrypoint` | Имя entrypoint-скрипта |
| 53 | `chmod 755 /usr/local/bin/ffprog-entrypoint` | `ffmw-entrypoint` | Права на entrypoint |
| 56 | `chown -R ffprog:ffprog ${APP_DIR}` | `ffmw:ffmw` | Владелец файлов приложения |
| 58 | `ENV FFPROG_APP_DIR=${APP_DIR}` | `FFMW_APP_DIR` | Переменная окружения |
| 59 | `HOME=/home/ffprog` | `/home/ffmw` | Домашний каталог пользователя |
| 62 | `ENTRYPOINT [... "/usr/local/bin/ffprog-entrypoint"]` | `ffmw-entrypoint` | Точка входа контейнера |
| 65 | `LABEL ... title="FFprog"` | `"FFMW"` | Метка образа |

### 2.5 `.dockerignore`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 20 | `run-ffprog.sh` | `run-ffmw.sh` | Исключение из контекста сборки (файл хоста, в образ не нужен) |

### 2.6 `install_shortcut.sh` — ярлык в меню приложений

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `# Ставит ярлык FFprog…` | `FFMW` | Комментарий |
| 21 | `DESKTOP_FILE="$TARGET_DIR/ffprog.desktop"` | `ffmw.desktop` | Имя файла ярлыка |
| 23 | `[ -f "$APP_DIR/app.py" ]` | `main.py` | Проверка «папка проекта на месте» |
| 24 | `echo "FFprog: ... нет app.py…"` | `FFMW: ... нет main.py` | Сообщение об ошибке |
| 54 | `Name=FFprog` | `FFMW` | Имя пункта в меню |
| 58 | `Icon=$APP_DIR/ffprog.svg` | `ffmw.svg` | Иконка ярлыка |

### 2.7 `run.sh` — локальный запуск

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `# Запуск FFprog одним действием…` | `FFMW` | Комментарий |
| 8 | `echo "FFprog: в run.sh windows-переносы…"` | `FFMW` | Сообщение самопочинки CRLF |
| 23 | `echo "FFprog: для запуска нужен bash…"` | `FFMW` | Сообщение об ошибке |
| 45 | `printf 'FFprog: %s\n'` | `FFMW` | Префикс ошибок функции `fail()` |
| 53 | `# рядом с run.sh нет app.py` | `main.py` | Комментарий |
| 54 | `[ -f "$APP_DIR/app.py" ]` | `main.py` | Проверка наличия программы |
| 55 | `fail "рядом с run.sh не найден app.py…"` | `main.py` | Текст ошибки |
| 88 | `exec "$PYTHON" "$APP_DIR/app.py"` | `main.py` | Запуск программы |

### 2.8 `run-ffprog.sh` → `run-ffmw.sh` — запуск из Docker

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `# Запуск GUI FFprog из Docker-образа…` | `FFMW` | Комментарий-заголовок |
| 8–12 | `./run-ffprog.sh`, `smoke`, `test`, `version`, `bash` | `./run-ffmw.sh` | Примеры подкоманд в комментарии |
| 13 | `FFPROG_IMAGE=my/ffprog:1.0 ./run-ffprog.sh` | `FFMW_IMAGE=my/ffmw:1.0 ./run-ffmw.sh` | Пример переопределения образа |
| 27 | `echo "FFprog: для запуска нужен bash…"` | `FFMW` | Сообщение об ошибке |
| 32 | `IMAGE="${FFPROG_IMAGE:-ffprog:latest}"` | `"${FFMW_IMAGE:-ffmw:latest}"` | Переменная и образ по умолчанию |
| 63 | `--env "XAUTHORITY=/tmp/ffprog.Xauthority"` | `/tmp/ffmw.Xauthority` | Временный файл X-авторизации |
| 64 | `--volume "${XAUTHORITY}:/tmp/ffprog.Xauthority:ro"` | `/tmp/ffmw.Xauthority` | Точка монтирования |

### 2.9 `ffmpeg_engine.py` — движок (не зависит от интерфейса)

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 204 | `# …которые FFprog понимает как видео.` | `FFMW` | Комментарий к списку расширений |
| 552 | `"после чего перезапустите FFprog."` | `FFMW` | Текст ошибки для пользователя |
| 988 | `tempfile.mkdtemp(prefix="ffprog_")` | `ffmw_` | Префикс temp-каталога цепочки |
| 1060 | `tempfile.mkdtemp(prefix="ffprog_concat_")` | `ffmw_concat_` | Префикс temp-каталога склейки |

---

## 3. Docker-файлы

### 3.1 `docker/docker-entrypoint.sh`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `# Entrypoint образа FFprog.` | `FFMW` | Комментарий-заголовок |
| 6 | `# ...пользователя ffprog к значениям хоста` | `ffmw` | Комментарий о стадии 1 |
| 14 | `APP_DIR="${FFPROG_APP_DIR:-/opt/ffprog}"` | `"${FFMW_APP_DIR:-/opt/ffmw}"` | Переменная и каталог по умолчанию |
| 18 | `RUN_AS="ffprog"` | `ffmw` | Имя пользователя, от которого идёт работа |
| 20 | `STAGE="${FFPROG_STAGE:-0}"` | `FFMW_STAGE` | Переменная стадии (защита от рекурсии) |
| 22 | `log() { printf '[ffprog-entrypoint] …` | `[ffmw-entrypoint]` | Префикс логов |
| 32 | `exec /usr/bin/python3 "$APP_DIR/app.py"` | `main.py` | Запуск GUI-действия |
| 41 | `printf 'FFprog image\n'` | `FFMW` | Ответ подкоманды `version` |
| 65 | `export FFPROG_STAGE=1` | `FFMW_STAGE` | Переход на стадию 1 |
| 74 | `export FFPROG_STAGE=2` | `FFMW_STAGE` | Переход на стадию 2 |
| 84 | `# ...переназначаем ffprog` | `ffmw` | Комментарий про UID/GID |
| 111 | `HOME_DIR="/home/ffprog"` | `/home/ffmw` | Домашний каталог (запасной вариант) |
| 123 | `XDG_RUNTIME_DIR="$TMPDIR/ffprog-runtime-$$"` | `ffmw-runtime` | Временный каталог сессии |
| 137 | `export FFPROG_STAGE=2` | `FFMW_STAGE` | Переход на стадию 2 перед сбросом привилегий |

### 3.2 `docker/smoke_ffmpeg.py`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 2 | `"""Проверка самодостаточности образа FFprog…` | `FFMW` | Docstring модуля |
| 142 | `tempfile.mkdtemp(prefix="ffprog_smoke_")` | `ffmw_smoke_` | Префикс temp-каталога проверки |

---

## 4. Тесты

### 4.1 `tests/test_gui.py`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 28 | `import app as app_mod` | `import main as app_mod` | Меняется только имя модуля; псевдоним `app_mod` остаётся, чтобы не править 20 обращений ниже |
| 35 | `tempfile.mkdtemp(prefix="ffprog_gui_")` | `ffmw_gui_` | Префикс temp-каталога теста |

### 4.2 `tests/test_engine.py`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 230 | `tempfile.mkdtemp(prefix="ffprog_dl_")` | `ffmw_dl_` | Префикс temp-каталога теста скачивания |
| 566 | `tempfile.mkdtemp(prefix="ffprog_test_")` | `ffmw_test_` | Префикс temp-каталога интеграционных прогонов |

Тесты не проверяют имя проекта напрямую, поэтому больше правок нет.

---

## 5. Документация

### 5.1 `README.md` (34 вхождения)

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 1 | `# FFprog` | `# FFMW` | Заголовок проекта |
| 3 | `![Иконка FFprog](ffprog.svg)` | `FFMW`, `ffmw.svg` | Картинка в шапке |
| 5, 7 | `**FFprog — простая…**`, `а FFprog даёт…` | `FFMW` | Вводный абзац |
| 106 | `FFprog при запуске покажет окно…` | `FFMW` | Примечание о проверке ffmpeg |
| 122 | `cd /путь/к/FFprog` | `/FFMW` | Пример установки |
| 127, 130 | `app.py`, `python3 app.py` | `main.py` | Запуск напрямую |
| 140, 141, 147 | `ffprog.desktop`, `ffprog.svg`, `FFprog` | `ffmw.*`, `FFMW` | Раздел про ярлык |
| 158 | `ffprog_1.2.0-1_all.deb` | `ffmw_1.3.0-1_all.deb` | Имя готового пакета |
| 162–168 | `/usr/bin/ffprog`, `/usr/lib/ffprog/`, `.desktop`, `.svg`, `/usr/share/doc/ffprog/` | `ffmw` | Таблица «что устанавливает пакет» |
| 175, 181 | `sudo apt install ./deb/ffprog_1.2.0-1_all.deb` | `ffmw_1.3.0-1_all.deb` | Команды установки |
| 187, 193 | `ffprog`, `sudo apt remove ffprog` | `ffmw` | Запуск и удаление |
| 205, 230, 243 | `app.py` | `main.py` | Раздел «Перенос проекта» и таблица ошибок |
| 209, 210, 240 | `/старый/путь/FFprog`, `/новый/путь/FFprog` | `FFMW` | Примеры копирования |
| 247 | `./run-ffprog.sh` | `./run-ffmw.sh` | Запуск через Docker |
| 651 | `FFprog состоит из двух слоёв:` | `FFMW` | Раздел «Архитектура» |
| 653, 666, 729, 750 | `app.py` | `main.py` | Описание слоя интерфейса, диаграмма, дерево, примечание про Tkinter |
| 694 | `префиксом ffprog_` | `ffmw_` | Про temp-каталоги |
| 728 | `FFprog/` | `FFMW/` | Дерево проекта |
| 736, 738 | `run-ffprog.sh`, `ffprog.svg` | `run-ffmw.sh`, `ffmw.svg` | Дерево проекта |
| 741 | `ffprog_1.2.0-1_all.deb` | `ffmw_1.3.0-1_all.deb` | Дерево проекта |
| 837, 856 | `FFprog/other/task.txt`, `распространять FFprog` | `FFMW` | Раздел «Планы» и лицензия |
| 839 | `1. Переименовать проект c "FFprog" на "FFMW…"` | — | **Пункт выполнен** → отмечаем как сделанный |
| 843 | `5. TUI-режим: ffprog -t` | `ffmw -t` | Пункт планов (задача ещё не сделана) |

### 5.2 `docker/instruct.md` (44 вхождения)

Пошаговая инструкция для новичка: `FFprog` → `FFMW` в заголовках и тексте
(строки 1, 3, 10, 34, 36, 42, 55, 65, 256, 287, 307, 315), `ffprog:latest` →
`ffmw:latest` во всех командах (73, 75, 120, 123, 126, 129, 224, 268,
270–277, 338, 342), `run-ffprog.sh` → `run-ffmw.sh` (47, 100, 111, 241, 269,
316, 324), `ffprog.tar.gz` → `ffmw.tar.gz` (139, 142, 150, 274, 275, 326, 327),
резервная копия `gai.conf.bak.ffprog` → `.bak.ffmw` (203, 220),
`app.py` → `main.py` (48).

### 5.3 `docker/отчёт.md` (26 вхождений)

Технический отчёт о сборке образа: `FFprog` → `FFMW` (1, 4, 102, 137, 174),
`ffprog:latest` → `ffmw:latest` (25, 35), `ffprog.tar.gz` (35, 38, 165, 168),
`run-ffprog.sh` → `run-ffmw.sh` (17, 41, 60, 124–126, 130, 144, 169),
пользователь `ffprog` → `ffmw` (14, 18, 29, 57), иконка и дерево (140, 148),
`gai.conf.bak.ffprog` → `.bak.ffmw` (110), `app.py` → `main.py` (138).

### 5.4 `other/ref.py`

| Строка | Было | Стало | Объект |
|---|---|---|---|
| 26 | `initialdir="/home/u/Документы/IT/FFMPEG/FFprog"` | `/FFMPEG/FFMW` | Путь в учебном черновике (файл не исполняется) |

### 5.5 `other/check_list.md` и `other/road_map.md`

Рабочие документы по будущей задаче TUI. В них фигурируют команда запуска и
точка входа: `ffprog -t` → `ffmw -t` (check_list 1, 10, 21, 168, 169;
road_map 1, 44, 90, 93, 188, 213), `app.py` → `main.py` (check_list 16, 19, 25,
121; road_map 114, 171, 185), `run-ffprog.sh` → `run-ffmw.sh`,
`/usr/lib/ffprog/...` → `/usr/lib/ffmw/...` (check_list 167).

---

## 6. Что НЕ трогаем

| Объект | Почему |
|---|---|
| `other/отчёты/.log` | История логов переписки. Это архив, а не рабочий файл; правка исказила бы историю |
| `deb/ffprog_1.1.0-1_all.deb`, `deb/ffprog_1.2.0-1_all.deb` | Готовые артефакты прошлых версий. Старые пакеты должны остаться узнаваемыми и установкопригодными под старым именем |
| `other/task.txt` | Исходный текст задания. Это постановка, а не документация проекта — переписывать её задним числом некорректно |
| `LICENSE` | Текст GNU GPL v3, имени проекта не содержит |
| `.gitignore` | Вхождений `ffprog` нет (проверено) |
| `ffmpeg_engine.py` (имя файла) | Осмысленное имя модуля, к бренду не привязано. Меняются только тексты и префиксы temp |
| `tests/` (имена файлов) | `test_engine.py`, `test_gui.py` — описывают предмет, а не бренд |
| `.git/` | История версий: переименование не переписывает коммиты |

---

## 7. Действия в системе (не текст в файле)

### 7.1 Папка проекта

```
/home/u/Документы/IT/FFMPEG/FFprog/  →  /home/u/Документы/IT/FFMPEG/FFMW/
```

Выполняется **последней**, после правок и проверок: иначе все команды пришлось
бы набирать в новом пути, а незакрытые ссылки ломались бы на середине работы.

Побочные эффекты:

- `.git/` переезжает вместе с папкой — история коммитов не теряется;
- ранее установленный ярлык `~/.local/share/applications/ffprog.desktop`
  продолжит указывать на старый путь — его нужно удалить и выполнить
  `./install_shortcut.sh` из новой папки;
- уже установленный deb-пакет `ffprog` остаётся рабочим: он ставит файлы в
  `/usr/lib/ffprog` и от папки проекта не зависит. Новый `ffmw` встанет рядом
  как отдельный пакет.

### 7.2 deb-пакет

| Что | Было | Стало |
|---|---|---|
| Имя файла | `deb/ffprog_1.2.0-1_all.deb` | `deb/ffmw_1.3.0-1_all.deb` |
| Поле `Package:` | `ffprog` | `ffmw` |
| Каталог кода | `/usr/lib/ffprog/` | `/usr/lib/ffmw/` |
| Точка входа | `/usr/lib/ffprog/app.py` | `/usr/lib/ffmw/main.py` |
| Лаунчер | `/usr/bin/ffprog` | `/usr/bin/ffmw` |
| Ярлык меню | `/usr/share/applications/ffprog.desktop` | `ffmw.desktop` |
| Иконка | `.../apps/ffprog.svg` | `ffmw.svg` |
| Документация | `/usr/share/doc/ffprog/` | `/usr/share/doc/ffmw/` |
| Зачистка в `postrm` | `/var/lib/ffprog` | `/var/lib/ffmw` |

Всё это получается из `PKG = "ffmw"` в `build_deb.py` — отдельно править пути
не нужно. Версия поднимается до `1.3.0-1`: сменилось имя пакета.

### 7.3 Docker-образ

| Что | Было | Стало |
|---|---|---|
| Имя образа | `ffprog:latest` | `ffmw:latest` |
| `IMAGE_NAME` | `"ffprog"` | `"ffmw"` |
| Каталог в контейнере | `/opt/ffprog` | `/opt/ffmw` |
| Пользователь | `ffprog` | `ffmw` |
| Домашний каталог | `/home/ffprog` | `/home/ffmw` |
| Entrypoint | `/usr/local/bin/ffprog-entrypoint` | `ffmw-entrypoint` |
| Переменные окружения | `FFPROG_APP_DIR`, `FFPROG_STAGE`, `FFPROG_IMAGE` | `FFMW_APP_DIR`, `FFMW_STAGE`, `FFMW_IMAGE` |
| Файл образа для переноса | `ffprog.tar.gz` | `ffmw.tar.gz` |

Старый образ `ffprog:latest`, если он уже собран, останется на диске до
`docker rmi ffprog:latest`.

---

## 8. Порядок выполнения

1. Переименовать файлы: `app.py` → `main.py`, `ffprog.svg` → `ffmw.svg`,
   `run-ffprog.sh` → `run-ffmw.sh`. Сразу проверить, что у `.sh` остался бит
   исполнения.
2. Заменить тексты: `FFPROG` → `FFMW`, затем `FFprog` → `FFMW`, затем
   `ffprog` → `ffmw` во всех файлах из §2–§5 (кроме §6).
3. Проверить, что старого имени не осталось вне §6.
4. Прогнать проверки: `python3 -c "import main"`, `./run.sh --check`,
   `python3 -m unittest discover -s tests`.
5. Собрать deb-пакет (`python3 build_deb.py`) — у него есть самопроверка состава.
6. Переименовать каталог проекта.
7. Переустановить ярлык в меню, если он был установлен.

---

## 9. Чек-лист

### Этап 1. Файлы
- [ ] `app.py` → `main.py`
- [ ] `ffprog.svg` → `ffmw.svg`
- [ ] `run-ffprog.sh` → `run-ffmw.sh` (бит `+x` на месте)

### Этап 2. Код и сборка (9 файлов)
- [ ] `main.py` (стр. 730)
- [ ] `build_deb.py` (28 правок: `PKG`, `VERSION`, `HOMEPAGE`, `RUNTIME_FILES`, лаунчер, `.desktop`, `copyright`, `postrm`)
- [ ] `build_image.py` (8 правок: `IMAGE_NAME`, подсказки)
- [ ] `Dockerfile` (12 правок)
- [ ] `.dockerignore` (1)
- [ ] `install_shortcut.sh` (6)
- [ ] `run.sh` (8)
- [ ] `run-ffmw.sh` (8)
- [ ] `ffmpeg_engine.py` (4)

### Этап 3. Docker (2 файла)
- [ ] `docker/docker-entrypoint.sh` (13)
- [ ] `docker/smoke_ffmpeg.py` (2)

### Этап 4. Тесты (2 файла)
- [ ] `tests/test_gui.py` (импорт `main` + префикс temp)
- [ ] `tests/test_engine.py` (2 префикса temp)

### Этап 5. Документация (5 файлов)
- [ ] `README.md`
- [ ] `docker/instruct.md`
- [ ] `docker/отчёт.md`
- [ ] `other/check_list.md`, `other/road_map.md`
- [ ] `other/ref.py`

### Этап 6. Контроль «не трогать»
- [ ] `other/отчёты/.log` не изменён
- [ ] `deb/*.deb` на месте
- [ ] `other/task.txt` не изменён

### Этап 7. Проверки
- [ ] `grep -rIn -i ffprog` → пусто (кроме §6)
- [ ] `grep -rIn "app\.py"` → пусто (кроме `.log` и `other/task.txt`)
- [ ] `python3 -c "import main"` — без ошибок
- [ ] `./run.sh --check` — зелёный
- [ ] `python3 -m unittest discover -s tests` — тесты проходят

### Этап 8. Артефакты
- [ ] `python3 build_deb.py` → `deb/ffmw_1.3.0-1_all.deb`
- [ ] Каталог переименован в `FFMW/`