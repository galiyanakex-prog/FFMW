"""Построение и выполнение команд FFmpeg для GUI-конвертера.

Модуль не зависит от tkinter, чтобы команды можно было проверять тестами.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, field
from typing import Callable, Iterable, List, Optional, Sequence
from urllib.parse import urlparse

LogCallback = Callable[[str], None]
CancelCheck = Callable[[], bool]
# Уровень окна записи в dBFS (автостоп и индикатор в интерфейсе).
LevelCallback = Callable[[float], None]

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
PACTL = "pactl"

VIDEO_FORMATS: dict[str, str] = {
    "mp4": "libx264",
    "mkv": "libx264",
    "mov": "libx264",
    "avi": "mpeg4",
    "webm": "libvpx-vp9",
}

AUDIO_FORMATS: dict[str, str] = {
    "mp3": "libmp3lame",
    "aac": "aac",
    "m4a": "aac",
    "flac": "flac",
    "ogg": "libvorbis",
    "opus": "libopus",
    "wav": "pcm_s16le",
}

# Кодеки без битрейта: качество задаётся только разрядностью/сжатием.
LOSSLESS_CODECS = {"flac", "pcm_s16le"}

# Пустой формат в «Конвертации» = «— не выбран —»: картинку вырезаем,
# а звук оставляем в контейнере, который диктует расширение результата.
AUDIO_ONLY_FORMAT = ""

CONTAINER_AUDIO_CODEC: dict[str, str] = {
    "mp4": "aac",
    "mov": "aac",
    "mkv": "aac",
    "avi": "libmp3lame",
    "webm": "libopus",
}


class EngineError(RuntimeError):
    """Ошибка, которую можно показать пользователю в messagebox."""


class CancelledError(EngineError):
    """Пользователь прервал обработку."""


# --------------------------------------------------------------------------- #
# Шкалы качества
# --------------------------------------------------------------------------- #

# Специальные варианты списков качества.
NO_VIDEO = "Без видео"
NO_AUDIO = "Без звука"
# Дорожку не трогать: там, где её не меняет ни один фильтр, это побайтовое
# копирование, а там, где фильтр обязателен, — перекодирование с битрейтом
# исходника (см. `Streams`).
COPY_QUALITY = "Без изменений"


class StreamQuality:
    """Базовый класс шкалы качества одной дорожки.

    Наследники отличаются только шкалой значений и набором спец-пунктов, поэтому
    любой инструмент (GUI сегодня, TUI в задаче 5) берёт список из одного места и
    варианты «Качества видео» перестают расходиться по инструментам.

    Видео и звук — два независимых класса: шкалы у них физически разные
    (CRF против битрейта), поэтому их длины не обязаны совпадать.
    """

    scale: dict = {}
    special: tuple = ()
    default: str = ""
    kind = ""

    @classmethod
    def choices(cls) -> list:
        """Полный список для выпадающего меню: спец-пункты, затем шкала."""
        return [*cls.special, *cls.scale]

    @classmethod
    def is_special(cls, label: Optional[str]) -> bool:
        return label in cls.special

    @classmethod
    def lookup(cls, label: Optional[str], fallback):
        """Значение шкалы; неизвестная метка не должна молча становиться дефолтом."""
        if label in cls.scale:
            return cls.scale[label]
        if label is None or label == "":
            return fallback
        raise EngineError(
            f"Неизвестное качество{cls.kind}: {label!r}. "
            f"Доступные варианты: {', '.join(cls.choices())}")


class VideoQuality(StreamQuality):
    """Качество видео: шкала CRF плюс режимы «Без видео» и «Без изменений»."""

    scale = {"Максимальное": 16, "Высокое": 18, "Среднее": 23, "Низкое": 28}
    special = (NO_VIDEO, COPY_QUALITY)
    default = "Высокое"
    kind = " видео"

    @classmethod
    def crf(cls, label: Optional[str], fallback) -> int:
        return cls.lookup(label, fallback)


class AudioQuality(StreamQuality):
    """Качество звука: шкала битрейтов плюс «Без звука» и «Без изменений»."""

    scale = {"Максимальное": "320k", "Высокое": "192k", "Среднее": "128k",
             "Низкое": "96k", "Сверх Низкое": "48k"}
    special = (NO_AUDIO, COPY_QUALITY)
    default = "Среднее"
    kind = " звука"

    @classmethod
    def bitrate(cls, label: Optional[str], fallback) -> str:
        return cls.lookup(label, fallback)


class VolumeVideoQuality(VideoQuality):
    """Видео в режиме «Громкость»: картинка фильтром не трогается.

    Поэтому «Без видео» здесь не нужен (менять нечего, а генерировать чёрный
    экран при работе со звуком бессмысленно), а «Без изменений» — значение по
    умолчанию: шаг остаётся быстрым побайтовым копированием картинки.
    """

    special = (COPY_QUALITY,)
    default = COPY_QUALITY


# Обратная совместимость: на эти словари ссылаются сборщики аргументов, тесты и
# старые вызовы. Метки не переименовываем — они встречаются в сохранённых
# сборках (deb 1.4.0, docker-образы).
VIDEO_QUALITIES: dict[str, int] = VideoQuality.scale
AUDIO_QUALITIES: dict[str, str] = AudioQuality.scale

# Качество по умолчанию: видео — «Высокое» (CRF 18), аудио — «Среднее» (128k).
DEFAULT_VIDEO_QUALITY = VideoQuality.default
DEFAULT_AUDIO_QUALITY = AudioQuality.default


# --------------------------------------------------------------------------- #
# Шаги преобразования
# --------------------------------------------------------------------------- #


@dataclass
class TrimStep:
    start: float
    end: float
    reencode: bool = True
    video_quality: str = DEFAULT_VIDEO_QUALITY
    audio_quality: str = DEFAULT_AUDIO_QUALITY

    label = "Обрезка"

    def __post_init__(self) -> None:
        if self.end <= self.start:
            raise EngineError("Конец фрагмента должен быть больше начала")


@dataclass
class ConvertStep:
    fmt: str
    quality: str = ""
    video_quality: str = DEFAULT_VIDEO_QUALITY
    audio_quality: str = DEFAULT_AUDIO_QUALITY

    label = "Конвертация"

    def __post_init__(self) -> None:
        self.fmt = self.fmt.strip().lower().lstrip(".")
        # Пустой формат — это «— не выбран —»: остаётся только звук.
        if self.fmt and self.fmt not in VIDEO_FORMATS and self.fmt not in AUDIO_FORMATS:
            raise EngineError(f"Неизвестный формат вывода: {self.fmt!r}")
        # Старое единое «качество формата» раскладываем по типам дорожек,
        # чтобы у конвертации были те же два параметра, что и у прочих шагов.
        if self.quality:
            if self.fmt in VIDEO_FORMATS:
                self.video_quality = self.quality
            else:
                self.audio_quality = self.quality


@dataclass
class ConcatStep:
    files: List[str] = field(default_factory=list)
    video_quality: str = DEFAULT_VIDEO_QUALITY
    audio_quality: str = DEFAULT_AUDIO_QUALITY

    label = "Склеивание"


@dataclass
class VolumeStep:
    value: str
    # Громкость не требует трогать картинку, поэтому видео по умолчанию
    # переносится без перекодирования — шаг остаётся быстрым.
    video_quality: str = VolumeVideoQuality.default
    audio_quality: str = DEFAULT_AUDIO_QUALITY

    label = "Громкость"


@dataclass
class SpeedStep:
    factor: float
    video_quality: str = DEFAULT_VIDEO_QUALITY
    audio_quality: str = DEFAULT_AUDIO_QUALITY

    label = "Скорость"

    def __post_init__(self) -> None:
        if self.factor <= 0:
            raise EngineError("Скорость должна быть больше нуля")


@dataclass
class DownloadStep:
    url: str
    # Готовая строка для `-f`: id варианта с сайта, «137+bestaudio/137» или
    # «bestvideo+bestaudio/best». Пусто — брать лучшее целиком.
    format_spec: str = ""
    # Контейнер, в который yt-dlp склеит раздельные видео и звук.
    merge_ext: str = ""
    # Контейнер для remux: нужен, когда поток с сайта лежит в другом контейнере,
    # чем имя выбранного файла. Перекодирования при этом не происходит.
    remux_ext: str = ""
    output_path: str = ""

    label = "Скачать по ссылке"

    def __post_init__(self) -> None:
        self.format_spec = self.format_spec.strip()
        self.merge_ext = self.merge_ext.strip().lower().lstrip(".")
        self.remux_ext = self.remux_ext.strip().lower().lstrip(".")
        if not self.url.strip():
            raise EngineError("Укажите ссылку для загрузки")
        for name in ("merge_ext", "remux_ext"):
            value = getattr(self, name)
            if value and value not in VIDEO_FORMATS:
                raise EngineError(
                    f"Неизвестный видеоконтейнер ({name}): {value!r}")


# Режимы записи звука.
RECORD_MODE_SILENCE = "silence"
RECORD_MODE_MANUAL = "manual"
RECORD_MODES = (RECORD_MODE_SILENCE, RECORD_MODE_MANUAL)

# Битрейт записи: звук уже сжатый (браузер, стрим), поэтому запас нужен,
# чтобы повторное кодирование не съело качество.
RECORD_BITRATE = "192k"
RECORD_SAMPLE_RATE = 48000
# Ниже этого уровня запись считается тишиной: цифровая тишина даёт около
# -91 dB, реальный звук — от -40 dB и выше.
SILENCE_FLOOR_DB = -80.0
# Окно измерения уровня при автостопе. Меньше — чаще дёргаем диск и CPU,
# больше — стоп запаздывает. 0.5 с совпадает с прежней точностью порций.
RECORD_LEVEL_WINDOW = 0.5
# Сколько ждать первый звук, если предел записи не задан. Без этого ожидание
# было бы бесконечным: забытая запись крутилась бы до закрытия окна.
RECORD_WAIT_FOR_SOUND = 300.0


@dataclass
class RecordStep:
    """Запись системного звука (monitor-источник звукового сервера).

    Пишется всё, что идёт в звуковую карту: браузер, плеер, любой другой
    источник. Запись идёт в реальном времени, поэтому шаг нельзя поставить в
    очередь — он выполняется отдельно от цепочки.
    """
    # "silence" — остановиться самому, когда наступит тишина;
    # "manual" — писать до явного «Стоп».
    mode: str = "silence"
    # Порог тишины и сколько её ждать до автостопа.
    silence_db: float = -50.0
    silence_seconds: float = 2.0
    # Страховка: не писать дольше N секунд (0 — без предела).
    max_seconds: float = 0.0
    # Имя источника; пусто — monitor текущего выхода по умолчанию.
    source: str = ""

    label = "Запись звука"

    def __post_init__(self) -> None:
        if self.mode not in RECORD_MODES:
            raise EngineError(f"Неизвестный режим записи: {self.mode!r}")
        if self.silence_seconds <= 0:
            raise EngineError("Тишина до остановки должна быть больше нуля")


# --------------------------------------------------------------------------- #
# Загрузка медиа по URL
# --------------------------------------------------------------------------- #

DOWNLOAD_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Специальный пункт списка вариантов: не выбирать конкретный поток, а дать
# yt-dlp взять лучшее видео+звук сам.
DOWNLOAD_BEST = "Лучшее доступное"

# Отдельные аудиозаписи ВК yt-dlp не умеет: экстрактора для ссылок /audio-… нет
# ни в одной версии, а сама страница без авторизации отдаёт только
# badbrowser.php. Проверять это лучше до запуска, иначе пользователь получает
# невнятное «код 1» вместо причины.
_VK_AUDIO_HOSTS = ("vk.com", "vk.ru", "m.vk.com", "new.vk.com")
_VK_AUDIO_PATH = re.compile(r"/audio-?\d+_\d+")

VK_AUDIO_UNSUPPORTED = (
    "Аудиозаписи ВКонтакте скачать нельзя: yt-dlp не поддерживает ссылки вида "
    "/audio-…, а сама страница без входа в аккаунт отдаёт только заглушку "
    "badbrowser.php.\n\n"
    "Что можно сделать:\n"
    "• скачать трек в браузере (или приложении ВК) и выбрать готовый файл "
    "кнопкой «Поиск…»;\n"
    "• если трек выложен в посте на стене или в видео ВК — используйте ссылку "
    "на пост или видео, они поддерживаются;\n"
    "• для своего аккаунта можно скачать аудио сторонними средствами, FFMW "
    "дальше работает с уже готовым файлом.")


def is_vk_audio_url(url: str) -> bool:
    """Ссылка на отдельную аудиозапись ВК — то, что yt-dlp не умеет."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in _VK_AUDIO_HOSTS:
        return False
    return bool(_VK_AUDIO_PATH.search(parsed.path or ""))


def _raise_if_vk_audio(url: str) -> None:
    if is_vk_audio_url(url):
        raise EngineError(VK_AUDIO_UNSUPPORTED)


def normalize_vk_url(url: str) -> str:
    """Приводит ссылку на пост ВК к домену, который понимает yt-dlp.

    Экстрактор `vk:wallpost` объявлен только для `vk.com`, поэтому ссылка
    `vk.ru/wall…` (именно такие копирует браузер) уходит в общий `generic`
    и падает на `badbrowser.php`. Видео работает на обоих доменах, а посты —
    только на vk.com, поэтому чиним именно этот случай.
    """
    text = (url or "").strip()
    try:
        parsed = urlparse(text)
    except ValueError:
        return text
    host = (parsed.netloc or "").lower()
    if host not in ("vk.ru", "www.vk.ru", "m.vk.ru"):
        return text
    path = parsed.path or ""
    # `?w=wall…` — ссылка на пост со стены сообщества.
    query = parsed.query or ""
    if not (path.startswith("/wall") or "w=wall" in query):
        return text
    new_host = "vk.com" if host == "vk.ru" else host.replace("vk.ru", "vk.com")
    return parsed._replace(netloc=new_host).geturl()

# Расширения контейнеров, которые FFMW понимает как видео.
_NATIVE_VIDEO_EXTS = set(VIDEO_FORMATS)
_NATIVE_AUDIO_EXTS = set(AUDIO_FORMATS)


@dataclass
class FormatOption:
    """Один доступный на сайте вариант файла."""
    format_id: str
    ext: str = ""
    height: Optional[int] = None
    fps: Optional[float] = None
    vcodec: str = "none"
    acodec: str = "none"
    bitrate: Optional[float] = None
    size: Optional[int] = None
    note: str = ""

    @property
    def is_video(self) -> bool:
        return self.vcodec not in ("", "none")

    @property
    def is_audio(self) -> bool:
        return self.acodec not in ("", "none")

    @property
    def label(self) -> str:
        """Понятная строка для выпадающего списка."""
        parts = []
        if self.is_video and self.height:
            parts.append(f"{self.height}p")
        elif self.is_video:
            parts.append("видео")
        if self.is_video and self.is_audio:
            parts.append("видео+звук")
        elif self.is_audio:
            parts.append("только звук")
        if self.ext:
            parts.append(self.ext.upper())
        if self.bitrate:
            parts.append(_human_bitrate(self.bitrate))
        if self.size:
            parts.append(_human_size(self.size))
        if self.note:
            parts.append(self.note)
        text = " · ".join(p for p in parts if p)
        return f"{text}  [{self.format_id}]" if text else self.format_id


def _human_bitrate(value: Optional[float]) -> str:
    if not value:
        return ""
    return f"{int(round(value))} кбит/с"


def _human_size(value: Optional[int]) -> str:
    if not value:
        return ""
    size = float(value)
    for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
        if size < 1024 or unit == "ГиБ":
            return f"≈{size:.0f} {unit}" if size >= 10 else f"≈{size:.1f} {unit}"
        size /= 1024
    return ""


def _clean_codec(value: Optional[str]) -> str:
    """yt-dlp пишет кодек как 'av01.0.08M.08' — пользователю нужен профиль."""
    return (value or "none").split(".")[0]


def parse_formats(info: dict) -> List[FormatOption]:
    """Превращает JSON от `yt-dlp -J` в список понятных вариантов."""
    options: List[FormatOption] = []
    for item in info.get("formats") or []:
        if not item.get("format_id"):
            continue
        option = FormatOption(
            format_id=str(item["format_id"]),
            ext=str(item.get("ext") or "").lower(),
            height=item.get("height"),
            fps=item.get("fps"),
            vcodec=_clean_codec(item.get("vcodec")),
            acodec=_clean_codec(item.get("acodec")),
            bitrate=item.get("tbr") or item.get("abr"),
            size=item.get("filesize") or item.get("filesize_approx"),
            note=str(item.get("format_note") or ""),
        )
        # Пустые потоки без кодеков сайтом не отдаются как файл.
        if not option.is_video and not option.is_audio:
            continue
        options.append(option)
    return _dedupe_formats(options)


def _dedupe_formats(options: List[FormatOption]) -> List[FormatOption]:
    """Убирает повторы «того же» варианта, различающиеся только фреймрейтом.

    Сайты часто отдают 1080p30 и 1080p60 одним и тем же id-потоком; список не
    должен превращаться в простыню, поэтому оставляем первый вариант пары
    (разрешение, контейнер, кодеки).
    """
    seen: set = set()
    result: List[FormatOption] = []
    for option in sorted(options, key=lambda o: (-(o.height or 0),
                                                 -(o.bitrate or 0))):
        key = (option.height, option.ext, option.vcodec, option.acodec,
               option.is_video)
        if option.is_video and key in seen:
            continue
        seen.add(key)
        result.append(option)
    return result


def format_choices(options: Sequence[FormatOption]) -> List[str]:
    """Строки для выпадающего списка: видео, затем только звук, затем «Лучшее».

    Разделителей-заголовков здесь нет: подпись каждого варианта уже содержит
    «видео+звук» или «только звук», а выбираемый пункт не должен быть строкой,
    которую невозможно скачать.
    """
    labels = [o.label for o in options if o.is_video]
    labels += [o.label for o in options if o.is_audio and not o.is_video]
    labels.append(DOWNLOAD_BEST)
    return labels


def find_format(options: Sequence[FormatOption],
                label: str) -> Optional[FormatOption]:
    """Вариант по подписи из списка (или None, если выбрано «Лучшее»)."""
    label = (label or "").strip()
    if not label or label == DOWNLOAD_BEST:
        return None
    for option in options:
        if option.label == label:
            return option
    return None


def build_format_spec(option: Optional[FormatOption]) -> str:
    """Строка `-f` для выбранного варианта.

    Видео без звука берём вместе с лучшим аудиопотоком — иначе файл выйдет
    без дорожки. Это единственная «сильная необходимость» что-то объединять:
    во всех остальных случаях поток забирается с сайта как есть.
    """
    if option is None:
        return "bestvideo+bestaudio/best"
    if option.is_video and not option.is_audio:
        return f"{option.format_id}+bestaudio/{option.format_id}"
    return option.format_id


def target_container(output_path: str) -> str:
    """Контейнер, который пользователь запросил именем файла результата."""
    ext = os.path.splitext(output_path)[1].lstrip(".").lower()
    if ext in VIDEO_FORMATS or ext in AUDIO_FORMATS:
        return ext
    return ""


def plan_download(option: Optional[FormatOption], output_path: str) -> tuple:
    """Параметры скачивания: (строка `-f`, контейнер склейки, контейнер remux).

    Правило «берём то, что есть на сайте» означает отсутствие перекодирования
    при загрузке. Remux просим только для видео: звуковые форматы вроде mp3 —
    не контейнер, и упаковать в них готовый поток без перекодирования нельзя.
    Формат и качество звука выбираются самим вариантом на сайте, поэтому
    перекодирование звука здесь не предусмотрено вовсе.
    """
    spec = build_format_spec(option)
    wanted = target_container(output_path)

    if "+" in spec:
        # Раздельные видео и звук обязаны склеиться в один файл.
        return spec, wanted if wanted in VIDEO_FORMATS else "mp4", ""
    if (option is not None and option.is_video and wanted in VIDEO_FORMATS
            and option.ext and option.ext != wanted):
        return spec, "", wanted
    return spec, "", ""


def build_download_args(url: str, output_path: str,
                        format_spec: str = "",
                        merge_ext: str = "",
                        remux_ext: str = "") -> List[str]:
    """Собирает аргументы yt-dlp для выбранного варианта (без запуска).

    Ключевое правило: пока хватает того, что отдаёт сайт, ничего не
    перекодируем. Контейнер подклеиваем только когда видео и звук лежат
    раздельно и их обязательно надо объединить.
    """
    if not url.strip():
        raise EngineError("Укажите ссылку для загрузки")
    _raise_if_vk_audio(url)
    url = normalize_vk_url(url)

    args = ["--no-playlist", "--newline"]
    spec = (format_spec or "").strip() or "bestvideo+bestaudio/best"
    args += ["-f", spec]
    # "+": в запросе несколько потоков — без явного контейнера yt-dlp может
    # выбрать mkv даже там, где пользователь рассчитывает на mp4.
    if merge_ext and "+" in spec:
        args += ["--merge-output-format", merge_ext]
    elif remux_ext:
        args += ["--remux-video", remux_ext]

    args += ["-o", output_path, url]
    return args


def list_download_formats(
    url: str,
    log: Optional[LogCallback] = None,
    should_cancel: Optional[CancelCheck] = None,
) -> List[FormatOption]:
    """Спрашивает сайт, какие варианты файлов доступны.

    Без yt-dlp список получить нельзя — возвращаем пустой, и интерфейс
    предложит скачать «Лучшее доступное» напрямую.
    """
    log = log or (lambda _msg: None)
    if not url.strip():
        raise EngineError("Укажите ссылку для загрузки")
    _raise_if_vk_audio(url)
    url = normalize_vk_url(url)

    yt_dlp_path = shutil.which("yt-dlp")
    if yt_dlp_path is None:
        raise EngineError(
            "Чтобы увидеть доступные варианты, нужен yt-dlp. "
            "Установите его: sudo apt install yt-dlp (или pip install yt-dlp).")

    cmd = [yt_dlp_path, "--no-playlist", "-J", url]
    log("$ " + " ".join(_quote(part) for part in cmd))
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)
    except OSError as exc:
        raise EngineError(f"Не удалось запустить yt-dlp: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise EngineError("Сайт не ответил за 60 секунд — попробуйте позже") from exc

    if should_cancel and should_cancel():
        raise CancelledError("Получение списка вариантов прервано")
    if proc.returncode != 0:
        raise EngineError(_download_error_message(
            proc.returncode, proc.stderr or ""))
    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise EngineError("Не удалось разобрать ответ сайта") from exc
    # Для плейлиста yt-dlp отдаёт массив записей; нам нужна первая —
    # --no-playlist не спасает, когда ссылаются прямо на плейлист.
    if isinstance(info, list):
        info = info[0] if info else {}
    return parse_formats(info)


def download_media(
    url: str,
    output_path: str,
    format_spec: str = "",
    merge_ext: str = "",
    remux_ext: str = "",
    log: Optional[LogCallback] = None,
    should_cancel: Optional[CancelCheck] = None,
) -> str:
    """Скачать выбранный вариант по URL через yt-dlp (или fallback на urllib).

    Возвращает путь к сохранённому файлу. Перекодирования здесь нет вовсе:
    формат и качество даёт сам сайт, а файл с сайта остаётся как есть —
    максимум выполняется remux (переупаковка без перекодирования). Если нужен
    другой формат или качество, это делает шаг «Конвертация» уже после
    скачивания.
    """
    log = log or (lambda _msg: None)
    out_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(out_dir, exist_ok=True)
    _raise_if_vk_audio(url)

    yt_dlp_path = shutil.which("yt-dlp")
    if yt_dlp_path is None:
        return _download_direct(url, output_path, log, should_cancel)

    args = build_download_args(url, output_path, format_spec, merge_ext,
                                remux_ext)
    _run_yt_dlp(yt_dlp_path, args, log, should_cancel)
    downloaded = _resolve_downloaded(
        output_path, remux_ext or merge_ext or "mp4")
    log(f"Загружено: {downloaded}")
    return downloaded


def _download_error_message(returncode: int, output: str) -> str:
    """Переводит вывод yt-dlp в понятную причину, а не в «код 1».

    Часть отказов не лечится ни обновлением yt-dlp, ни проверкой ссылки,
    поэтому общий текст «проверьте адрес» вводит в заблуждение.
    """
    text = output or ""
    if "badbrowser.php" in text or re.search(r"vk\.[a-z]+/audio", text):
        return VK_AUDIO_UNSUPPORTED
    if "hid his wall" in text or "hide their page" in text:
        return ("Автор скрыл эту страницу от просмотра без входа в аккаунт — "
                "скачать пост с аудио нельзя. Скачайте треки в браузере под "
                "своим аккаунтом и выберите готовые файлы кнопкой «Поиск…».")
    if "Unsupported URL" in text:
        return ("yt-dlp не знает этот адрес. Поддерживаются видео YouTube, VK "
                "Video и ещё ~1800 сайтов; прямые ссылки на медиафайлы тоже "
                "подходят. Проверьте, что ссылка ведёт на страницу с файлом, "
                "а не на профиль или список.")
    if "Sign in to confirm" in text or "login required" in text.lower():
        return ("Сайт требует входа в аккаунт. yt-dlp не может авторизоваться "
                "в FFMW — скачайте файл в браузере и выберите его кнопкой "
                "«Поиск…».")
    if "is not a valid URL" in text:
        return "Это не похоже на ссылку. Скопируйте адрес из строки браузера."
    return (f"yt-dlp завершился с кодом {returncode}. Проверьте ссылку и "
            f"попробуйте обновить yt-dlp командой 'yt-dlp -U'.")


def _run_yt_dlp(yt_dlp_path: str, args: List[str], log: LogCallback,
               should_cancel: Optional[CancelCheck]) -> None:
    """Запускает yt-dlp, пишет в журнал прогресс и реагирует на отмену."""
    cmd = [yt_dlp_path, *args]
    log("$ " + " ".join(_quote(part) for part in cmd))
    try:
        # stdin закрыт: yt-dlp умеет запрашивать логин/пароль с консоли, и
        # такой запрос остановил бы загрузку без какого-либо сообщения в журнал.
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
    except OSError as exc:
        raise EngineError(f"Не удалось запустить yt-dlp: {exc}") from exc

    assert proc.stdout is not None
    tail: List[str] = []
    try:
        for line in proc.stdout:
            if should_cancel and should_cancel():
                proc.kill()
                proc.wait()
                raise CancelledError("Загрузка прервана пользователем")
            line = line.strip()
            if line:
                log(line)
                # Последние строки нужны, чтобы объяснить отказ словами
                # пользователя, а не кодом возврата.
                tail.append(line)
                if len(tail) > 40:
                    del tail[0]
    finally:
        proc.stdout.close()
    returncode = proc.wait()

    if returncode != 0:
        raise EngineError(_download_error_message(returncode, "\n".join(tail)))


def _resolve_downloaded(output_path: str, fmt: str) -> str:
    """yt-dlp иногда дописывает расширение — находим реальный файл."""
    if os.path.isfile(output_path):
        return output_path
    base, _ext = os.path.splitext(output_path)
    for candidate_ext in (f".{fmt}", ".mp4", ".mkv", ".webm", ".mp3",
                          ".m4a", ".opus", ".ogg", ".flac", ".wav"):
        candidate = base + candidate_ext
        if os.path.isfile(candidate):
            return candidate
    raise EngineError(f"Не удалось найти загруженный файл: {output_path}")


def _download_direct(url: str, output_path: str,
                     log: LogCallback,
                     should_cancel: Optional[CancelCheck]) -> str:
    """Загрузка по прямой ссылке без yt-dlp (прямые .mp4/.mp3 и т.п.)."""
    parsed = url.split("?")[0].split("#")[0]
    ext = os.path.splitext(parsed)[1].lower()
    site = parsed.split("/")[2] if "//" in parsed else parsed
    if ext not in (".mp4", ".mkv", ".webm", ".mov", ".avi", ".mp3", ".aac",
                   ".m4a", ".flac", ".ogg", ".opus", ".wav"):
        raise EngineError(
            "Для загрузки с VK, YouTube и подобных сайтов нужен yt-dlp. "
            "Установите его: sudo apt install yt-dlp (или pip install yt-dlp), "
            "после чего перезапустите FFMW.")

    request = urllib.request.Request(url, headers={"User-Agent": DOWNLOAD_UA})
    try:
        with urllib.request.urlopen(request) as response, \
                open(output_path, "wb") as handle:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if should_cancel and should_cancel():
                    raise CancelledError("Загрузка прервана пользователем")
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if total:
                    log(f"… {done // 1024} КиБ из {total // 1024} КиБ")
    except urllib.error.URLError as exc:
        raise EngineError(f"Не удалось скачать {url}: {exc}") from exc
    except OSError as exc:
        raise EngineError(f"Ошибка записи файла загрузки: {exc}") from exc

    log(f"Загружено: {output_path}")
    return output_path


# --------------------------------------------------------------------------- #
# Параллельные загрузки
# --------------------------------------------------------------------------- #


@dataclass
class DownloadRow:
    """Данные одной строки скачивания."""
    url: str = ""
    format_spec: str = ""
    merge_ext: str = ""
    remux_ext: str = ""
    output_path: str = ""
    # Состояние: "idle" | "downloading" | "done" | "error"
    status: str = "idle"
    error: str = ""
    downloaded_path: str = ""
    # Список вариантов, загруженных через yt-dlp
    options: List[FormatOption] = field(default_factory=list)
    variant_label: str = DOWNLOAD_BEST


def download_many(
    rows: List[DownloadRow],
    log: LogCallback,
    should_cancel: Optional[CancelCheck] = None,
    max_workers: int = 4,
) -> List[DownloadRow]:
    """Скачать несколько файлов параллельно.

    Каждая строка обрабатывается в отдельном потоке. Лог пишется с префиксом
    «[N]», чтобы строки разных загрузок не смешивались. Возвращает список
    строк с обновлёнными полями ``status``, ``downloaded_path`` и ``error``.
    """
    lock = threading.Lock()

    def _prefixed_log(prefix: str, msg: str) -> None:
        log(f"[{prefix}] {msg}")

    def _worker(index: int, row: DownloadRow) -> None:
        row_log = lambda msg: _prefixed_log(str(index + 1), msg)
        run_download_row(row, row_log, should_cancel)

    # Запускаем потоки — каждая загрузка независима.
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_worker, i, row) for i, row in enumerate(rows)]
        for fut in concurrent.futures.as_completed(futures):
            fut.result()  # броснет исключение, если worker упал не через except

    return rows


def run_download_row(row: DownloadRow,
                     log: LogCallback,
                     should_cancel: Optional[CancelCheck] = None) -> DownloadRow:
    """Скачать одну строку, обновив её статус. Никогда не бросает EngineError.

    Отдельная функция потому, что в GUI каждая строка запускается своей
    кнопкой и живёт в своём потоке: ошибка одной загрузки не должна мешать
    остальным и не должна превращаться в трассировку Python в рабочем потоке.
    """
    try:
        if should_cancel and should_cancel():
            row.status = "error"
            row.error = "Отменено"
            return row
        row.status = "downloading"
        row.error = ""
        path = download_media(
            row.url, row.output_path, row.format_spec, row.merge_ext,
            row.remux_ext, log, should_cancel)
        row.status = "done"
        row.downloaded_path = path
    except CancelledError:
        row.status = "error"
        row.error = "Отменено"
    except EngineError as exc:
        row.status = "error"
        row.error = str(exc)
    except Exception as exc:  # noqa: BLE001 - статус строки важнее стека
        row.status = "error"
        row.error = f"Непредвиденная ошибка: {exc}"
    return row


# --------------------------------------------------------------------------- #
# Утилиты
# --------------------------------------------------------------------------- #


def audio_bitrate(quality: Optional[str]) -> str:
    """Битрейт по названию качества звука.

    Раньше неизвестное имя молча превращалось в средний битрейт, и опечатка
    давала неверный файл без единого сообщения. Теперь это ошибка: спец-пункты
    («Без изменений», «Без звука») обрабатываются до вызова, а не здесь.
    """
    return AudioQuality.bitrate(quality, AUDIO_QUALITIES[DEFAULT_AUDIO_QUALITY])


def step_qualities(step: object) -> tuple:
    """Пара (видеокачество, аудиокачество) шага; у старых шагов — дефолты."""
    return (getattr(step, "video_quality", DEFAULT_VIDEO_QUALITY),
            getattr(step, "audio_quality", DEFAULT_AUDIO_QUALITY))


def keeps_video(streams: Streams, quality: Optional[str]) -> bool:
    """Останется ли видеодорожка на выходе шага."""
    return streams.has_video and quality != NO_VIDEO


def keeps_audio(streams: Streams, quality: Optional[str]) -> bool:
    """Останется ли аудиодорожка на выходе шага."""
    return streams.has_audio and quality != NO_AUDIO


def ensure_not_empty(streams: Streams, video_quality: Optional[str],
                     audio_quality: Optional[str]) -> None:
    """Файл без обеих дорожек — заведомо испорченный результат."""
    if keeps_video(streams, video_quality) or keeps_audio(streams, audio_quality):
        return
    raise EngineError(
        "В файле не останется ни одной дорожки — снимите «Без видео» "
        "или «Без звука»")


# Размер генерируемого чёрного экрана: минимальный, который ещё принимают
# бытовые плееры. Оба измерения чётные — требование x264/vp9 к yuv420p.
BLACK_VIDEO_SOURCE = "color=c=black:s=64x36:r=10"
# У чёрного кадра нет деталей, поэтому низкое качество неразличимо на глаз,
# зато даёт самый маленький файл.
BLACK_VIDEO_QUALITY = "Низкое"


def black_video_inputs(source: str) -> tuple:
    """Входы команды, где вход 0 — генерируемый чёрный экран, а файл — вход 1.

    Возвращает аргументы входов и индекс реального файла: все `-map` обязаны
    строиться от него, иначе дорожки возьмутся не из того источника.
    """
    return (["-f", "lavfi", "-i", BLACK_VIDEO_SOURCE, "-i", source], 1)


def black_video_maps(source_index: int) -> List[str]:
    """Звук — из файла, картинка — из генератора."""
    return ["-map", f"{source_index}:a:0", "-map", "0:v:0"]


def black_video_limit(duration: float) -> List[str]:
    """Точная длительность результата.

    Одного `-shortest` мало: при низком fps генератора (10 кадров/с) муксер
    успевает дописать лишние кадры, и файл выходит длиннее звука (проверено:
    5.7 с вместо 4.0). Поэтому длительность задаётся явно, а `-shortest`
    остаётся страховкой на случай, когда её определить не удалось.
    """
    if duration > 0:
        return ["-shortest", "-t", f"{duration:.3f}"]
    return ["-shortest"]


def check_black_video(streams: Streams, target_ext: str) -> None:
    """«Без видео» возможен только там, где есть что заменить и куда писать."""
    if not streams.has_video:
        raise EngineError(
            "В файле нет видеодорожки — заменять чёрным экраном нечего")
    if not streams.has_audio:
        # Без звука чёрный экран бесконечен: -shortest нечего ограничивать,
        # и ffmpeg не завершится.
        raise EngineError(
            "«Без видео» требует аудиодорожки: иначе длительность результата "
            "не определена")
    if target_ext in AUDIO_FORMATS:
        raise EngineError(
            "В аудиоформат нельзя добавить видеодорожку — выберите "
            "видео-контейнер (mp4, mkv, webm) или снимите «Без видео»")


# --------------------------------------------------------------------------- #
# Утилиты
# --------------------------------------------------------------------------- #


def check_binaries(needs_record: bool = False) -> None:
    for tool in (FFMPEG, FFPROBE):
        if shutil.which(tool) is None:
            raise EngineError(f"Не найдена утилита {tool!r} в PATH. Установите FFmpeg.")
    if needs_record and shutil.which(PACTL) is None:
        raise EngineError(
            "Для записи звука нужна утилита 'pactl'. Установите пакет "
            "pulseaudio-utils (или pipewire-pulse).")


# --------------------------------------------------------------------------- #
# Запись системного звука
# --------------------------------------------------------------------------- #


def list_monitor_sources() -> List[str]:
    """Monitor-источники звукового сервера — то, что можно записать.

    Monitor повторяет всё, что уходит в звуковую карту: браузер, плеер,
    уведомления. Другие источники (микрофон) намеренно не предлагаем: задача —
    записать звук, который играет, а не голос с микрофона.
    """
    if shutil.which(PACTL) is None:
        return []
    try:
        result = subprocess.run([PACTL, "list", "short", "sources"],
                                stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    names = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].endswith(".monitor"):
            names.append(parts[1])
    return names


def default_monitor_source() -> str:
    """Monitor текущего устройства вывода: `pactl get-default-sink` + .monitor."""
    if shutil.which(PACTL) is None:
        raise EngineError(
            "Запись звука недоступна: не найдена утилита 'pactl'. "
            "Установите pulseaudio-utils (или pipewire-pulse).")
    try:
        result = subprocess.run([PACTL, "get-default-sink"],
                                stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EngineError(f"Не удалось спросить звуковой сервер: {exc}") from exc
    sink = (result.stdout or "").strip()
    if result.returncode != 0 or not sink:
        # Сервер может быть не запущен — тогда monitor-источника нет вовсе.
        sources = list_monitor_sources()
        if sources:
            return sources[0]
        raise EngineError(
            "Не удалось определить устройство вывода звука. Проверьте, что "
            "звуковой сервер (PipeWire или PulseAudio) запущен.")
    return f"{sink}.monitor"


def record_level_filter() -> str:
    """Фильтр, печатающий уровень каждого окна в stderr.

    Нужен автостопу: уровень читается из того же процесса, что пишет файл,
    поэтому запись остаётся непрерывной. Порции с перезапуском ffmpeg для
    этого не годятся — каждый запуск «съедает» около 0.3 с звука, и на
    длинной записи теряются десятки секунд (замерено: 37% при порции 0.5 с).

    `aresample` ставим намеренно: monitor-источник обычно 48 кГц, но если
    устройство работает на 44.1 кГц, окно в 24000 отсчётов длиннее 0.5 с,
    и порог выдержки тишины съехал бы.
    """
    samples = int(RECORD_SAMPLE_RATE * RECORD_LEVEL_WINDOW)
    return (f"aresample={RECORD_SAMPLE_RATE},"
            f"asetnsamples=n={samples}:p=0,"
            "astats=metadata=1:reset=1,"
            "ametadata=print:key=lavfi.astats.Overall.RMS_level")


def parse_rms_level(line: str) -> Optional[float]:
    """Уровень из строки `ametadata`; None — если строка про другое.

    В тишине ffmpeg печатает `-inf`, и это валидное значение: оно ниже
    любого порога, то есть корректно считается тишиной.
    """
    if "RMS_level=" not in line:
        return None
    try:
        return float(line.split("RMS_level=")[1].split()[0])
    except (IndexError, ValueError):
        return None


def build_record_args(target: str, step: RecordStep,
                      source_name: str = "",
                      with_level: bool = False) -> List[str]:
    """Аргументы записи системного звука в файл.

    Длительность заранее неизвестна — её определяет либо тишина (её ловит
    `record_audio`, а не фильтр: живой источник не заканчивается, и ffmpeg
    сам не выйдет), либо кнопка «Стоп». `max_seconds` ограничивает запись
    сверху, чтобы забытая запись не заполнила диск.

    `with_level` добавляет фильтр уровней: с ним процесс заодно сообщает,
    насколько громко звучит источник, и автостоп не рвёт запись на порции.
    """
    ext = container_ext(target)
    if ext and ext not in AUDIO_FORMATS:
        raise EngineError(
            f"Запись звука пишется в аудиоформат, а выбрано расширение "
            f".{ext}. Укажите .mp3, .wav, .flac или .ogg")
    source = source_name or step.source or default_monitor_source()
    args = ["-y", "-f", "pulse", "-i", source]
    if step.max_seconds > 0:
        args += ["-t", f"{step.max_seconds:.3f}"]
    args += ["-vn", "-ar", str(RECORD_SAMPLE_RATE)]
    if with_level:
        args += ["-af", record_level_filter()]
    args += audio_encode_args(ext or "mp3", bitrate=RECORD_BITRATE)
    args.append(target)
    return args


def parse_silence_db(value: str) -> float:
    """Порог тишины: принимает '-50', '-50 dB', '-50dB'."""
    text = (value or "").strip().lower().replace(" ", "")
    if not text:
        return -50.0
    if text.endswith("db"):
        text = text[:-2]
    try:
        level = float(text.replace(",", "."))
    except ValueError as exc:
        raise EngineError(
            "Порог тишины указывается числом в dB, например -50") from exc
    if level > 0:
        raise EngineError("Порог тишины должен быть отрицательным (например -50)")
    if level < -100:
        raise EngineError("Порог тишины не может быть ниже -100 dB")
    return level


def parse_seconds_or_zero(value: str) -> float:
    """Длительность в секундах; пусто или 0 — без ограничения."""
    text = (value or "").strip()
    if not text:
        return 0.0
    seconds = parse_time(text)
    if seconds < 0:
        raise EngineError("Длительность не может быть отрицательной")
    return seconds


def parse_time(value: str) -> float:
    """Принимает '90', '1:30', '01:02:03.5' и возвращает секунды."""
    text = (value or "").strip().replace(",", ".")
    if not text:
        raise EngineError("Укажите время в формате СС, ММ:СС или ЧЧ:ММ:СС")
    if ":" in text:
        parts = text.split(":")
        if len(parts) not in (2, 3):
            raise EngineError(f"Не удалось понять время: {value!r}")
        total = 0.0
        for part in parts:
            try:
                total = total * 60 + float(part)
            except ValueError as exc:
                raise EngineError(f"Не удалось понять время: {value!r}") from exc
        return total
    try:
        return float(text)
    except ValueError as exc:
        raise EngineError(f"Не удалось понять время: {value!r}") from exc


def _num(value: float) -> str:
    """Короткая запись числа без потери нужного знака (2.0, а не 2)."""
    text = f"{value:.6f}".rstrip("0")
    return text + "0" if text.endswith(".") else text


def parse_factor(value: str) -> float:
    """Чистое число без разбора времени (для множителя скорости)."""
    text = (value or "").strip().replace(",", ".")
    try:
        number = float(text)
    except ValueError as exc:
        raise EngineError(f"Ожидается число, получено: {value!r}") from exc
    if number <= 0:
        raise EngineError("Значение должно быть больше нуля")
    return number


def atempo_chain(factor: float) -> str:
    """atsolo фильтр atempo принимает только 0.5..2.0, поэтому длинные
    множители раскладываются в цепочку."""
    if factor <= 0:
        raise EngineError("Скорость должна быть больше нуля")
    filters: List[str] = []
    rest = factor
    while rest > 2.0:
        filters.append("atempo=2.0")
        rest /= 2.0
    while rest < 0.5:
        filters.append("atempo=0.5")
        rest /= 0.5
    filters.append(f"atempo={_num(rest)}")
    return ",".join(filters)


def normalize_volume(value: str) -> str:
    """Приводит ввод пользователя ('150%', '1,5') к числу для volume=."""
    text = (value or "").strip().replace(",", ".")
    if not text:
        raise EngineError("Укажите значение громкости (например 1.5 или 150%)")
    try:
        number = float(text[:-1]) / 100.0 if text.endswith("%") else float(text)
    except ValueError as exc:
        raise EngineError(f"Не удалось понять громкость: {value!r}") from exc
    if number < 0:
        raise EngineError("Громкость не может быть отрицательной")
    return _num(number)


def format_time(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def is_video_format(fmt: str) -> bool:
    return fmt in VIDEO_FORMATS


def output_extension(steps: Sequence[object], source: str) -> str:
    """Итоговое расширение: формат последней конвертации, иначе — как у входа.

    Пустой формат («— не выбран —», только звук) контейнер не меняет: звук
    остаётся в том же контейнере, из которого вырезали картинку.
    """
    for step in reversed(list(steps)):
        if isinstance(step, ConvertStep) and step.fmt:
            return "." + step.fmt
    ext = os.path.splitext(source)[1].lstrip(".").lower()
    return "." + ext if ext else ".mp4"


def container_ext(target: str) -> str:
    """Расширение целевого файла — оно определяет допустимые кодеки."""
    return os.path.splitext(target)[1].lstrip(".").lower()


def video_codec_for(ext: str) -> str:
    return VIDEO_FORMATS.get(ext, "libx264")


def audio_codec_for(ext: str) -> str:
    return CONTAINER_AUDIO_CODEC.get(ext) or AUDIO_FORMATS.get(ext) or "aac"


def video_encode_args(ext: str, quality: Optional[str] = None,
                      preset: str = "veryfast",
                      source_bitrate: int = 0) -> List[str]:
    """Кодек видео под контейнер: x264 в mp4/mkv, vp9 в webm, mpeg4 в avi.

    «Без изменений» здесь означает «качество как у исходника»: CRF исходного
    файла прочитать нельзя (это параметр кодирования, а не свойство потока),
    поэтому задаём его битрейт. Неизвестный битрейт — ошибка, а не тихий CRF
    по умолчанию: иначе пользователь получит другой файл, чем ожидал.
    """
    codec = video_codec_for(ext)
    args = ["-c:v", codec]
    if quality == COPY_QUALITY:
        if source_bitrate <= 0:
            raise EngineError(
                "Не удалось определить битрейт видео исходного файла — "
                "выберите качество явно")
        return args + ["-b:v", str(int(source_bitrate))]
    if codec == "libx264":
        args += ["-preset", preset]
        if quality:
            args += ["-crf", str(VideoQuality.crf(quality, 23))]
    elif codec == "libvpx-vp9":
        # у vp9 качество задаётся CRF, но целевой битрейт должен быть нулевым
        args += ["-crf", str(VideoQuality.crf(quality, 32)), "-b:v", "0"]
    elif quality:
        args += ["-q:v", str(VideoQuality.crf(quality, 23))]
    return args


def video_copy_or_encode_args(ext: str, quality: Optional[str],
                              source_bitrate: int = 0) -> List[str]:
    """Для шагов, где перекодирование видео необязательно (громкость):
    «Без изменений» → поток копируется байт-в-байт, иначе — кодируется.

    Копирование здесь возможно потому, что фильтр шага видео не трогает:
    это самый точный способ «оставить как было».
    """
    if quality == COPY_QUALITY:
        return ["-c:v", "copy"]
    return video_encode_args(ext, quality, source_bitrate=source_bitrate)


def audio_encode_args(ext: str, bitrate: Optional[str] = None,
                      quality: Optional[str] = None,
                      source_bitrate: int = 0) -> List[str]:
    """Кодек аудио под контейнер; для flac/wav битрейт не задаётся.

    `bitrate` — готовое значение шкалы, `quality` — метка списка. Метку
    передают там, где возможен «Без изменений»: тогда битрейт берётся у
    исходника (фильтр шага перекодирует звук, поэтому copy невозможен).
    """
    codec = audio_codec_for(ext)
    args = ["-c:a", codec]
    if codec in LOSSLESS_CODECS:
        # У flac/wav битрейта нет: качество задаётся самим кодеком.
        return args
    if quality == COPY_QUALITY:
        if source_bitrate <= 0:
            raise EngineError(
                "Не удалось определить битрейт звука исходного файла — "
                "выберите качество явно")
        return args + ["-b:a", str(int(source_bitrate))]
    if bitrate is None and quality:
        # Неизвестная метка здесь обязана стать ошибкой, а не тихим 128k.
        bitrate = AudioQuality.bitrate(quality,
                                       AUDIO_QUALITIES[DEFAULT_AUDIO_QUALITY])
    if bitrate:
        args += ["-b:a", bitrate]
    return args


# --------------------------------------------------------------------------- #
# Информация о медиафайле
# --------------------------------------------------------------------------- #


@dataclass
class Streams:
    has_video: bool = False
    has_audio: bool = False
    # Геометрия и битрейты нужны режиму «Без видео» (генерируемый поток должен
    # совпасть по кадрам с исходником) и «Без изменений» (перекодировать надо
    # в тот же битрейт). Ноль означает «определить не удалось» — это не ошибка
    # прощупывания, а сигнал вызывающему коду.
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_bitrate: int = 0
    audio_bitrate: int = 0
    # Длительность нужна «Без видео»: у генератора её нет, а -shortest
    # на низком fps обрезает неточно (проверено: 5.7 с вместо 4.0).
    duration: float = 0.0

    def describe(self) -> str:
        kinds = []
        if self.has_video:
            kinds.append("видео")
        if self.has_audio:
            kinds.append("аудио")
        return " + ".join(kinds) if kinds else "без потоков"


def _parse_rate(value: Optional[str]) -> float:
    """`r_frame_rate` приходит дробью «30/1» (и «0/0» у звука)."""
    text = (value or "").strip()
    if not text:
        return 0.0
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            numerator, denominator = float(num), float(den)
        except ValueError:
            return 0.0
        if denominator == 0:
            return 0.0
        return numerator / denominator
    try:
        return float(text)
    except ValueError:
        return 0.0


def _parse_int(value: object) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0


def probe_streams(path: str) -> Streams:
    if not os.path.isfile(path):
        raise EngineError(f"Файл не найден: {path}")
    if os.path.getsize(path) == 0:
        raise EngineError(f"Файл пуст: {os.path.basename(path)}")
    cmd = [FFPROBE, "-v", "error", "-show_entries",
           "stream=codec_type,width,height,r_frame_rate,bit_rate:"
           "format=duration,bit_rate",
           "-of", "json", path]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EngineError(f"ffprobe не запустился: {exc}") from exc
    if result.returncode != 0:
        raise EngineError(f"Не удалось прочитать файл {os.path.basename(path)}: "
                          f"{result.stderr.strip() or 'ffprobe вернул ошибку'}")
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise EngineError("Не удалось разобрать ответ ffprobe") from exc

    streams = Streams()
    for item in payload.get("streams") or []:
        kind = str(item.get("codec_type") or "")
        if kind == "video":
            streams.has_video = True
            # У контейнеров с обложкой (mp3 + картинка) поток «видео» есть,
            # но размер у него один кадр; такие данные просто игнорируем,
            # если разумных значений нет.
            streams.width = streams.width or _parse_int(item.get("width"))
            streams.height = streams.height or _parse_int(item.get("height"))
            streams.fps = streams.fps or _parse_rate(item.get("r_frame_rate"))
            streams.video_bitrate = (streams.video_bitrate
                                     or _parse_int(item.get("bit_rate")))
        elif kind == "audio":
            streams.has_audio = True
            streams.audio_bitrate = (streams.audio_bitrate
                                     or _parse_int(item.get("bit_rate")))
    try:
        streams.duration = float((payload.get("format") or {})
                                 .get("duration") or 0.0)
    except (TypeError, ValueError):
        streams.duration = 0.0
    # У контейнеров вроде Matroska битрейт потока часто не указан, хотя он
    # есть в контейнере. Без запасного значения «Без изменений» на втором
    # шаге цепочки отказывал: промежуточный файл приходил с нулём.
    if not streams.audio_bitrate and streams.has_audio and not streams.has_video:
        streams.audio_bitrate = _parse_int(
            (payload.get("format") or {}).get("bit_rate"))
    return streams


# --------------------------------------------------------------------------- #
# Построение команд
# --------------------------------------------------------------------------- #


def build_convert_args(source: str, target: str, step: ConvertStep,
                       streams: Streams) -> List[str]:
    fmt = step.fmt.lower().lstrip(".")
    if fmt and fmt not in VIDEO_FORMATS and fmt not in AUDIO_FORMATS:
        raise EngineError(f"Неизвестный формат вывода: {fmt}")

    # Контейнер пишется по расширению цели; если расширения нет — по формату шага.
    ext = container_ext(target)
    if ext not in VIDEO_FORMATS and ext not in AUDIO_FORMATS:
        ext = fmt
    if not ext:
        raise EngineError(
            "Не выбран формат: укажите расширение файла результата")

    args = ["-y", "-i", source]
    if fmt in VIDEO_FORMATS:
        if not streams.has_video:
            raise EngineError(
                f"В файле нет видеопотока, конвертировать в {fmt.upper()} нельзя")
        ensure_not_empty(streams, step.video_quality, step.audio_quality)
        if step.video_quality == NO_VIDEO:
            check_black_video(streams, ext)
            args, index = black_video_inputs(source)
            args += black_video_maps(index)
            args += black_video_limit(streams.duration)
            args += video_encode_args(ext, BLACK_VIDEO_QUALITY)
            args += ["-pix_fmt", "yuv420p"]
            args += audio_encode_args(ext, quality=step.audio_quality,
                                      source_bitrate=streams.audio_bitrate)
            args.append(target)
            return args
        args += video_encode_args(ext, step.video_quality,
                                  source_bitrate=streams.video_bitrate)
        if keeps_audio(streams, step.audio_quality):
            args += audio_encode_args(ext, quality=step.audio_quality,
                                      source_bitrate=streams.audio_bitrate)
        else:
            args += ["-an"]
    else:
        if not streams.has_audio:
            raise EngineError(
                "В файле нет аудиопотока — оставить только звук не получится")
        if step.audio_quality == NO_AUDIO:
            raise EngineError(
                "Выбрано «Без звука», а формат результата — только звук: "
                "в файле не останется ни одной дорожки")
        if step.video_quality == NO_VIDEO:
            # Аудиоформат видеодорожку не вмещает, поэтому «чёрный экран»
            # здесь невыполним — лучше сказать прямо, чем молча его выкинуть.
            raise EngineError(
                "«Без видео» подразумевает видеоконтейнер, а выбран "
                f"{ext.upper()} — это только звук. Выберите mp4, mkv или webm.")
        args += ["-vn"]
        args += audio_encode_args(ext, quality=step.audio_quality,
                                  source_bitrate=streams.audio_bitrate)
    args.append(target)
    return args


def build_trim_args(source: str, target: str, step: TrimStep,
                    streams: Streams) -> List[str]:
    if step.end <= step.start:
        raise EngineError("Конец фрагмента должен быть больше начала")
    duration = step.end - step.start
    if step.video_quality == NO_VIDEO and streams.has_video:
        if not step.reencode:
            raise EngineError(
                "«Без видео» требует перекодирования — включите его для обрезки")
        check_black_video(streams, container_ext(target))
        # Генератор идёт первым входом, поэтому -ss применяется к файлу,
        # а -t как выходная опция ограничивает бесконечный чёрный поток.
        args = ["-y", "-f", "lavfi", "-i", BLACK_VIDEO_SOURCE,
                "-ss", f"{step.start:.3f}", "-i", source]
        args += black_video_maps(1)
        args += black_video_limit(duration)
        args += video_encode_args(container_ext(target), BLACK_VIDEO_QUALITY)
        args += ["-pix_fmt", "yuv420p"]
        args += audio_encode_args(container_ext(target),
                                  quality=step.audio_quality,
                                  source_bitrate=streams.audio_bitrate)
        args.append(target)
        return args
    args = ["-y", "-ss", f"{step.start:.3f}", "-i", source,
            "-t", f"{duration:.3f}"]
    if step.reencode:
        # Кодек обязан соответствовать контейнеру цели: x264 в mp3/ogg/webm
        # невозможен, поэтому берём кодеки по расширению результата.
        ensure_not_empty(streams, step.video_quality, step.audio_quality)
        ext = container_ext(target)
        if keeps_video(streams, step.video_quality):
            args += video_encode_args(ext, step.video_quality,
                                      source_bitrate=streams.video_bitrate)
        if keeps_audio(streams, step.audio_quality):
            args += audio_encode_args(ext, quality=step.audio_quality,
                                      source_bitrate=streams.audio_bitrate)
        elif streams.has_audio:
            args += ["-an"]
    else:
        # Быстрая обрезка копирует потоки байт-в-байт, поэтому «Без видео»
        # здесь невозможен (нужен новый поток), а «Без звука» — это -an.
        if step.video_quality == NO_VIDEO and streams.has_video:
            raise EngineError(
                "«Без видео» требует перекодирования — снимите галочку "
                "быстрой обрезки без перекодирования")
        args += ["-c", "copy"]
        if step.audio_quality == NO_AUDIO and streams.has_audio:
            args += ["-an"]
    args.append(target)
    return args


def build_volume_args(source: str, target: str, step: VolumeStep,
                      streams: Streams) -> List[str]:
    if not streams.has_audio:
        raise EngineError("В файле нет аудиопотока — менять громкость нечего")
    if step.audio_quality == NO_AUDIO:
        raise EngineError(
            "Выбрано «Без звука», но громкость меняет именно звук — "
            "снимите этот вариант")
    vol = normalize_volume(step.value)
    ext = container_ext(target)
    # Фильтр громкости всегда перекодирует звук, поэтому copy невозможен:
    # «Без изменений» здесь означает битрейт исходной дорожки.
    if step.video_quality == NO_VIDEO and streams.has_video:
        check_black_video(streams, ext)
        args, index = black_video_inputs(source)
        args += ["-af", f"volume={vol}"]
        args += black_video_maps(index)
        args += black_video_limit(streams.duration)
        args += video_encode_args(ext, BLACK_VIDEO_QUALITY)
        args += ["-pix_fmt", "yuv420p"]
        args += audio_encode_args(ext, quality=step.audio_quality,
                                  source_bitrate=streams.audio_bitrate)
        args.append(target)
        return args
    args = ["-y", "-i", source, "-af", f"volume={vol}"]
    args += audio_encode_args(ext, quality=step.audio_quality,
                              source_bitrate=streams.audio_bitrate)
    if keeps_video(streams, step.video_quality):
        # Картинку фильтр не трогает, поэтому «Без изменений» → copy.
        args += video_copy_or_encode_args(ext, step.video_quality,
                                          streams.video_bitrate)
    args.append(target)
    return args


def build_speed_args(source: str, target: str, step: SpeedStep,
                     streams: Streams) -> List[str]:
    if not (streams.has_video or streams.has_audio):
        raise EngineError("В файле нет потоков для изменения скорости")
    ensure_not_empty(streams, step.video_quality, step.audio_quality)
    ext = container_ext(target)
    if step.video_quality == NO_VIDEO and streams.has_video:
        check_black_video(streams, ext)
        # Чёрный кадр статичен, поэтому ускорять в нём нечего: setpts
        # применяется только к звуку, а -shortest обрежет генератор по нему.
        args, index = black_video_inputs(source)
        args += ["-filter:a", atempo_chain(step.factor)]
        args += black_video_maps(index)
        # Звук после atempo короче исходного — иначе чёрный экран растянется.
        args += black_video_limit(streams.duration / step.factor
                                  if streams.duration else 0.0)
        args += video_encode_args(ext, BLACK_VIDEO_QUALITY)
        args += ["-pix_fmt", "yuv420p"]
        args += audio_encode_args(ext, quality=step.audio_quality,
                                  source_bitrate=streams.audio_bitrate)
        args.append(target)
        return args
    args = ["-y", "-i", source]
    if keeps_video(streams, step.video_quality):
        args += ["-filter:v", f"setpts=PTS/{step.factor:.6f}"]
        args += video_encode_args(ext, step.video_quality,
                                  source_bitrate=streams.video_bitrate)
    if keeps_audio(streams, step.audio_quality):
        args += ["-filter:a", atempo_chain(step.factor)]
        args += audio_encode_args(ext, quality=step.audio_quality,
                                  source_bitrate=streams.audio_bitrate)
    args.append(target)
    return args


def build_concat_list(files: Iterable[str], list_path: str) -> None:
    with open(list_path, "w", encoding="utf-8") as handle:
        for path in files:
            safe = os.path.abspath(path).replace("'", r"'\''")
            handle.write(f"file '{safe}'\n")


def build_concat_copy_args(list_path: str, target: str,
                           audio_quality: Optional[str] = None) -> List[str]:
    args = ["-y", "-f", "concat", "-safe", "0", "-i", list_path,
            "-c", "copy"]
    if audio_quality == NO_AUDIO:
        # Быстрая склейка копирует всё подряд, поэтому дорожку убираем явно.
        args += ["-an"]
    args.append(target)
    return args


def build_concat_filter_args(files: Sequence[str], target: str,
                             streams_by_file: Sequence[Streams],
                             video_quality: str = DEFAULT_VIDEO_QUALITY,
                             audio_quality: str = DEFAULT_AUDIO_QUALITY) -> List[str]:
    args: List[str] = ["-y"]
    for path in files:
        args += ["-i", path]
    for index, streams in enumerate(streams_by_file):
        if not streams.has_video and not streams.has_audio:
            raise EngineError(f"Файл {os.path.basename(files[index])} пуст")

    # Набор потоков должен совпадать: иначе фильтр concat ждёт одинаковые входы.
    with_video = sum(1 for s in streams_by_file if s.has_video)
    with_audio = sum(1 for s in streams_by_file if s.has_audio)
    total = len(streams_by_file)
    if with_video not in (0, total) or with_audio not in (0, total):
        raise EngineError(
            "Для склейки все файлы должны иметь одинаковый набор потоков "
            "(только видео или только аудио). Сначала приведите файлы к одному виду.")

    ext = container_ext(target)
    if video_quality == NO_VIDEO and with_video:
        raise EngineError(
            "«Без видео» при склейке пока не поддерживается: чёрный экран "
            "нужен каждому входу. Уберите вариант или склейте файлы заранее.")
    keep_audio = with_audio and audio_quality != NO_AUDIO
    if not with_video and not keep_audio:
        raise EngineError(
            "В файле не останется ни одной дорожки — снимите «Без звука»")

    if keep_audio:
        chains = "".join(f"[{index}:{'v' if with_video else 'a'}]"
                         for index in range(total))
        chains += f"concat=n={total}:v={int(bool(with_video))}:a=1"
        chains += "[outv][outa]" if with_video else "[outa]"
    else:
        # Звук убран: фильтру concat звук больше не нужен.
        chains = "".join(f"[{index}:v]" for index in range(total))
        chains += f"concat=n={total}:v=1:a=0[outv]"
    args += ["-filter_complex", chains]

    # «Без изменений» опирается на битрейт исходника — у склейки это первый файл.
    first = streams_by_file[0] if streams_by_file else Streams()
    if with_video:
        args += ["-map", "[outv]"] + video_encode_args(
            ext, video_quality, source_bitrate=first.video_bitrate)
    if keep_audio:
        args += ["-map", "[outa]"] + audio_encode_args(
            ext, quality=audio_quality, source_bitrate=first.audio_bitrate)
    args.append(target)
    return args


# --------------------------------------------------------------------------- #
# Выполнение
# --------------------------------------------------------------------------- #


def run_ffmpeg(args: Sequence[str], log: LogCallback,
               should_cancel: Optional[CancelCheck] = None) -> None:
    # `-nostdin` обязателен: без него ffmpeg читает консольные команды из
    # унаследованного stdin, и на бесконечном источнике (lavfi — так делают
    # чёрный экран) процесс не завершается, а waiting на ввод вешает рабочий
    # поток вместе с интерфейсом. stdin=DEVNULL страхует вызовы из окружения,
    # где ввод уже закрыт или перенаправлен.
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
           "-nostats", *args]
    log("$ " + " ".join(_quote(part) for part in cmd))
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
    except OSError as exc:
        raise EngineError(f"Не удалось запустить ffmpeg: {exc}") from exc

    if should_cancel is not None:
        while proc.poll() is None:
            if should_cancel():
                _stop_ffmpeg(proc)
                raise CancelledError("Обработка прервана пользователем")
            try:
                proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                continue

    stdout, stderr = proc.communicate()
    if stdout.strip():
        log(stdout.strip())
    if proc.returncode != 0:
        detail = (stderr or "").strip()
        if should_cancel is not None and should_cancel():
            raise CancelledError("Обработка прервана пользователем")
        raise EngineError(detail or f"ffmpeg завершился с кодом {proc.returncode}")


def _stop_ffmpeg(proc: "subprocess.Popen[str]",
                 grace: float = 10.0) -> None:
    """Останавливает ffmpeg так, чтобы файл остался читаемым.

    SIGKILL обрывает запись на середине: у mp3 не дописывается служебный
    заголовок, и файл не открывается. SIGINT ffmpeg воспринимает как штатное
    завершение — дописывает контейнер и выходит. Ждём `grace` секунд (на
    живом источнике нужно время на сброс буферов), и только потом убиваем.
    """
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGINT)
    except (OSError, ValueError):
        pass
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
        proc.wait(timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def _quote(part: str) -> str:
    return f'"{part}"' if any(ch in part for ch in ' "') else part


def measure_max_volume(path: str) -> float:
    """Максимальный уровень файла в dBFS (≈ -91 для цифровой тишины).

    Нужен, чтобы отличить «записалось» от «записалась тишина»: файл с тишиной
    формально не пустой, и без этой проверки пользователь получил бы
    нерабочий результат без единого сообщения.
    """
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "info",
           "-i", path, "-af", "volumedetect", "-f", "null", "-"]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return 0.0
    match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB",
                      result.stderr or "")
    if not match:
        return 0.0
    return float(match.group(1))


def record_audio(target: str, step: RecordStep, log: LogCallback,
                 should_cancel: Optional[CancelCheck] = None,
                 source_name: str = "",
                 level_cb: Optional[LevelCallback] = None) -> str:
    """Записывает системный звук в `target` и возвращает путь к файлу.

    Автостоп по тишине делает не фильтр, а сам код: `silenceremove` корректно
    завершает поток, но живой источник (`-f pulse`) не заканчивается никогда,
    поэтому ffmpeg продолжает читать устройство и процесс не выходит
    (проверено: файл готов, а процесс живёт до таймаута).

    `level_cb` получает уровень каждого окна (0.5 с) по ходу записи — по нему
    интерфейс показывает, что звук действительно идёт. Данные всё равно
    читаются для автостопа, поэтому индикатор ничего не стоит.
    """
    check_binaries(needs_record=True)
    source = source_name or step.source or default_monitor_source()
    return _record_stream(target, step, log, should_cancel, source, level_cb)


def format_level_db(level: float) -> str:
    """Уровень для показа человеку: «−18 дБ» или «тишина»."""
    if level != level or level in (float("inf"), float("-inf")):
        return "тишина"
    if level < SILENCE_FLOOR_DB:
        return "тишина"
    return f"{level:.0f} дБ"


def _record_stream(target: str, step: RecordStep, log: LogCallback,
                   should_cancel: Optional[CancelCheck], source: str,
                   level_cb: Optional[LevelCallback]) -> str:
    """Пишет звук одним процессом и следит за уровнем в реальном времени.

    ffmpeg запускается один: он и пишет файл, и сообщает уровень каждого окна
    в stderr. Прежняя схема «порция 0.5 с → замер → следующая порция» звучит
    логично, но каждый перезапуск процесса занимает ~0.3 с, за которые звук
    с устройства теряется. На замере из 20 порций это 15.9 с реального времени
    вместо 10 — 37% записи пропадало, а на слух это выглядело как заикание.

    Режимы отличаются только тем, что считается поводом остановиться: тишина
    (автостоп) или кнопка «Стоп». Сам цикл чтения общий, поэтому индикатор
    уровня работает в обоих режимах.
    """
    stop_on_silence = step.mode != RECORD_MODE_MANUAL
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
           *build_record_args(target, step, source, with_level=True)]
    log("$ " + " ".join(_quote(part) for part in cmd))
    try:
        # bufsize=1 вместе с text=True даёт построчное чтение: уровень нужен
        # сразу, а не после того, как буфер на 8 КБ заполнится.
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, bufsize=1)
    except OSError as exc:
        raise EngineError(f"Не удалось запустить ffmpeg: {exc}") from exc

    window = RECORD_LEVEL_WINDOW
    # Ждать первый звук бесконечно нельзя: без предела запись висела бы
    # вечно, если пользователь забыл включить воспроизведение. В ручном
    # режиме предела нет — там запись кончается только по кнопке (или по
    # `-t`, если задан max_seconds).
    wait_limit = (step.max_seconds or RECORD_WAIT_FOR_SOUND) if stop_on_silence else 0.0
    silent_for = 0.0
    heard_sound = False
    cancelled = False
    stop_reason = ""
    started = time.monotonic()
    try:
        log("Слушаю системный звук — запись идёт, стоп по тишине"
            if stop_on_silence else
            "Слушаю системный звук — запись идёт, стоп по кнопке")
        while True:
            line = proc.stderr.readline() if proc.stderr else ""
            if not line:
                break  # процесс завершился сам: источник исчерпан или ошибка
            level = parse_rms_level(line)
            if level is None:
                continue
            if level_cb is not None:
                level_cb(level)
            if level >= step.silence_db:
                heard_sound = True
                silent_for = 0.0
            elif heard_sound and stop_on_silence:
                # Тишина считается только после первого звука: иначе запись
                # остановилась бы до того, как пользователь включит трек.
                silent_for += window
                if silent_for >= step.silence_seconds:
                    stop_reason = f"Тишина {silent_for:.1f} с — останавливаю"
                    break
            if should_cancel is not None and should_cancel():
                cancelled = True
                stop_reason = "Запись остановлена пользователем"
                break
            if wait_limit and time.monotonic() - started >= wait_limit:
                stop_reason = f"Достигнут предел записи: {wait_limit:g} с"
                break
        if stop_reason:
            log(stop_reason)
        _stop_ffmpeg(proc)
        if proc.stderr is not None:
            # Остаток stderr нужно вычитать: незакрытый канал оставил бы
            # процесс в подвешенном состоянии.
            try:
                proc.stderr.read()
            except ValueError:
                pass
        if cancelled:
            # Остановка по кнопке — штатное завершение, если файл состоялся:
            # в ручном режиме это единственный способ закончить запись.
            if not os.path.isfile(target) or os.path.getsize(target) == 0:
                raise CancelledError("Обработка прервана пользователем")
            if not stop_on_silence:
                log(f"Запись остановлена пользователем: "
                    f"{os.path.basename(target)}")
            else:
                raise CancelledError("Обработка прервана пользователем")
        elif stop_on_silence and not heard_sound:
            raise EngineError(
                "Звук не обнаружен. Проверьте, что воспроизведение идёт, и "
                f"что выбран нужный источник (порог {step.silence_db:g} dB)")
        _ensure_recorded(target, step)
        log(f"Записано: {target}")
        return target
    finally:
        if proc.poll() is None:
            _stop_ffmpeg(proc, grace=3.0)
        # Канал держит файловый дескриптор: без закрытия он остаётся за
        # процессом до сборки мусора (и Python ругается ResourceWarning).
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except (OSError, ValueError):
                pass


def _ensure_recorded(target: str, step: RecordStep) -> None:
    """Файл должен существовать и содержать звук, а не тишину."""
    if not os.path.isfile(target) or os.path.getsize(target) == 0:
        raise EngineError(
            "Запись не дала звука: проверьте, что воспроизведение идёт и "
            "выбран правильный источник")
    level = measure_max_volume(target)
    if level < SILENCE_FLOOR_DB:
        raise EngineError(
            "Запись получилась без звука. Проверьте, что воспроизведение "
            "действительно идёт, и что выбран нужный источник "
            f"(порог тишины {step.silence_db:g} dB, в записи {level:.1f} dB)")


class Pipeline:
    """Прогоняет цепочку шагов, сохраняя промежуточные файлы в temp-каталоге."""

    def __init__(self, log: LogCallback,
                 should_cancel: Optional[CancelCheck] = None) -> None:
        self.log = log
        self.should_cancel = should_cancel

    def run(self, source: str, steps: Sequence[object], target: str) -> None:
        needs_record = any(isinstance(step, RecordStep) for step in steps)
        check_binaries(needs_record=needs_record)
        if not steps:
            raise EngineError("Не выбрано ни одного инструмента преобразования")
        # Первым шагом может быть загрузка по ссылке или запись звука — тогда
        # исходный файл появится только после их выполнения, и проверять его
        # заранее нельзя.
        starts_without_file = isinstance(steps[0], (DownloadStep, RecordStep))
        if not starts_without_file and not os.path.isfile(source):
            raise EngineError(f"Исходный файл не найден: {source}")

        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        workdir = tempfile.mkdtemp(prefix="ffmw_")
        current = os.path.abspath(source)
        try:
            for index, step in enumerate(steps, start=1):
                if self.should_cancel and self.should_cancel():
                    raise CancelledError("Обработка прервана пользователем")
                last = index == len(steps)

                if isinstance(step, DownloadStep):
                    # Загрузка — отдельная ветка: здесь работает yt-dlp,
                    # а не ffmpeg, и потоки ещё неизвестны.
                    dest = target if last else os.path.join(
                        workdir, f"download_{index}")
                    self.log(f"--- Шаг {index}/{len(steps)}: {step.label} ---")
                    current = download_media(
                        step.url, dest, step.format_spec, step.merge_ext,
                        step.remux_ext, self.log, self.should_cancel)
                    continue

                if isinstance(step, RecordStep):
                    # Запись — тоже отдельная ветка: входного файла нет,
                    # а длительность определяет тишина или кнопка «Стоп».
                    dest = target if last else os.path.join(
                        workdir, f"record_{index}.mp3")
                    self.log(f"--- Шаг {index}/{len(steps)}: {step.label} ---")
                    current = record_audio(dest, step, self.log,
                                           self.should_cancel)
                    continue

                streams = probe_streams(current)
                stage_target = target if last else self._temp_name(workdir, streams)
                self.log(f"--- Шаг {index}/{len(steps)}: "
                         f"{getattr(step, 'label', type(step).__name__)} "
                         f"({streams.describe()}) ---")
                if isinstance(step, ConcatStep):
                    run_concat_with_fallback(current, stage_target, step,
                                             self.log, self.should_cancel,
                                             workdir=workdir)
                else:
                    run_ffmpeg(self._build(current, stage_target, step, streams,
                                           workdir),
                               self.log, self.should_cancel)
                if not last:
                    current = stage_target
            self.log(f"Готово: {target}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _temp_name(self, workdir: str, streams: Streams) -> str:
        ext = ".mkv" if streams.has_video else ".mka"
        handle, path = tempfile.mkstemp(dir=workdir, suffix=ext)
        os.close(handle)
        return path

    def _build(self, source: str, target: str, step: object,
               streams: Streams, workdir: str) -> List[str]:
        if isinstance(step, TrimStep):
            return build_trim_args(source, target, step, streams)
        if isinstance(step, ConvertStep):
            return build_convert_args(source, target, step, streams)
        if isinstance(step, VolumeStep):
            return build_volume_args(source, target, step, streams)
        if isinstance(step, SpeedStep):
            return build_speed_args(source, target, step, streams)
        raise EngineError(f"Неизвестный инструмент: {step!r}")


def run_concat_with_fallback(source: str, target: str, step: ConcatStep,
                             log: LogCallback,
                             should_cancel: Optional[CancelCheck] = None,
                             workdir: Optional[str] = None) -> None:
    """Склейка: сначала быстрый режим `-c copy`, при неудаче — concat-фильтр
    с перекодированием. Список файлов строится как [исходный, ...добавленные]."""
    files = [source, *[p for p in step.files if p]]
    if len(files) < 2:
        raise EngineError("Для склеивания добавьте хотя бы один файл")
    for path in files[1:]:
        if not os.path.isfile(path):
            raise EngineError(f"Файл для склейки не найден: {path}")

    own_dir = workdir is None
    if own_dir:
        workdir = tempfile.mkdtemp(prefix="ffmw_concat_")
    try:
        list_path = os.path.join(workdir, "concat.txt")
        build_concat_list(files, list_path)
        try:
            run_ffmpeg(build_concat_copy_args(
                list_path, target,
                getattr(step, "audio_quality", DEFAULT_AUDIO_QUALITY)), log,
                should_cancel)
        except CancelledError:
            raise
        except EngineError as exc:
            if should_cancel and should_cancel():
                raise CancelledError("Обработка прервана пользователем") from exc
            log(f"Быстрая склейка не удалась ({exc}), "
                f"пересобираю с перекодированием…")
            streams_by_file = [probe_streams(p) for p in files]
            # Качество из шага применяется только здесь: при быстрой склейке
            # потоки копируются байт-в-байт и перекодирования нет.
            run_ffmpeg(build_concat_filter_args(
                files, target, streams_by_file,
                getattr(step, "video_quality", DEFAULT_VIDEO_QUALITY),
                getattr(step, "audio_quality", DEFAULT_AUDIO_QUALITY)),
                log, should_cancel)
    finally:
        if own_dir:
            shutil.rmtree(workdir, ignore_errors=True)
